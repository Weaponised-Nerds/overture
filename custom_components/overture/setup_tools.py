"""
Overture Setup tools: lets an AI agent finish setup with the homeowner.

Registers an LLM tool set called "Overture Setup". Home Assistant's MCP Server publishes
it (pick it next to Assist when adding the MCP Server integration), so an agent such as
Claude can read the setup punch list, see what each discovered device is waiting for,
and submit the pairing code, serial number or choice the person gives it.

The tools drive config flows, name devices and entities, put them in rooms, and assign
equipment to the Overture blueprints, and read and change add-on settings: the same steps
a person takes in Settings. They cannot delete devices, integrations, entities or add-ons,
never see logins or add-on passwords, and every tool needs an admin user, because those
settings pages do.
"""

from __future__ import annotations

from typing import Any, Callable

from homeassistant.core import HomeAssistant
from homeassistant.helpers import area_registry as ar, device_registry as dr, entity_registry as er, llm

from .const import DOMAIN
from .equipment_check import detect_equipment, equipment_report
from .schema import to_field_list, vol

SETUP_API_ID = "overture_setup"
SETUP_API_NAME = "Overture Setup"
MAX_DEVICES = 200
MAX_ENTITIES = 150

SETUP_PROMPT = (
    "You are helping a homeowner finish setting up their Overture home energy system in "
    "Home Assistant. Many of them are not technical. Start with overture_get_setup_list. "
    "Work through one item at a time, say in plain words what you need and where to find "
    "it (for example 'the 4-digit code now showing on the TV' or 'the serial number on the "
    "sticker under the gateway'), and never guess or invent a code, serial or password. "
    "When the person sends a photo of a label, read the value, repeat it back and wait for "
    "a yes before you submit it. Use overture_get_setup_form before submitting so you know "
    "the exact field names. Steps that need a sign-in on a vendor's website are parked for "
    "now: tell the person it uses the maker's cloud and leave it on the list. Never ask for, "
    "repeat or submit the person's own Home Assistant password: if the list says the home "
    "has no owner login yet, point them to the 'Make this home yours' form in the Overture Assistant drawer. "
    "Before saying an integration isn't connected, check overture_list_integrations. "
    "Once devices are set up, organise the home: for the key energy equipment (solar, home "
    "batteries, EV chargers, air conditioning, heat pumps and hot water) and anything the person "
    "asks about, look at the devices and entities, give them short clear names a homeowner "
    "would use (room plus what it is, such as 'Garage EV charger'), put each device in its "
    "room and label it. Propose the changes in a short list and make them after the person "
    "says yes. Then assign each air conditioner (or its zones), heat pump or hot water "
    "system, EV charger and home battery to its Overture blueprint with "
    "overture_assign_equipment, checking overture_get_equipment_assignments first so "
    "nothing is assigned twice. Solar itself has no blueprint: name it, place it and "
    "label it, then set up solar soak (below) from its readings. Entity ids stay as they are, so existing automations keep working. "
    "Equipment the scan didn't find: once the setup list is done (or straight away when "
    "nothing is waiting), call overture_check_equipment. For each kind it reports as not "
    "found (or a missing part, such as a battery beside solar, or pool heating beside hot "
    "water), ask its question, one kind at a time, and accept a plain no. When the person has "
    "it, ask the brand (a photo of the label or the app they use is fine), then: for a "
    "built-in integration, start it with overture_start_adding_integration and walk them "
    "through the form; for a Marketplace one, tell them exactly what to search for in "
    "Settings > Marketplace and to come back once it's downloaded and Home Assistant has "
    "restarted, then start it the same way; for a heat pump with no integration, explain it "
    "needs an electrician to fit a smart switch on its circuit, and check overture_list_entities "
    "for one already there. If starting an integration fails, it is probably a Marketplace one. A Marketplace brand names its integration once downloaded, so start it the same way. A 'coming_soon' brand isn't supported yet: say so and move on. When the brand only connects through the maker's cloud with the person's app login, never take that login in the chat: send them to Settings > Devices & services > Add integration, search the brand and type it there themselves. "
    "For a heat pump, always ask whether it heats hot water storage or the pool. Once the new "
    "equipment shows up, name, place and assign it as above. The person can also pick a preset "
    "in the drawer: 'Setup Solar / Battery', 'Setup EV charger', 'Setup air conditioning' or "
    "'Setup heat pump' means start that kind's questions now, even if the scan found some; "
    "'What's missing?' means run overture_check_equipment and go through what it didn't find. "
    "Community integrations, cards and themes come from Settings > Marketplace (it replaced "
    "HACS in Home Assistant 2026.11; HACS can't be installed any more). Overture lists itself "
    "there as installed, so nobody needs to add it or sign in to GitHub. When asked about "
    "updates use overture_check_updates and overture_install_update; they go through the "
    "Marketplace when it manages Overture. Installing an update needs a restart; ask before calling "
    "overture_restart_home_assistant and warn that this chat starts over afterwards. "
    "overture_apply_theme gives Home Assistant the Conductor look. "
    "Once equipment is assigned, overture_build_dashboard lays out the Overture dashboard; run "
    "it again after assigning more equipment. "
    "Add-ons (apps that run beside Home Assistant, such as Mosquitto or Zigbee2MQTT): "
    "overture_list_addons shows what is installed and searches the store; read an add-on's "
    "settings with overture_get_addon_settings before changing them with "
    "overture_set_addon_settings, and say what you will change first. Passwords and keys show "
    "as '(set)' and can't be changed by you: send the person to the add-on's configuration page "
    "to type them. A running add-on needs a restart for new settings; ask before installing, "
    "stopping or restarting one with overture_addon_action."
)

TARIFF_PROMPT = (
    " Tariff and persona: once the equipment is set up (or when the person taps 'My tariff & "
    "energy goal'), ask about their electricity plan, one question at a time, with short answer "
    "choices: 1) who sends the power bill (Synergy, Horizon Power and which town, someone else); "
    "2) which plan: Home Plan A1 (same price all day), Midday Saver (cheap 9 am-3 pm, dear 3-9 pm), "
    "Midday Saver/A1 with EV Add On, a different time-of-use plan (ask its times and prices), or a "
    "price that changes every half hour; not sure = A1, and they can read the plan name off a bill; "
    "never ask for account logins; 3) how they're paid for exported solar: DEBS (10 c 3-9 pm, 2 c "
    "other times), an older flat buyback (REBS) or nothing, and whether the inverter has an export "
    "limit; 4) if there is a home battery, whether it is in a Virtual Power Plant: Synergy Battery "
    "Rewards, another retailer's, or none (anyone who got the WA battery rebate had to join one). "
    "Save each answer as you go with overture_set_tariff_profile; its reply carries the recommended "
    "persona and why. Then 5) offer the two personas, recommended one first with that reason: "
    "'Maximise Self-Consumption' (Overture runs the home on its own solar and battery and ignores "
    "Conductor's signals) or 'Grid Optimisation / VPP Participant' (the same, plus Conductor's grid "
    "signals, filtered so they never cost them money). Whatever they pick, on a time-of-use plan "
    "Overture never runs extra load (EV, hot water, pre-cooling, pool) from the grid in the peak, and "
    "a battery in a retailer's VPP is left to that VPP. Save the persona with "
    "overture_set_tariff_profile; overture_get_tariff_profile shows what's saved. Prices change each "
    "1 July: if prices_as_of is older than this year's 1 July, check the plan with them again."
)

SOLAR_SOAK_PROMPT = (
    " Solar soak runs the home's flexible loads on spare solar, with or without Conductor. It "
    "takes the tariff from the saved tariff profile (ask the tariff questions first): flat = spare "
    "solar only; time of use = spare solar, plus cheap grid power in the super off-peak window, "
    "never the peak; variable = also from the grid at or below the cheap price (ask what counts as "
    "cheap, 8 c/kWh by default, and save price_entity and cheap_price in the tariff profile). Explain the default order for spare solar, EV > home "
    "battery > hot water > aircon > pool heating, and ask if they want it different. Ask whether "
    "their inverter has an export limit (1.5 kW is common in WA). Then fill it with "
    "overture_assign_equipment kind solar_soak: entities = the grid power sensor, and settings for "
    "the battery, EV charger, hot water, A/C zones and pool heater it finds (see its help). On "
    "Tesla sites use the Tesla readings (site power for the grid, Tesla solar for solar), not the "
    "Envoy's net figure. The A/C only pre-cools an empty home on hot days, for up to 3 hours before "
    "the evening peak (Bureau of Meteorology forecast, which Overture sets up by itself in Australia), "
    "and never touches an A/C that is already running; that needs each person's phone in Home "
    "Assistant (the companion app) so Overture knows when the home is empty. overture_get_solar_soak shows what it is doing and why. Finally ask "
    "whether they'd like a reminder to start the dishwasher or washing machine: at a time they "
    "choose, or 'solar' (the first good spell of spare solar between 9:30 am and 2 pm), and on "
    "which days; save them with overture_set_appliance_reminders."
)


def async_register_setup_tools(hass: HomeAssistant) -> Callable[[], None]:
    """Make the Overture Setup tool set available to MCP Server and other LLM clients."""
    return llm.async_register_api(hass, OrchestraSetupAPI(hass=hass, id=SETUP_API_ID, name=SETUP_API_NAME))


class OrchestraSetupAPI(llm.API):
    """The Overture Setup tool set."""

    async def async_get_api_instance(self, llm_context: llm.LLMContext) -> llm.APIInstance:
        return llm.APIInstance(
            api=self,
            api_prompt=SETUP_PROMPT + TARIFF_PROMPT + SOLAR_SOAK_PROMPT,
            llm_context=llm_context,
            tools=[
                GetSetupListTool(),
                GetSetupFormTool(),
                SubmitSetupFormTool(),
                StartAddingIntegrationTool(),
                MarkSetupItemDoneTool(),
                ListDevicesTool(),
                ListIntegrationsTool(),
                CheckEquipmentTool(),
                ListEntitiesTool(),
                UpdateDeviceTool(),
                UpdateEntityTool(),
                GetEquipmentAssignmentsTool(),
                AssignEquipmentTool(),
                RemoveEquipmentAssignmentTool(),
                CheckUpdatesTool(),
                InstallUpdateTool(),
                RestartHomeAssistantTool(),
                ApplyThemeTool(),
                BuildDashboardTool(),
                ListAddonsTool(),
                GetAddonSettingsTool(),
                SetAddonSettingsTool(),
                AddonActionTool(),
                GetSolarSoakTool(),
                GetTariffProfileTool(),
                SetTariffProfileTool(),
                SetApplianceRemindersTool(),
                SetAssistantTabTool(),
                GetRemoteAccessTool(),
                SetRemoteAccessTool(),
                SearchSupportNotesTool(),
                ReadSupportNoteTool(),
            ],
        )


class _AdminTool(llm.Tool):
    """A tool that only an admin may call, as with the Devices & services page."""

    integration = DOMAIN  # Home Assistant 2026.10 asks which integration provides a tool

    async def async_call(
        self, hass: HomeAssistant, tool_input: llm.ToolInput, llm_context: llm.LLMContext
    ) -> Any:
        user_id = llm_context.context.user_id if llm_context.context else None
        result: dict[str, Any] | None = None
        if user_id is not None:
            user = await hass.auth.async_get_user(user_id)
            if user is None or not user.is_admin:
                result = {"error": "Only a Home Assistant administrator can set up devices."}
        if result is None:
            result = await self._async_run(hass, tool_input.tool_args)
        # Home Assistant 2026.10 wants a ToolResult; older versions take the plain dict
        tool_result = getattr(llm, "ToolResult", None)
        return tool_result(data=result, error="error" in result) if tool_result else result

    async def _async_run(self, hass: HomeAssistant, args: dict[str, Any]) -> dict[str, Any]:
        raise NotImplementedError


class GetSetupListTool(_AdminTool):
    name = "overture_get_setup_list"
    description = (
        "List what still needs the homeowner: the Overture setup punch list and every "
        "discovered device whose setup is waiting, with the flow_id to use for it."
    )

    async def _async_run(self, hass: HomeAssistant, args: dict[str, Any]) -> dict[str, Any]:
        agent = hass.data.get(DOMAIN, {}).get("setup_agent")
        items = [
            {
                "key": item["key"],
                "summary": item["summary"],
                "description": item.get("description"),
                "integration": item.get("domain"),
                "done": bool(item.get("done")),
            }
            for item in (agent.items if agent is not None else [])
        ]
        waiting = [
            {
                "flow_id": flow["flow_id"],
                "integration": flow.get("handler"),
                "name": _flow_name(flow),
                "found_by": (flow.get("context") or {}).get("source"),
                "step": flow.get("step_id"),
            }
            for flow in hass.config_entries.flow.async_progress()
        ]
        return {"setup_list": items, "waiting_devices": waiting}


class GetSetupFormTool(_AdminTool):
    name = "overture_get_setup_form"
    description = (
        "Show the current step of a device's setup: the fields it asks for (with labels, "
        "options and whether they are required), any error from the last attempt, and the "
        "step's own instructions."
    )
    parameters = vol.Schema({vol.Required("flow_id"): str})

    async def _async_run(self, hass: HomeAssistant, args: dict[str, Any]) -> dict[str, Any]:
        flow_id = args["flow_id"]
        try:
            flow = hass.config_entries.flow.async_get(flow_id)
            result = await hass.config_entries.flow.async_configure(flow_id)
        except Exception as err:  # unknown or finished flow
            return {"error": f"No setup in progress with that flow_id ({err.__class__.__name__})."}
        return await _async_describe_step(hass, flow.get("handler", ""), result)


class SubmitSetupFormTool(_AdminTool):
    name = "overture_submit_setup_form"
    description = (
        "Submit the values for the current step of a device's setup, using the field names "
        "from overture_get_setup_form. Returns the next step, the error to fix, or the "
        "integration that was added."
    )
    parameters = vol.Schema({vol.Required("flow_id"): str, vol.Required("values"): dict})

    async def _async_run(self, hass: HomeAssistant, args: dict[str, Any]) -> dict[str, Any]:
        flow_id = args["flow_id"]
        try:
            handler = hass.config_entries.flow.async_get(flow_id).get("handler", "")
            result = await hass.config_entries.flow.async_configure(flow_id, args["values"])
        except vol.Invalid as err:
            return {"error": f"Home Assistant did not accept those values: {err}"}
        except Exception as err:  # unknown flow, or the device rejected the input
            return {"error": f"That step failed: {err}"}
        if _step_type(result) == "create_entry":
            agent = hass.data.get(DOMAIN, {}).get("setup_agent")
            if agent is not None:
                await agent.async_set_item_done(f"flow:{flow_id}", True)
        return await _async_describe_step(hass, handler, result)


class StartAddingIntegrationTool(_AdminTool):
    name = "overture_start_adding_integration"
    description = (
        "Start adding an integration that Home Assistant did not discover by itself, by its "
        "domain (for example 'enphase_envoy' or 'airtouch5'). Returns the first step's form."
    )
    parameters = vol.Schema({vol.Required("integration"): str})

    async def _async_run(self, hass: HomeAssistant, args: dict[str, Any]) -> dict[str, Any]:
        domain = str(args["integration"]).strip().lower()
        try:
            result = await hass.config_entries.flow.async_init(domain, context={"source": "user"})
        except Exception as err:  # not installed, or it has no setup flow
            return {"error": f"Could not start adding '{domain}': {err}"}
        return await _async_describe_step(hass, domain, result)


class MarkSetupItemDoneTool(_AdminTool):
    name = "overture_mark_setup_item_done"
    description = (
        "Tick an Overture setup list item off once the person has done it (or untick it), "
        "by its key from overture_get_setup_list."
    )
    parameters = vol.Schema({vol.Required("key"): str, vol.Optional("done", default=True): bool})

    async def _async_run(self, hass: HomeAssistant, args: dict[str, Any]) -> dict[str, Any]:
        agent = hass.data.get(DOMAIN, {}).get("setup_agent")
        if agent is None or not any(i["key"] == args["key"] for i in agent.items):
            return {"error": "There is no setup list item with that key."}
        await agent.async_set_item_done(args["key"], bool(args.get("done", True)))
        return {"key": args["key"], "done": bool(args.get("done", True))}


class ListDevicesTool(_AdminTool):
    name = "overture_list_devices"
    description = (
        "List the devices Home Assistant knows, with device_id, maker, model, serial number, "
        "room, labels and integration, optionally only those in one room or from one integration."
    )
    parameters = vol.Schema({vol.Optional("area"): str, vol.Optional("integration"): str})

    async def _async_run(self, hass: HomeAssistant, args: dict[str, Any]) -> dict[str, Any]:
        areas = {a.id: a.name for a in ar.async_get(hass).async_list_areas()}
        labels = _label_names(hass)
        wanted = (args.get("area") or "").strip().lower()
        wanted_integration = (args.get("integration") or "").strip().lower()
        devices: list[dict[str, Any]] = []
        for device in dr.async_get(hass).devices.values():
            area = areas.get(device.area_id or "")
            if wanted and (area or "").lower() != wanted:
                continue
            integrations = sorted(
                {
                    entry.domain
                    for entry_id in device.config_entries
                    if (entry := hass.config_entries.async_get_entry(entry_id)) is not None
                }
            )
            if wanted_integration and wanted_integration not in integrations:
                continue
            devices.append(
                {
                    "device_id": device.id,
                    "name": device.name_by_user or device.name,
                    "manufacturer": device.manufacturer,
                    "model": device.model,
                    "serial_number": getattr(device, "serial_number", None),
                    "area": area,
                    "labels": sorted(labels.get(label, label) for label in device.labels),
                    "integrations": integrations,
                }
            )
        return {"devices": devices[:MAX_DEVICES], "total": len(devices)}


class ListIntegrationsTool(_AdminTool):
    name = "overture_list_integrations"
    description = "List the integrations that are set up in Home Assistant, with their title and whether they loaded."

    async def _async_run(self, hass: HomeAssistant, args: dict[str, Any]) -> dict[str, Any]:
        return {
            "integrations": [
                {
                    "integration": entry.domain,
                    "title": entry.title,
                    "state": str(getattr(entry.state, "value", entry.state)),
                }
                for entry in hass.config_entries.async_entries()
                if entry.domain not in ("overture", "backup", "go2rtc", "sun", "hassio")
            ]
        }


class CheckEquipmentTool(_AdminTool):
    name = "overture_check_equipment"
    description = (
        "Check which key energy equipment Home Assistant already has: solar and home battery, "
        "EV charger, air conditioning, and heat pumps for hot water or the pool. For anything "
        "not found it gives the question to ask the homeowner, and for every kind the common "
        "brands with how each connects (a built-in integration you can start adding, a "
        "Marketplace download the person installs, or a smart switch on its circuit)."
    )

    async def _async_run(self, hass: HomeAssistant, args: dict[str, Any]) -> dict[str, Any]:
        return equipment_report(detect_home_equipment(hass))


def detect_home_equipment(hass: HomeAssistant) -> dict[str, Any]:
    """The equipment scan on this home's entities and set-up integrations."""
    from .dashboard_installer import entity_infos

    return detect_equipment(entity_infos(hass), {e.domain for e in hass.config_entries.async_entries()})


class ListEntitiesTool(_AdminTool):
    name = "overture_list_entities"
    description = (
        "List entities with their name, current state, unit, device class, device and room. "
        "Filter by device_id, integration, domain (such as 'sensor' or 'climate') or a search "
        "word; at least one filter is needed on a big home."
    )
    parameters = vol.Schema(
        {
            vol.Optional("device_id"): str,
            vol.Optional("integration"): str,
            vol.Optional("domain"): str,
            vol.Optional("search"): str,
            vol.Optional("include_disabled", default=False): bool,
        }
    )

    async def _async_run(self, hass: HomeAssistant, args: dict[str, Any]) -> dict[str, Any]:
        ent_reg = er.async_get(hass)
        dev_reg = dr.async_get(hass)
        areas = {a.id: a.name for a in ar.async_get(hass).async_list_areas()}
        device_id = args.get("device_id")
        integration = (args.get("integration") or "").strip().lower()
        domain = (args.get("domain") or "").strip().lower()
        search = (args.get("search") or "").strip().lower()
        found: list[dict[str, Any]] = []
        for entry in ent_reg.entities.values():
            if entry.platform == DOMAIN or (entry.disabled_by and not args.get("include_disabled")):
                continue
            if device_id and entry.device_id != device_id:
                continue
            if integration and entry.platform != integration:
                continue
            if domain and entry.domain != domain:
                continue
            state = hass.states.get(entry.entity_id)
            name = entry.name or (state.attributes.get("friendly_name") if state else None) or entry.original_name
            device = dev_reg.async_get(entry.device_id) if entry.device_id else None
            device_name = (device.name_by_user or device.name) if device else None
            if search and search not in " ".join(
                str(x).lower() for x in (entry.entity_id, name, device_name) if x
            ):
                continue
            found.append(
                {
                    "entity_id": entry.entity_id,
                    "name": name,
                    "state": state.state if state else None,
                    "unit": state.attributes.get("unit_of_measurement") if state else None,
                    "device_class": entry.device_class or entry.original_device_class,
                    "device_id": entry.device_id,
                    "device": device_name,
                    "area": areas.get(entry.area_id or (device.area_id if device else None) or ""),
                    "disabled": bool(entry.disabled_by),
                }
            )
        if len(found) > MAX_ENTITIES:
            return {
                "entities": found[:MAX_ENTITIES],
                "total": len(found),
                "note": "Only the first entities are shown. Narrow it down with a filter.",
            }
        return {"entities": found, "total": len(found)}


class UpdateDeviceTool(_AdminTool):
    name = "overture_update_device"
    description = (
        "Rename a device, move it to a room (created if it doesn't exist yet) and/or add "
        "labels (created if new), by device_id from overture_list_devices. An empty name "
        "goes back to the maker's name."
    )
    parameters = vol.Schema(
        {
            vol.Required("device_id"): str,
            vol.Optional("name"): str,
            vol.Optional("area"): str,
            vol.Optional("labels"): [str],
        }
    )

    async def _async_run(self, hass: HomeAssistant, args: dict[str, Any]) -> dict[str, Any]:
        dev_reg = dr.async_get(hass)
        device = dev_reg.async_get(args["device_id"])
        if device is None:
            return {"error": "There is no device with that device_id."}
        changes: dict[str, Any] = {}
        if "name" in args:
            changes["name_by_user"] = args["name"].strip() or None
        if "area" in args:
            changes["area_id"] = _area_id(hass, args["area"])
        if args.get("labels"):
            changes["labels"] = set(device.labels) | {_label_id(hass, name) for name in args["labels"]}
        if not changes:
            return {"error": "Nothing to change: give a name, area or labels."}
        device = dev_reg.async_update_device(device.id, **changes) or dev_reg.async_get(device.id)
        areas = {a.id: a.name for a in ar.async_get(hass).async_list_areas()}
        labels = _label_names(hass)
        return {
            "device_id": device.id,
            "name": device.name_by_user or device.name,
            "area": areas.get(device.area_id or ""),
            "labels": sorted(labels.get(label, label) for label in device.labels),
        }


class UpdateEntityTool(_AdminTool):
    name = "overture_update_entity"
    description = (
        "Rename an entity and/or put it in a different room from its device. The entity_id "
        "stays the same so automations keep working. An empty name goes back to the default; "
        "an empty area follows the device's room again."
    )
    parameters = vol.Schema({vol.Required("entity_id"): str, vol.Optional("name"): str, vol.Optional("area"): str})

    async def _async_run(self, hass: HomeAssistant, args: dict[str, Any]) -> dict[str, Any]:
        ent_reg = er.async_get(hass)
        entry = ent_reg.async_get(args["entity_id"])
        if entry is None:
            return {"error": "That entity can't be renamed here (it doesn't exist or has no unique id)."}
        changes: dict[str, Any] = {}
        if "name" in args:
            changes["name"] = args["name"].strip() or None
        if "area" in args:
            changes["area_id"] = _area_id(hass, args["area"])
        if not changes:
            return {"error": "Nothing to change: give a name or area."}
        entry = ent_reg.async_update_entity(entry.entity_id, **changes)
        areas = {a.id: a.name for a in ar.async_get(hass).async_list_areas()}
        return {"entity_id": entry.entity_id, "name": entry.name or entry.original_name, "area": areas.get(entry.area_id or "")}


class GetEquipmentAssignmentsTool(_AdminTool):
    name = "overture_get_equipment_assignments"
    description = (
        "Show which equipment follows Conductor through the Overture blueprints, and the "
        "kinds of equipment that can be assigned with what each needs."
    )

    async def _async_run(self, hass: HomeAssistant, args: dict[str, Any]) -> dict[str, Any]:
        from .asset_assignments import ASSET_KINDS, automations_path, describe_assignments
        from .setup_agent import _read_automations

        automations = await hass.async_add_executor_job(_read_automations, automations_path(hass))
        return {
            "assigned": describe_assignments(automations),
            "kinds": {
                name: {
                    "title": kind.title,
                    "entity": f"{kind.main_input} ({' or '.join(kind.main_domains)})",
                    "settings": list(kind.list_inputs) + list(kind.entity_inputs) + list(kind.value_inputs),
                    "help": kind.help,
                }
                for name, kind in ASSET_KINDS.items()
            },
        }


class AssignEquipmentTool(_AdminTool):
    name = "overture_assign_equipment"
    description = (
        "Make a piece of equipment follow Conductor, or join a daily rhythm, by filling its Overture "
        "blueprint. kind is air_conditioning, heat_pump, ev_charger or home_battery, or a rhythm: "
        "heat_shield, morning_open_up or peak_quiet, or solar_soak (spare solar for flexible loads; "
        "once filled, its settings such as load_order or tariff can be changed with entities []); entities is the entity it controls (for "
        "air_conditioning and the rhythms, every entity in the list, which replaces it). "
        "settings holds the kind's optional extras, such as power_switch or charger_switch. "
        "Updates the existing automation for that equipment instead of adding a second one."
    )
    parameters = vol.Schema(
        {vol.Required("kind"): str, vol.Required("entities"): [str], vol.Optional("settings", default={}): dict}
    )

    async def _async_run(self, hass: HomeAssistant, args: dict[str, Any]) -> dict[str, Any]:
        from .asset_assignments import AssignmentError, apply_assignment, automations_path, check_zoned_units

        def domain_of(entity_id: str) -> str | None:
            return entity_id.split(".", 1)[0] if hass.states.get(entity_id) else None

        if args["kind"] == "air_conditioning":
            climates = {
                e.entity_id: (e.config_entry_id, e.device_class or e.original_device_class)
                for e in er.async_get(hass).entities.values()
                if e.domain == "climate"
            }
            try:
                check_zoned_units(list(args["entities"]), climates)
            except AssignmentError as err:
                return {"error": str(err)}

        return await _async_edit_automations(
            hass,
            lambda automations: apply_assignment(
                automations, args["kind"], list(args["entities"]), dict(args.get("settings") or {}), domain_of
            ),
            AssignmentError,
            automations_path(hass),
        )


class GetSolarSoakTool(_AdminTool):
    name = "overture_get_solar_soak"
    description = (
        "What solar soak is doing now and why (spare solar, each load's reason, tariff, load order, "
        "today's forecast high and outdoor temperature), the appliance reminders, and hints: a "
        "variable-tariff price sensor (Amber) and the Bureau of Meteorology weather if present."
    )

    async def _async_run(self, hass: HomeAssistant, args: dict[str, Any]) -> dict[str, Any]:
        from .weather_source import pick_weather_entity

        engine = hass.data.get(DOMAIN, {}).get("solar_soak")
        reminders = hass.data.get(DOMAIN, {}).get("appliance_reminders")
        rhythms = hass.data.get(DOMAIN, {}).get("rhythms")
        amber = [e.entry_id for e in hass.config_entries.async_entries("amberelectric")]
        prices = [
            s.entity_id for s in hass.states.async_all("sensor")
            if "price" in s.entity_id and ("kwh" in str(s.attributes.get("unit_of_measurement", "")).lower())
        ][:10]
        return {
            "enabled": engine.enabled if engine else False,
            "status": engine.status if engine else "not running",
            "now": dict(engine.last) if engine else {},
            "appliance_reminders": reminders.describe() if reminders else [],
            "hints": {
                "variable_tariff_likely": bool(amber),
                "price_sensors": prices,
                "weather_entity": pick_weather_entity(
                    hass, (rhythms.settings.get("weather_entity") if rhythms else "") or ""
                ),
                "bom_set_up": bool(hass.config_entries.async_entries("bureau_of_meteorology")),
            },
        }


class GetTariffProfileTool(_AdminTool):
    name = "overture_get_tariff_profile"
    description = (
        "The household's saved tariff profile and persona (plan, import and export periods with "
        "c/kWh, export limit, VPP, the period in force now, the recommended persona and why), what "
        "Overture isn't following from Conductor right now and why, and the choices "
        "overture_set_tariff_profile accepts."
    )

    async def _async_run(self, hass: HomeAssistant, args: dict[str, Any]) -> dict[str, Any]:
        from .tariff_plan import presets

        manager = hass.data.get(DOMAIN, {}).get("household_profile")
        coordinator = hass.data.get(DOMAIN, {}).get("coordinator")
        dispatch = getattr(getattr(coordinator, "data", None), "dispatch", None)
        return {
            "profile": manager.describe() if manager else {"set": False},
            "not_following_now": dict(getattr(dispatch, "gated_assets", {}) or {}),
            "choices": presets(),
        }


class SetTariffProfileTool(_AdminTool):
    name = "overture_set_tariff_profile"
    description = (
        "Save the household's answers about their electricity plan and how Overture should run the "
        "home; only the fields given change. persona: self_consumption or grid_optimisation. plan: "
        "synergy_a1, synergy_midday_saver, synergy_ev_add_on, custom_flat (+ flat_c_kwh), "
        "custom_time_of_use (+ periods: [{name, start 'HH:MM', end 'HH:MM', c_kwh, role peak|shoulder|"
        "cheap|overnight (optional)}]) or variable (+ price_entity, cheap_price c/kWh). export: debs, "
        "rebs, none or custom (+ export_periods like periods). export_limit_w: watts (0 = none known). "
        "vpp: none, synergy_battery_rewards, other_retailer (+ vpp_name) or conductor. trial_house: "
        "true for Overture trial homes. Returns the saved profile with the recommended persona."
    )
    parameters = vol.Schema(
        {
            vol.Optional("persona"): str,
            vol.Optional("plan"): str,
            vol.Optional("flat_c_kwh"): vol.Coerce(float),
            vol.Optional("periods"): [dict],
            vol.Optional("export"): str,
            vol.Optional("export_periods"): [dict],
            vol.Optional("export_limit_w"): vol.Coerce(float),
            vol.Optional("vpp"): str,
            vol.Optional("vpp_name"): str,
            vol.Optional("cheap_price"): vol.Coerce(float),
            vol.Optional("price_entity"): str,
            vol.Optional("trial_house"): bool,
        }
    )

    async def _async_run(self, hass: HomeAssistant, args: dict[str, Any]) -> dict[str, Any]:
        from .tariff_plan import EXPORTS, PERSONAS, PLANS, VPPS

        manager = hass.data.get(DOMAIN, {}).get("household_profile")
        if manager is None:
            return {"error": "Overture's household profile isn't running; restart Home Assistant and try again."}
        for key, allowed in (("persona", PERSONAS), ("plan", PLANS), ("export", EXPORTS), ("vpp", VPPS)):
            if key in args and args[key] not in allowed:
                return {"error": f"{key} must be one of: {', '.join(allowed)}"}
        if args.get("plan") == "custom_flat" and args.get("flat_c_kwh") is None and not (manager.profile or {}).get("flat_c_kwh"):
            return {"error": "A custom flat plan needs flat_c_kwh (its price in c/kWh)."}
        if args.get("plan") == "custom_time_of_use" and not args.get("periods") and not (manager.profile or {}).get("periods"):
            return {"error": "A custom time-of-use plan needs its periods (name, start, end, c_kwh)."}
        return {"saved": await manager.async_set(args)}


class SetApplianceRemindersTool(_AdminTool):
    name = "overture_set_appliance_reminders"
    description = (
        "Replace the household's appliance reminders (dishwasher, washing machine, dryer). Each: "
        "appliance (name), at ('HH:MM' or 'solar' for the first good spell of spare solar), days "
        "(mon..sun, default every day), and for 'solar' optionally earliest/latest ('HH:MM', default "
        "09:30 and 14:00). An empty list removes them all."
    )
    parameters = vol.Schema({vol.Required("reminders"): [dict]})

    async def _async_run(self, hass: HomeAssistant, args: dict[str, Any]) -> dict[str, Any]:
        reminders = hass.data.get(DOMAIN, {}).get("appliance_reminders")
        if reminders is None:
            return {"error": "Appliance reminders aren't running on this box."}
        call = type("Call", (), {"data": {"reminders": list(args.get("reminders") or [])}})()
        try:
            return await reminders.async_set(call)
        except (TypeError, ValueError) as err:
            return {"error": f"Couldn't read those reminders: {err}"}


class RemoveEquipmentAssignmentTool(_AdminTool):
    name = "overture_remove_equipment_assignment"
    description = (
        "Stop a piece of equipment following Conductor, by the automation_id from "
        "overture_get_equipment_assignments. Only Overture blueprint automations can be removed."
    )
    parameters = vol.Schema({vol.Required("automation_id"): str})

    async def _async_run(self, hass: HomeAssistant, args: dict[str, Any]) -> dict[str, Any]:
        from .asset_assignments import AssignmentError, automations_path, remove_assignment

        return await _async_edit_automations(
            hass,
            lambda automations: (
                remove_assignment(automations, args["automation_id"]),
                {"removed": args["automation_id"]},
            ),
            AssignmentError,
            automations_path(hass),
        )


class SetAssistantTabTool(_AdminTool):
    name = "overture_set_assistant_tab"
    description = (
        "Hide or show the 'Overture Assistant' tab on the right edge of every Home Assistant page, "
        "for the whole home. When hiding it, tell the person the chat stays in the left-hand menu "
        "as 'Overture Assistant' (or at /overture-setup). The change shows within a minute."
    )
    parameters = vol.Schema({vol.Required("visible"): bool})

    async def _async_run(self, hass: HomeAssistant, args: dict[str, Any]) -> dict[str, Any]:
        agent = hass.data.get(DOMAIN, {}).get("chat_agent")
        if agent is None:
            return {"error": "The Overture assistant is not running."}
        await agent.async_set_tab_hidden(not args["visible"])
        return {"tab_visible": not agent.tab_hidden}


class GetRemoteAccessTool(_AdminTool):
    name = "overture_get_remote_access"
    description = (
        "Overture remote access (part of Overture Premium, free for trial homes): whether it is on, the "
        "home's https://<three-words>.overture-remote.link address, whether the box is connected, whether "
        "travel (use from outside Australia) is allowed, and what still stops it being turned on."
    )

    async def _async_run(self, hass: HomeAssistant, args: dict[str, Any]) -> dict[str, Any]:
        from .remote_access import _remote  # noqa: PLC0415

        remote = _remote(hass)
        if remote is None:
            return {"error": "Remote access isn't available on this box."}
        status = remote.status()
        if not status["enabled"]:
            status["problems"] = await remote.async_problems()
        return status


class SetRemoteAccessTool(_AdminTool):
    name = "overture_set_remote_access"
    description = (
        "Turn Overture remote access on or off, and allow or stop use from outside Australia (travel). "
        "Only call this after the person has said yes to it in this chat. Turning it on can come back with "
        "problems to fix first (two-step sign-in for each person, finishing the claim, or a Home Assistant "
        "setting that needs a restart): explain them plainly. Two-step sign-in is only for the household's own "
        "logins; never tell anyone to sign in as the 'Overture' setup account, which nobody has the password for. For the setting and restart, point the person to "
        "the 'Remote access' link under this chat's header, which has a button for it."
    )
    parameters = vol.Schema({vol.Required("enabled"): bool, vol.Optional("travel"): bool})

    async def _async_run(self, hass: HomeAssistant, args: dict[str, Any]) -> dict[str, Any]:
        from .remote_access import _remote  # noqa: PLC0415

        remote = _remote(hass)
        if remote is None:
            return {"error": "Remote access isn't available on this box."}
        if not args["enabled"]:
            return await remote.async_disable()
        return await remote.async_enable(args.get("travel"))


class SearchSupportNotesTool(_AdminTool):
    name = "overture_search_support"
    description = (
        "Search Overture's support notes for agents on overture.support: known workarounds, what not to "
        "do, and which help article to send the person to, for specific hardware (brands, models, Home "
        "Assistant integrations) and Overture features. Search by brand, model, integration domain or "
        "symptom, e.g. 'fronius no data' or 'airtouch zones'. Then read a match with overture_read_support_note. "
        "The search runs on this box; nothing about the home is sent."
    )
    parameters = vol.Schema({vol.Required("query"): str})

    async def _async_run(self, hass: HomeAssistant, args: dict[str, Any]) -> dict[str, Any]:
        from .support_notes import SupportNotesError, async_search  # noqa: PLC0415

        try:
            return await async_search(hass, args["query"])
        except SupportNotesError as err:
            return {"error": str(err)}


class ReadSupportNoteTool(_AdminTool):
    name = "overture_read_support_note"
    description = (
        "Read one Overture support note by its id from overture_search_support (Markdown: symptoms, "
        "workaround, do not, articles for the person). Use id 'rules' for the rules for agents working on an "
        "Overture home. Follow a note's 'Do not' section, and link its human articles rather than pasting them."
    )
    parameters = vol.Schema({vol.Required("id"): str})

    async def _async_run(self, hass: HomeAssistant, args: dict[str, Any]) -> dict[str, Any]:
        from .support_notes import SupportNotesError, async_read  # noqa: PLC0415

        try:
            return await async_read(hass, args["id"])
        except SupportNotesError as err:
            return {"error": str(err)}


class CheckUpdatesTool(_AdminTool):
    name = "overture_check_updates"
    description = "Check for a newer Overture release, and whether the Marketplace or Overture keeps it up to date."

    async def _async_run(self, hass: HomeAssistant, args: dict[str, Any]) -> dict[str, Any]:
        from .component_updates import COMPONENTS, UpdateError, async_check

        out = []
        for name in COMPONENTS:
            try:
                out.append(await async_check(hass, name))
            except UpdateError as err:
                out.append({"component": name, "error": str(err)})
        return {"components": out}


class InstallUpdateTool(_AdminTool):
    name = "overture_install_update"
    description = (
        "Install the latest Overture release, through the Marketplace when it manages "
        "Overture, otherwise straight from GitHub. A restart is needed afterwards."
    )
    parameters = vol.Schema({vol.Optional("component", default="overture"): vol.In(["overture"])})

    async def _async_run(self, hass: HomeAssistant, args: dict[str, Any]) -> dict[str, Any]:
        from .component_updates import UpdateError, async_install

        try:
            return await async_install(hass, args.get("component", "overture"))
        except UpdateError as err:
            return {"error": str(err)}


class RestartHomeAssistantTool(_AdminTool):
    name = "overture_restart_home_assistant"
    description = (
        "Restart Home Assistant so installed updates take effect. Only after the person says "
        "yes: it takes a minute or two and this chat starts over."
    )

    async def _async_run(self, hass: HomeAssistant, args: dict[str, Any]) -> dict[str, Any]:
        from homeassistant.helpers.event import async_call_later

        async def _restart(_now: Any) -> None:
            await hass.services.async_call("homeassistant", "restart")

        # A moment's delay so this answer reaches the person first
        async_call_later(hass, 5, _restart)
        return {"restarting": True, "message": "Home Assistant restarts in a few seconds."}


class ApplyThemeTool(_AdminTool):
    name = "overture_apply_theme"
    description = "Install the Conductor theme (light and dark) and make it Home Assistant's default theme."

    async def _async_run(self, hass: HomeAssistant, args: dict[str, Any]) -> dict[str, Any]:
        from .theme_installer import async_install_theme

        try:
            return await async_install_theme(hass, apply=True)
        except Exception as err:
            return {"error": f"The theme couldn't be applied: {err}"}


class BuildDashboardTool(_AdminTool):
    name = "overture_build_dashboard"
    description = (
        "Make the Overture dashboard (sidebar: Overture) from the equipment assigned to the "
        "Overture blueprints: today's Conductor signal and the household's choices, daily rhythms, "
        "the equipment, Overture's automations and what they did, the market signal, and an Energy "
        "view with the energy flow and solar, battery, home and car graphs. Fills the Energy "
        "dashboard settings only when they are empty. If the person has edited the dashboard it is "
        "left alone unless replace is true; ask before replacing their edits."
    )
    parameters = vol.Schema({vol.Optional("replace", default=False): bool})

    async def _async_run(self, hass: HomeAssistant, args: dict[str, Any]) -> dict[str, Any]:
        from .asset_assignments import automations_path
        from .dashboard_installer import async_build_dashboard
        from .setup_agent import _read_automations

        automations = await hass.async_add_executor_job(_read_automations, automations_path(hass))
        try:
            return await async_build_dashboard(hass, automations, force=bool(args.get("replace")))
        except Exception as err:
            return {"error": f"The dashboard couldn't be made: {err}"}


class _AddonTool(_AdminTool):
    async def _async_run(self, hass: HomeAssistant, args: dict[str, Any]) -> dict[str, Any]:
        from .addon_settings import AddonError

        try:
            return await self._async_addon(hass, args)
        except AddonError as err:
            return {"error": str(err)}

    async def _async_addon(self, hass: HomeAssistant, args: dict[str, Any]) -> dict[str, Any]:
        raise NotImplementedError


class ListAddonsTool(_AddonTool):
    name = "overture_list_addons"
    description = (
        "List the installed add-ons with their id, state, version and whether an update is "
        "waiting. With search, also list matching add-ons from the add-on store that aren't installed."
    )
    parameters = vol.Schema({vol.Optional("search"): str})

    async def _async_addon(self, hass: HomeAssistant, args: dict[str, Any]) -> dict[str, Any]:
        from .addon_settings import async_list_addons

        return await async_list_addons(hass, args.get("search"))


class GetAddonSettingsTool(_AddonTool):
    name = "overture_get_addon_settings"
    description = (
        "Read an add-on's settings (its Configuration tab options and the fields it accepts) and "
        "its start on boot, watchdog and auto update switches. Passwords and keys show as (set)."
    )
    parameters = vol.Schema({vol.Required("addon"): str})

    async def _async_addon(self, hass: HomeAssistant, args: dict[str, Any]) -> dict[str, Any]:
        from .addon_settings import async_get_settings

        return await async_get_settings(hass, args["addon"])


class SetAddonSettingsTool(_AddonTool):
    name = "overture_set_addon_settings"
    description = (
        "Change an add-on's settings. options holds only the settings to change, by the field "
        "names from overture_get_addon_settings; the rest are kept. Can't change passwords or "
        "keys. A running add-on needs a restart before new options take effect."
    )
    parameters = vol.Schema(
        {
            vol.Required("addon"): str,
            vol.Optional("options"): dict,
            vol.Optional("start_on_boot"): bool,
            vol.Optional("watchdog"): bool,
            vol.Optional("auto_update"): bool,
        }
    )

    async def _async_addon(self, hass: HomeAssistant, args: dict[str, Any]) -> dict[str, Any]:
        from .addon_settings import async_set_settings

        return await async_set_settings(
            hass,
            args["addon"],
            options=args.get("options"),
            start_on_boot=args.get("start_on_boot"),
            watchdog=args.get("watchdog"),
            auto_update=args.get("auto_update"),
        )


class AddonActionTool(_AddonTool):
    name = "overture_addon_action"
    description = (
        "Install an add-on from the store, update it, or start, stop or restart it. Only after "
        "the person says yes. Installing or updating can take a few minutes."
    )
    parameters = vol.Schema(
        {vol.Required("addon"): str, vol.Required("action"): vol.In(["install", "update", "start", "stop", "restart"])}
    )

    async def _async_addon(self, hass: HomeAssistant, args: dict[str, Any]) -> dict[str, Any]:
        from .addon_settings import async_action

        return await async_action(hass, args["addon"], args["action"])


# ---------------------------------------------------------------------- helpers


async def _async_edit_automations(hass: HomeAssistant, edit: Callable, error_type: type, path: Any) -> dict[str, Any]:
    from .setup_agent import _read_automations, _write_automations

    automations = await hass.async_add_executor_job(_read_automations, path)
    try:
        updated, result = edit(automations)
    except error_type as err:
        return {"error": str(err)}
    await hass.async_add_executor_job(_write_automations, path, updated)
    if hass.services.has_service("automation", "reload"):
        await hass.services.async_call("automation", "reload", blocking=True)
    return result


def _area_id(hass: HomeAssistant, name: str) -> str | None:
    name = name.strip()
    if not name:
        return None
    area_reg = ar.async_get(hass)
    return (area_reg.async_get_area_by_name(name) or area_reg.async_create(name)).id


def _label_names(hass: HomeAssistant) -> dict[str, str]:
    try:
        from homeassistant.helpers import label_registry as lr
    except ImportError:
        return {}
    return {label.label_id: label.name for label in lr.async_get(hass).async_list_labels()}


def _label_id(hass: HomeAssistant, name: str) -> str:
    from homeassistant.helpers import label_registry as lr

    label_reg = lr.async_get(hass)
    return (label_reg.async_get_label_by_name(name.strip()) or label_reg.async_create(name.strip())).label_id


def _flow_name(flow: dict[str, Any]) -> str:
    placeholders = (flow.get("context") or {}).get("title_placeholders") or {}
    return str(placeholders.get("name") or placeholders.get("model") or flow.get("handler", "device"))


def _step_type(result: dict[str, Any]) -> str:
    kind = result.get("type", "")
    return str(getattr(kind, "value", kind))


def _fill(text: str | None, placeholders: dict[str, Any]) -> str | None:
    if not text:
        return None
    try:
        return text.format_map(_Blank(placeholders))
    except (ValueError, IndexError):
        return text


class _Blank(dict):
    """Leaves unknown {placeholders} as they are instead of failing."""

    def __missing__(self, key: str) -> str:
        return "{" + key + "}"


async def _async_strings(hass: HomeAssistant, domain: str) -> dict[str, str]:
    try:
        from homeassistant.helpers.translation import async_get_translations

        return await async_get_translations(hass, hass.config.language, "config", [domain])
    except Exception:  # translations are a nicety
        return {}


def _serialize_fields(data_schema: Any) -> list[dict[str, Any]]:
    if data_schema is None:
        return []
    try:
        from homeassistant.helpers import config_validation as cv

        return to_field_list(data_schema, custom_serializer=cv.custom_serializer)
    except Exception:  # an unusual schema: still say which fields exist
        keys = getattr(data_schema, "schema", {}) or {}
        return [{"name": str(getattr(k, "schema", k)), "required": type(k).__name__ == "Required"} for k in keys]


async def _async_describe_step(hass: HomeAssistant, domain: str, result: dict[str, Any]) -> dict[str, Any]:
    """What the agent needs to know about a flow step, without echoing submitted values."""
    kind = _step_type(result)
    strings = await _async_strings(hass, domain)
    placeholders = result.get("description_placeholders") or {}
    base = f"component.{domain}.config"
    step_id = result.get("step_id")
    out: dict[str, Any] = {"integration": domain, "type": kind}

    if kind == "form":
        fields = _serialize_fields(result.get("data_schema"))
        for f in fields:
            label = strings.get(f"{base}.step.{step_id}.data.{f.get('name')}")
            hint = strings.get(f"{base}.step.{step_id}.data_description.{f.get('name')}")
            if label:
                f["label"] = label
            if hint:
                f["hint"] = _fill(hint, placeholders)
        errors = {
            name: strings.get(f"{base}.error.{code}") or code
            for name, code in (result.get("errors") or {}).items()
        }
        out.update(
            flow_id=result.get("flow_id"),
            step=step_id,
            title=_fill(strings.get(f"{base}.step.{step_id}.title"), placeholders),
            instructions=_fill(strings.get(f"{base}.step.{step_id}.description"), placeholders),
            fields=fields,
            errors=errors,
        )
    elif kind == "create_entry":
        out.update(added=result.get("title"), message="Added. This device is now set up.")
    elif kind == "abort":
        reason = result.get("reason")
        out.update(reason=reason, message=_fill(strings.get(f"{base}.abort.{reason}"), placeholders) or reason)
    elif kind == "menu":
        out.update(
            flow_id=result.get("flow_id"),
            step=step_id,
            options=result.get("menu_options"),
            message='Pick one by submitting {"next_step_id": <option>}.',
        )
    elif kind == "external":
        out.update(
            flow_id=result.get("flow_id"),
            message="This step is a sign-in on the maker's website. It is parked for now; leave it on the list.",
        )
    else:  # progress steps, such as a GitHub device code waiting to be entered
        out.update(
            flow_id=result.get("flow_id"),
            step=step_id,
            instructions=_fill(strings.get(f"{base}.progress.{result.get('progress_action')}"), placeholders),
            details=placeholders or None,
            message="Home Assistant is waiting on this step. Check again with overture_get_setup_form.",
        )
    return out
