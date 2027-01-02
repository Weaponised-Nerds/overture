"""
Lists Overture in Home Assistant's Marketplace as installed, with no GitHub sign-in.

An Overture image (or starter backup) puts the integration in custom_components itself,
so the Marketplace (Settings > Marketplace, built in since Home Assistant 2026.11) has
never heard of it. Adding it by hand means "Add from link", which asks for a GitHub
sign-in: a dealbreaker for most homeowners. The Marketplace reads public repositories
without one, though, so Overture registers its own public release repository there and
records the version that is on disk, exactly as if it had been installed from the
Marketplace. From then on Overture has a normal Marketplace page and update entity.

Without a GitHub account the Marketplace never refreshes custom repositories in the
background, so Overture refreshes its own entry once a day (a handful of anonymous
GitHub calls) and the update shows up in Settings > Updates like any other.

The Marketplace also asks each person to accept a first-run warning before it installs
or updates anything. The homeowner reads the same notice on Overture's "Make this home
yours" form, so creating their login there also accepts the Marketplace warning for them.

This reaches into the Marketplace's own objects, which are not a public API. Everything
here is best effort: if Home Assistant changes them, Overture logs it and carries on, and
its own updater (component_updates.py) keeps working as before.
"""

from __future__ import annotations

from datetime import timedelta
import json
import logging
from pathlib import Path
from typing import Any

from homeassistant.const import EVENT_HOMEASSISTANT_STOP
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.helpers.event import async_call_later, async_track_time_interval
from homeassistant.helpers.start import async_at_started

_LOGGER = logging.getLogger(__name__)

MARKETPLACE_DOMAIN = "marketplace"
# The public release repository (haos_image/publish_release.py); the source repo is private
REPOSITORY = "Weaponised-Nerds/overture"
CATEGORY = "integration"
# What the Marketplace sends when a repository becomes installed: its platforms add the
# update entity and the device for it. Same value as marketplace.const.
SIGNAL_REPOSITORY_INSTALLED = "marketplace_repository_installed"

REFRESH_INTERVAL = timedelta(hours=24)
# On a brand new box the Marketplace sets itself up only after Home Assistant has
# started, so the first try finds nothing. Try again soon rather than tomorrow.
RETRY_DELAYS = (timedelta(minutes=1), timedelta(minutes=3), timedelta(minutes=10), timedelta(minutes=30))


def _manager(hass: HomeAssistant) -> Any | None:
    """The running Marketplace, or None when there is none (before 2026.11, or not loaded)."""
    entries = getattr(hass.config_entries, "async_loaded_entries", None)
    if entries is None:
        return None
    loaded = entries(MARKETPLACE_DOMAIN)
    if not loaded:
        return None
    return getattr(loaded[0], "runtime_data", None)


def _version_on_disk(hass: HomeAssistant) -> str | None:
    manifest = Path(hass.config.path("custom_components", "overture", "manifest.json"))
    try:
        version = json.loads(manifest.read_text(encoding="utf-8")).get("version")
    except (OSError, ValueError):
        return None
    return str(version) if version else None


def _tag(version: str) -> str:
    """Releases are tagged vX.Y.Z; the Marketplace records the tag as the version."""
    return version if version.lower().startswith("v") else f"v{version}"


def _same(a: str | None, b: str | None) -> bool:
    return (a or "").strip().lstrip("vV") == (b or "").strip().lstrip("vV")


async def async_link(hass: HomeAssistant) -> dict[str, Any]:
    """
    Make the Marketplace know Overture as installed, at the version on disk. Safe to repeat.

    Returns what happened, for the log and the tests.
    """
    marketplace = _manager(hass)
    if marketplace is None:
        return {"linked": False, "reason": "no_marketplace"}
    version = await hass.async_add_executor_job(_version_on_disk, hass)
    if version is None:
        return {"linked": False, "reason": "not_on_disk"}

    repository = marketplace.repositories.get_by_full_name(REPOSITORY)
    registered = False
    if repository is None:
        # Anonymous reads of the public repository, as the Marketplace does for its catalog
        errors = await marketplace.async_register_repository(
            repository_full_name=REPOSITORY, category=CATEGORY
        )
        if errors:
            _LOGGER.info("The Marketplace would not take %s: %s", REPOSITORY, errors[0])
            return {"linked": False, "reason": "refused", "error": str(errors[0])}
        repository = marketplace.repositories.get_by_full_name(REPOSITORY)
        if repository is None:
            return {"linked": False, "reason": "refused"}
        registered = True

    data = repository.data
    was_installed = bool(data.installed)
    if was_installed and _same(data.installed_version, version):
        if registered:
            await marketplace.data.async_write()
        return {"linked": True, "changed": registered, "version": data.installed_version}

    data.installed = True
    data.installed_version = _tag(version)
    data.new = False
    if was_installed:
        repository.async_dispatch_changed("install")
    else:
        async_dispatcher_send(hass, SIGNAL_REPOSITORY_INSTALLED, repository)
    await marketplace.data.async_write()
    _LOGGER.info("Overture %s is now listed as installed in the Marketplace", data.installed_version)
    return {"linked": True, "changed": True, "version": data.installed_version}


async def async_refresh(hass: HomeAssistant) -> bool:
    """
    Ask GitHub for Overture's latest release on the Marketplace's behalf.

    With a GitHub account connected the Marketplace does this itself, so this only runs
    without one.
    """
    marketplace = _manager(hass)
    if marketplace is None or getattr(marketplace, "github_connected", False):
        return False
    repository = marketplace.repositories.get_by_full_name(REPOSITORY)
    if repository is None or not repository.data.installed:
        return False
    await repository.update_repository(ignore_issues=True, force=True)
    await marketplace.data.async_write()
    repository.async_dispatch_changed("refresh")
    return True


def accept_warning(hass: HomeAssistant, user_id: str) -> bool:
    """
    Accept the Marketplace's first-run warning for this person.

    Only called once they've read the same notice on Overture's claim form.
    """
    marketplace = _manager(hass)
    if marketplace is None:
        return False
    try:
        if marketplace.warning_accepted(user_id):
            return False
        marketplace.async_accept_warning(user_id)
    except Exception as err:  # the Marketplace's internals moved
        _LOGGER.info("Overture could not accept the Marketplace warning: %s", err)
        return False
    _LOGGER.info("Marketplace warning accepted for the homeowner")
    return True


async def async_link_safely(hass: HomeAssistant) -> dict[str, Any]:
    try:
        return await async_link(hass)
    except Exception as err:  # never worth failing anything over
        _LOGGER.info("Overture could not list itself in the Marketplace: %s", err)
        return {"linked": False, "reason": "error", "error": str(err)}


@callback
def async_start(hass: HomeAssistant, owner_user_ids: Any = None) -> None:
    """
    Once Home Assistant has started: link, accept the warning for owners already known,
    and refresh the entry daily.

    owner_user_ids is a callable returning the user ids of homeowners who claimed the box
    (and so read the notice) before this version existed.
    """

    async def _run(attempt: int = 0) -> None:
        result = await async_link_safely(hass)
        if result.get("reason") == "no_marketplace" and attempt < len(RETRY_DELAYS):

            @callback
            def _again(_now: Any) -> None:
                hass.async_create_background_task(_run(attempt + 1), "overture_marketplace_link")

            async_call_later(hass, RETRY_DELAYS[attempt], _again)
            return
        if not result.get("linked"):
            # Shows in Settings > System > Logs, so a box that isn't listed says why
            _LOGGER.warning(
                "Overture isn't listed in the Marketplace yet (%s%s); it tries again daily",
                result.get("reason"),
                f": {result['error']}" if result.get("error") else "",
            )
        if owner_user_ids is not None:
            try:
                for user_id in await owner_user_ids():
                    accept_warning(hass, user_id)
            except Exception as err:
                _LOGGER.debug("Overture could not look up the homeowner: %s", err)

    async def _daily(_now: Any) -> None:
        await async_link_safely(hass)
        try:
            await async_refresh(hass)
        except Exception as err:
            _LOGGER.info("Overture could not check the Marketplace for a new release: %s", err)

    @callback
    def _started(_hass: HomeAssistant) -> None:
        hass.async_create_background_task(_run(), "overture_marketplace_link")

    async_at_started(hass, _started)
    unsub = async_track_time_interval(hass, _daily, REFRESH_INTERVAL)
    hass.data.setdefault("overture", {})["marketplace_link_unsub"] = unsub

    @callback
    def _stop(_event: Any) -> None:
        unsub()

    hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STOP, _stop)
