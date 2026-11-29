"""
Appliance reminders: a nudge to start the dishwasher or washing machine while the sun is up.

Appliances like these can't be switched by Overture, but they are easy to time by hand.
The household chooses each reminder (the setup assistant asks): a fixed time on chosen
days, or "solar", which sends the nudge the first time solar soak sees enough spare solar
between `earliest` and `latest`, and at `latest` if it never does. The notice has
"Started it" and "Not today" buttons; either one stops that reminder until tomorrow.

Reminders go to the same companion apps as the morning heads-up and respect its quiet
hours. They live in `.storage/overture.appliance_reminders`.
"""

from __future__ import annotations

import logging
import re
from dataclasses import asdict, dataclass, field
from datetime import datetime, time, timedelta
from typing import Any

try:
    from .const import DOMAIN
except ImportError:
    from custom_components.overture.const import DOMAIN

_LOGGER = logging.getLogger(__name__)

STORAGE_KEY = f"{DOMAIN}.appliance_reminders"
STORAGE_VERSION = 1
SERVICE_SET_APPLIANCE_REMINDERS = "set_appliance_reminders"
ACTION_STARTED = "OVERTURE_APPLIANCE_STARTED"
ACTION_NOT_TODAY = "OVERTURE_APPLIANCE_NOT_TODAY"
DAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
SOLAR = "solar"
DEFAULT_MIN_SPARE_W = 1500.0


def _hhmm(value: Any, fallback: str) -> time:
    for text in (value, fallback):
        try:
            hours, minutes = str(text).split(":")[:2]
            return time(int(hours), int(minutes))
        except (ValueError, TypeError):
            continue
    return time(0, 0)


def _slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", text.lower()).strip("_") or "appliance"


@dataclass
class Reminder:
    appliance: str
    # "HH:MM", or "solar" for the first good spell of spare solar
    at: str = SOLAR
    days: list[str] = field(default_factory=lambda: list(DAYS))
    earliest: str = "09:30"
    latest: str = "14:00"
    min_spare_w: float = DEFAULT_MIN_SPARE_W

    @property
    def key(self) -> str:
        return _slug(self.appliance)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "Reminder":
        days = [str(d).lower()[:3] for d in (data.get("days") or DAYS)]
        at = str(data.get("at") or data.get("time") or SOLAR).strip().lower()
        if at != SOLAR:
            at = _hhmm(at, "10:00").strftime("%H:%M")
        return cls(
            appliance=str(data.get("appliance") or "dishwasher").strip(),
            at=at,
            days=[d for d in DAYS if d in days] or list(DAYS),
            earliest=_hhmm(data.get("earliest"), "09:30").strftime("%H:%M"),
            latest=_hhmm(data.get("latest"), "14:00").strftime("%H:%M"),
            min_spare_w=float(data.get("min_spare_w") or DEFAULT_MIN_SPARE_W),
        )


def reminder_due(
    reminder: Reminder, now: datetime, *, spare_w: float | None, done_today: bool
) -> str | None:
    """
    The reason to send this reminder now ("time", "solar" or "latest"), or None.
    Called every few minutes; `done_today` once sent or answered.
    """
    if done_today or DAYS[now.weekday()] not in reminder.days:
        return None
    clock = now.time().replace(second=0, microsecond=0)
    if reminder.at != SOLAR:
        at = _hhmm(reminder.at, "10:00")
        # Within an hour of the time, so a restart in the evening doesn't send a stale nudge
        late = (datetime.combine(now.date(), at) + timedelta(hours=1)).time()
        return "time" if at <= clock < late or (late < at and clock >= at) else None
    earliest, latest = _hhmm(reminder.earliest, "09:30"), _hhmm(reminder.latest, "14:00")
    if clock < earliest:
        return None
    if clock >= latest:
        return "latest"
    if spare_w is not None and spare_w >= reminder.min_spare_w:
        return "solar"
    return None


def reminder_text(reminder: Reminder, why: str, spare_w: float | None) -> str:
    name = reminder.appliance.lower()
    if why == "solar" and spare_w is not None:
        return f"Good time to start the {name}: {spare_w / 1000:.1f} kW of spare solar right now."
    if why == "latest":
        return f"If the {name} needs a run today, now is still one of the sunniest times."
    return f"Reminder: start the {name} now, while the sun is up."


class ApplianceReminders:
    def __init__(self, hass: Any) -> None:
        from homeassistant.helpers.storage import Store

        self.hass = hass
        self._store = Store(hass, STORAGE_VERSION, STORAGE_KEY)
        self.reminders: list[Reminder] = []
        # reminder key -> ISO date sent or answered
        self.done: dict[str, str] = {}
        self._unsubs: list[Any] = []
        # Reminders being sent now, so an overlapping tick doesn't send one twice
        self._sending: set[str] = set()

    def _now(self) -> datetime:
        from homeassistant.util import dt as dt_util

        return dt_util.now()

    async def async_load(self) -> None:
        data = await self._store.async_load() or {}
        self.reminders = [Reminder.from_dict(r) for r in data.get("reminders") or []]
        self.done = dict(data.get("done") or {})

    def _save(self) -> None:
        self._store.async_delay_save(
            lambda: {"reminders": [asdict(r) for r in self.reminders], "done": self.done}, 1
        )

    def async_start(self) -> None:
        from homeassistant.helpers.event import async_track_time_change

        self._unsubs.append(
            async_track_time_change(self.hass, self._async_tick, minute=list(range(0, 60, 5)), second=10)
        )
        self._unsubs.append(self.hass.bus.async_listen("mobile_app_notification_action", self._async_action))

    def async_stop(self) -> None:
        for unsub in self._unsubs:
            unsub()
        self._unsubs.clear()

    def describe(self) -> list[dict[str, Any]]:
        return [asdict(r) for r in self.reminders]

    async def async_set(self, call: Any) -> dict[str, Any]:
        self.reminders = [Reminder.from_dict(r) for r in call.data.get("reminders") or []]
        keys = {r.key for r in self.reminders}
        self.done = {k: v for k, v in self.done.items() if k in keys}
        self._save()
        return {"reminders": self.describe()}

    def _spare_w(self) -> float | None:
        soak = self.hass.data.get(DOMAIN, {}).get("solar_soak")
        last = getattr(soak, "last", None) or {}
        value = last.get("spare_w")
        return float(value) if value is not None else None

    def _in_quiet_hours(self, now: datetime) -> bool:
        rhythms = self.hass.data.get(DOMAIN, {}).get("rhythms")
        if rhythms is None:
            return False
        from .rhythm_plan import DEFAULT_SETTINGS, in_quiet_hours

        start = _hhmm(rhythms.settings.get("quiet_start"), DEFAULT_SETTINGS["quiet_start"])
        end = _hhmm(rhythms.settings.get("quiet_end"), DEFAULT_SETTINGS["quiet_end"])
        return in_quiet_hours(now.time(), start, end)

    async def _async_tick(self, _now: Any = None) -> None:
        now = self._now()
        if self._in_quiet_hours(now):
            return
        today = now.date().isoformat()
        spare = self._spare_w()
        for reminder in self.reminders:
            why = reminder_due(reminder, now, spare_w=spare, done_today=self.done.get(reminder.key) == today)
            if why is None or reminder.key in self._sending:
                continue
            self._sending.add(reminder.key)
            try:
                self.done[reminder.key] = today
                self._save()
                await self._async_send(reminder, reminder_text(reminder, why, spare))
            finally:
                self._sending.discard(reminder.key)

    async def _async_send(self, reminder: Reminder, text: str) -> None:
        rhythms = self.hass.data.get(DOMAIN, {}).get("rhythms")
        targets = rhythms._notify_targets() if rhythms is not None else sorted(
            name for name in self.hass.services.async_services().get("notify", {}) if name.startswith("mobile_app_")
        )
        data = {
            "tag": f"overture-appliance-{reminder.key}",
            "actions": [
                {"action": f"{ACTION_STARTED}:{reminder.key}", "title": "Started it"},
                {"action": f"{ACTION_NOT_TODAY}:{reminder.key}", "title": "Not today"},
            ],
        }
        title = reminder.appliance[:1].upper() + reminder.appliance[1:]
        for service in targets:
            try:
                await self.hass.services.async_call(
                    "notify", service, {"title": title, "message": text, "data": data}, blocking=True
                )
            except Exception as err:
                _LOGGER.warning("Overture reminder not sent to notify.%s: %s", service, err)
        if not targets:
            from homeassistant.components import persistent_notification

            persistent_notification.async_create(
                self.hass, text, title=title, notification_id=f"overture_appliance_{reminder.key}"
            )

    async def _async_action(self, event: Any) -> None:
        action = str(event.data.get("action") or "")
        for prefix in (ACTION_STARTED, ACTION_NOT_TODAY):
            if action.startswith(prefix + ":"):
                self.done[action.split(":", 1)[1]] = self._now().date().isoformat()
                self._save()


async def async_setup_appliance_reminders(hass: Any) -> ApplianceReminders | None:
    existing = hass.data.get(DOMAIN, {}).get("appliance_reminders")
    if existing is not None:
        return existing
    services = getattr(hass, "services", None)
    if services is None or not hasattr(services, "async_register"):
        return None
    try:
        from .schema import vol
        from homeassistant.core import SupportsResponse
        from homeassistant.helpers import config_validation as cv
    except ImportError:
        return None

    reminders = ApplianceReminders(hass)
    await reminders.async_load()
    hass.data.setdefault(DOMAIN, {})["appliance_reminders"] = reminders
    services.async_register(
        DOMAIN,
        SERVICE_SET_APPLIANCE_REMINDERS,
        reminders.async_set,
        schema=vol.Schema(
            {
                vol.Required("reminders"): [
                    vol.Schema(
                        {
                            vol.Required("appliance"): cv.string,
                            vol.Optional("at"): cv.string,
                            vol.Optional("days"): vol.All(cv.ensure_list, [cv.string]),
                            vol.Optional("earliest"): cv.string,
                            vol.Optional("latest"): cv.string,
                            vol.Optional("min_spare_w"): vol.Coerce(float),
                        }
                    )
                ]
            }
        ),
        supports_response=SupportsResponse.OPTIONAL,
    )
    reminders.async_start()
    return reminders
