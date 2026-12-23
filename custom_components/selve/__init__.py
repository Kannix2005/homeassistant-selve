"""
Support for Selve devices.
"""

from __future__ import annotations
import asyncio

from homeassistant.config_entries import ConfigEntry, ConfigEntryState
from homeassistant.core import HomeAssistant, ServiceCall, callback, ServiceResponse, SupportsResponse
from .const import DOMAIN, entry_name, signal_loaded
import logging
import voluptuous as vol
from homeassistant.const import CONF_PORT
from homeassistant.helpers import config_validation as cv
from homeassistant.exceptions import ConfigEntryNotReady, HomeAssistantError, ServiceValidationError
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.dispatcher import async_dispatcher_send
from selve import Selve, DutyCycleResponse, SenderEventResponse, CommeoDeviceEventResponse, SensorEventResponse, LogEventResponse, SenderTeachResultResponse, SensorTeachResultResponse, DeviceScanResultResponse, DeviceFunctions, DeviceType, SelveTypes, MovementState
from selve import DeviceCommandType, DriveCommandIveo, SenSimCommandType, TeachState, Util
from selve.util.errors import CommunicationError, PortError

_LOGGER = logging.getLogger(__name__)

PLATFORMS = ["cover", "binary_sensor", "sensor", "event"]

CONFIG_SCHEMA = vol.Schema(
    {
        DOMAIN: vol.Schema(
            {
                vol.Required(CONF_PORT): cv.string,
            }
        ),
    },
    extra=vol.ALLOW_EXTRA,
)


async def async_setup(hass: HomeAssistant, config: dict):
    """Set up the Selve component."""

    conf = config.get(DOMAIN)
    if conf is None:
        conf = {}

    hass.data[DOMAIN] = {}

    # Registered once and independent of the entry: automations are validated
    # against them, and a missing gateway gives a readable error.
    for name in SERVICE_SCHEMAS:
        hass.services.async_register(
            DOMAIN,
            name,
            _service_handler(hass, name),
            schema=SERVICE_SCHEMAS[name],
            supports_response=SupportsResponse.NONE if name in _NO_RESPONSE else SupportsResponse.OPTIONAL,
        )

    return True


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Set up platform from a ConfigEntry."""

    port = entry.data[CONF_PORT] if entry.data[CONF_PORT] is not None else "1"

    selvegat = SelveGateway(hass, entry)

    hass.data[DOMAIN][entry.entry_id] = selvegat
    try:
        await selvegat.async_setup()
    except Exception as ex:
        # Do not leave the open port or a half-set-up gateway behind: the
        # retry creates a new controller on the same port.
        hass.data[DOMAIN].pop(entry.entry_id, None)
        try:
            await selvegat.async_reset()
        except Exception:  # pylint: disable=broad-except
            _LOGGER.debug("Cleanup after failed setup failed", exc_info=True)
        # ConfigEntryNotReady (not PlatformNotReady) is what HA retries with
        # backoff on entry level — with the wrong one, a gateway that is
        # briefly absent at startup leaves the integration dead until the
        # user reloads it by hand.
        raise ConfigEntryNotReady(f"Connection error while connecting to {port}: {ex}") from ex
    return True


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry):
    """Unload a config entry."""
    controller = hass.data[DOMAIN][entry.entry_id]
    # Platforms are unloaded exactly once here; async_reset() must not unload
    # them again — the double unload made every reload fail with
    # "require_restart" and left all entities unavailable.
    unloaded = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)

    if unloaded:
        await controller.async_reset()
        hass.data[DOMAIN].pop(entry.entry_id)
    return unloaded


async def async_remove_config_entry_device(
    hass: HomeAssistant, entry: ConfigEntry, device_entry: dr.DeviceEntry
) -> bool:
    """Allow deleting a device in HA once the gateway no longer has the entry."""
    if entry.state is not ConfigEntryState.LOADED:
        return False  # the entries of the gateway are not known
    gateway = hass.data[DOMAIN][entry.entry_id]
    in_use = {gateway.gatewayId} | {
        f"{kind}{id}" for kind, entries in gateway.controller.devices.items() for id in entries
    }
    return not any(domain == DOMAIN and id in in_use for domain, id in device_entry.identifiers)


def _serialize_event_value(v):
    """Recursively convert non-JSON-serializable values to plain Python types."""
    from enum import Enum
    if isinstance(v, (str, int, float, bool, type(None))):
        return v
    if isinstance(v, (list, tuple)):
        return [_serialize_event_value(x) for x in v]
    if isinstance(v, dict):
        return {k: _serialize_event_value(val) for k, val in v.items()}
    if isinstance(v, Enum):
        return v.name
    if hasattr(v, 'cdata'):  # untangle.Element
        return v.cdata
    return str(v)


def _require(response, what):
    """Return the gateway response or raise if the gateway did not answer.

    The library returns False (or None) on a timeout or a gateway error.
    """
    if response is False or response is None:
        raise HomeAssistantError(f"No valid answer from the Selve gateway ({what})")
    return response


def _device_type(name):
    """Device list for a service's type; COMMEO is the protocol of type DEVICE."""
    return SelveTypes.DEVICE if name == "COMMEO" else SelveTypes[name]


def _commeo_only(device_type):
    """Reject IVEO: these services would drive the COMMEO device with the same id."""
    if device_type is SelveTypes.IVEO:
        raise ServiceValidationError("Type IVEO is not supported by this service, use DEVICE or COMMEO")


def _service_handler(hass, name):
    """Run a service on the loaded gateway and report errors readably."""
    async def wrapper(service: ServiceCall):
        gateway = next(
            (gateway for gateway in reversed(hass.data[DOMAIN].values())
             if gateway.config_entry.state is ConfigEntryState.LOADED),
            None,
        )
        if gateway is None:
            raise ServiceValidationError("The Selve gateway is not connected (integration not loaded)")
        try:
            return await getattr(gateway, name)(service)
        except ValueError as ex:
            # from the library, e.g. an invalid label
            raise ServiceValidationError(str(ex)) from ex
        except (OSError, PortError, CommunicationError) as ex:
            raise HomeAssistantError(f"No connection to the Selve gateway: {ex}") from ex
    return wrapper


def _enum(enum):
    return vol.In(list(enum.__members__))


def _schema(fields):
    # Extra keys were ignored so far, keep accepting them.
    return vol.Schema(fields, extra=vol.ALLOW_EXTRA)


_NUMBER = vol.Coerce(int)  # numbers come as int, float or numeric string
_PERCENT = vol.All(_NUMBER, vol.Range(min=0, max=100))
_ID = {vol.Required("id"): _NUMBER}
_TYPE = {vol.Required("type"): _enum(SelveTypes)}
_DRIVE_TYPE = {vol.Required("type"): vol.In(["DEVICE", "COMMEO", "IVEO"])}
_LABEL = {vol.Required("id"): _NUMBER, vol.Required("label"): cv.string}
_COMMAND = {vol.Optional("command", default="MANUAL"): _enum(DeviceCommandType)}


def _actuator_ids(value):
    """Actuator ids of a group: "3,5" or a list; an empty string is no member."""
    if isinstance(value, str):
        value = [part for part in value.split(",")] if value.strip() else []
    return [vol.All(vol.Coerce(int), vol.Range(min=0, max=63))(v) for v in cv.ensure_list(value)]

# Every registered service with its input schema (None: no fields).
# Defaults and required fields follow services.yaml.
SERVICE_SCHEMAS = {
    "ping_gateway": None,
    "gateway_state": None,
    "get_gateway_firmware_version": None,
    "get_gateway_serial": None,
    "get_gateway_spec": None,
    "reset": None,
    "factory_reset_gateway": None,
    "set_led": _schema({vol.Optional("state", default=True): cv.boolean}),
    "get_led": None,
    "update_all_devices": None,
    "set_forward": _schema({vol.Optional("state", default=True): cv.boolean}),
    "get_forward": None,
    "set_events": _schema({vol.Optional(k, default=True): cv.boolean for k in (
        "event_device", "event_sensor", "event_sender", "event_logging", "event_duty")}),
    "get_events": None,
    "get_duty": None,
    "get_rf": None,
    "set_duty": _schema({vol.Required("mode"): _NUMBER}),
    "set_rf": _schema({vol.Required("net_address"): _NUMBER, vol.Required("reset_count"): _NUMBER}),
    "get_temperature": None,

    "device_scan_start": None,
    "device_scan_stop": None,
    "device_scan_result": None,
    "device_save": _schema(_ID),
    "device_get_ids": None,
    "device_get_info": _schema(_ID),
    "device_get_values": _schema(_ID),
    "device_set_function": _schema({**_ID, vol.Required("function"): _enum(DeviceFunctions)}),
    "device_set_label": _schema(_LABEL),
    "device_set_type": _schema({**_ID, vol.Required("type"): _enum(DeviceType)}),
    "device_delete": _schema(_ID),
    "device_write_manual": _schema({
        **_ID, vol.Required("address"): _NUMBER, vol.Required("name"): cv.string,
        vol.Required("type"): _enum(DeviceType)}),
    "device_update_values": _schema(_ID),
    "device_set_value": _schema({**_ID, vol.Required("value"): _PERCENT, **_TYPE}),
    "device_set_target_value": _schema({**_ID, vol.Required("value"): _PERCENT, **_TYPE}),
    "device_set_state": _schema({**_ID, vol.Required("state"): _enum(MovementState), **_TYPE}),
    "device_move_up": _schema({**_ID, **_DRIVE_TYPE, **_COMMAND}),
    "device_move_down": _schema({**_ID, **_DRIVE_TYPE, **_COMMAND}),
    "device_move_pos1": _schema({**_ID, **_DRIVE_TYPE, **_COMMAND}),
    "device_move_pos2": _schema({**_ID, **_DRIVE_TYPE, **_COMMAND}),
    "device_move_pos": _schema({**_ID, **_DRIVE_TYPE, **_COMMAND, vol.Optional("position", default=0): _PERCENT}),
    "device_move_stop": _schema({**_ID, **_DRIVE_TYPE, **_COMMAND}),
    "device_move_step_up": _schema({**_ID, vol.Required("degrees"): _NUMBER, **_DRIVE_TYPE, **_COMMAND}),
    "device_move_step_down": _schema({**_ID, vol.Required("degrees"): _NUMBER, **_DRIVE_TYPE, **_COMMAND}),
    "device_save_pos1": _schema({**_ID, vol.Optional("type", default="DEVICE"): _enum(SelveTypes), **_COMMAND}),
    "device_save_pos2": _schema({**_ID, vol.Optional("type", default="DEVICE"): _enum(SelveTypes), **_COMMAND}),
    "command_result": None,

    "group_read": _schema(_ID),
    "group_write": _schema({**_ID, vol.Required("ids"): _actuator_ids, vol.Required("name"): cv.string}),
    "group_get_ids": None,
    "group_delete": _schema(_ID),
    "group_move_up": _schema({**_ID, **_COMMAND}),
    "group_move_down": _schema({**_ID, **_COMMAND}),
    "group_stop": _schema({**_ID, **_COMMAND}),

    "iveo_set_repeater": _schema({vol.Required("config"): vol.In(["NONE", "SINGLEREPEAT", "MULTIREPEAT"])}),
    "iveo_get_repeater": None,
    "iveo_set_label": _schema(_LABEL),
    "iveo_set_type": _schema({**_ID, vol.Required("activity"): _NUMBER, vol.Required("type"): _enum(DeviceType)}),
    "iveo_get_type": _schema(_ID),
    "iveo_get_ids": None,
    "iveo_factory_reset": _schema(_ID),
    "iveo_teach": _schema(_ID),
    "iveo_learn": _schema(_ID),
    "iveo_command_manual": _schema({**_ID, vol.Optional("command", default="STOP"): _enum(DriveCommandIveo)}),
    "iveo_command_automatic": _schema({**_ID, vol.Optional("command", default="STOP"): _enum(DriveCommandIveo)}),
    "iveo_command_result": None,

    "sensor_teach_start": None,
    "sensor_teach_stop": None,
    "sensor_teach_result": None,
    "sensor_get_ids": None,
    "sensor_get_info": _schema(_ID),
    "sensor_get_values": _schema(_ID),
    "sensor_set_label": _schema(_LABEL),
    "sensor_delete": _schema(_ID),
    "sensor_write_manual": _schema({**_ID, vol.Required("address"): _NUMBER, vol.Required("name"): cv.string}),
    "sensor_update_values": _schema(_ID),

    "sender_teach_start": None,
    "sender_teach_stop": None,
    "sender_teach_result": None,
    "sender_get_ids": None,
    "sender_get_info": _schema(_ID),
    "sender_get_values": _schema(_ID),
    "sender_set_label": _schema(_LABEL),
    "sender_delete": _schema(_ID),
    "sender_write_manual": _schema({
        **_ID, vol.Required("address"): _NUMBER, vol.Required("channel"): _NUMBER,
        vol.Required("reset_count"): _NUMBER, vol.Required("name"): cv.string}),
    "sender_update_values": _schema(_ID),

    "sensim_get_ids": None,
    "sensim_get_config": _schema(_ID),
    "sensim_set_config": _schema({**_ID, vol.Required("activity"): cv.boolean}),
    "sensim_get_values": _schema(_ID),
    "sensim_set_values": _schema({**_ID, **{vol.Optional(k, default=0): _NUMBER for k in (
        "wind_digital", "rain_digital", "temp_digital", "light_digital", "temp_analog", "wind_analog",
        "sun_1_analog", "day_light_analog", "sun_2_analog", "sun_3_analog")}}),
    "sensim_set_label": _schema(_LABEL),
    "sensim_drive": _schema({**_ID, vol.Required("command"): _enum(SenSimCommandType)}),
    "sensim_store": _schema({**_ID, vol.Required("actor_id"): _NUMBER}),
    "sensim_delete": _schema({**_ID, vol.Required("actor_id"): _NUMBER}),
    "sensim_factory": _schema(_ID),
    "sensim_get_test": _schema(_ID),
    "sensim_set_test": _schema({**_ID, vol.Required("test_mode"): _NUMBER}),

    "firmware_get_version": None,
    "firmware_update": None,
}

# Position the library assumes after an IVEO command (100 = closed, None = unknown)
_IVEO_POSITION = {
    DriveCommandIveo.UP: 0,
    DriveCommandIveo.DOWN: 100,
    DriveCommandIveo.POS1: 66,
    DriveCommandIveo.POS2: 33,
    DriveCommandIveo.STOP: None,
}

# update_all_devices never supported a response
_NO_RESPONSE = {"update_all_devices"}


class SelveGateway(object):
    """Manages a single selve gateway."""

    def __init__(self, hass, config_entry):
        """Initialize the system."""
        self.config_entry = config_entry
        self.hass = hass
        self.controller = None
        self.gatewayId = None
        self.gatewayFW = None
        self._taught_sender = None

    @property
    def port(self):
        """Return the host of this bridge."""
        return self.config_entry.data[CONF_PORT]

    @property
    def available(self):
        """Return availability - use cached value to avoid blocking."""
        # Return True if controller exists and is connected
        # Avoid blocking async calls that cause "event loop already running" errors
        return self.controller is not None

    async def async_check_available(self):
        """Async method to actually ping the gateway."""
        try:
            return await self.controller.pingGateway()
        except Exception:
            return False

    async def async_setup(self):
        port = self.port
        hass = self.hass
        loop=asyncio.get_running_loop()


        self.controller = Selve(port=port, logger=_LOGGER, loop=loop)
        await self.controller.setup(discover=True)

        self.gatewayId = await self.controller.getGatewaySerial()
        if not self.gatewayId:
            raise ConnectionError("Gateway did not report its serial number")
        self.gatewayFW = await self.controller.getGatewayFirmwareVersion() or None

        device_registry = dr.async_get(hass)
        gatRegistry = device_registry.async_get_or_create(
            config_entry_id=self.config_entry.entry_id,
            connections={},
            identifiers={(DOMAIN, self.gatewayId)},
            manufacturer="Selve",
            suggested_area="",
            name="Selve USB-RF Gateway",
            model="USB",
            model_id=self.gatewayId,
            sw_version=self.gatewayFW,
            hw_version="1",
        )
        self.controller.via_device = gatRegistry
        self.controller.gateway_id = self.gatewayId
        self.config_entry.async_on_unload(self.config_entry.add_update_listener(self.update_listener))

        self.controller.register_event_callback(self._event_callback)

        await hass.config_entries.async_forward_entry_setups(
            self.config_entry, PLATFORMS
        )

        return True

    async def _load(self, id, type):
        """Make a new or rewritten gateway entry usable without a reload.

        Only called for entries the user created. An event with an unknown id
        does not create entities: a running search has temporary actuators.
        """
        device = await self.controller.loadDevice(id, type)
        if device is None:
            _LOGGER.warning(
                "Could not read %s %s from the gateway, reload the integration to use it", type.name, id
            )
            return False
        async_dispatcher_send(self.hass, signal_loaded(self.config_entry), device)
        # After the entities: HA derives their displayed name from both names
        # when the device is renamed.
        dr.async_get(self.hass).async_get_or_create(
            config_entry_id=self.config_entry.entry_id,
            identifiers={(DOMAIN, f"{type.value}{id}")},
            name=entry_name(device),
        )
        return True

    async def _show_label(self, id, type):
        """Use a new label at once, but not for a found actuator that is not saved yet."""
        devices = dr.async_entries_for_config_entry(dr.async_get(self.hass), self.config_entry.entry_id)
        if any((DOMAIN, f"{type.value}{id}") in device.identifiers for device in devices):
            await self._load(id, type)

    def _remove(self, id, type):
        """Remove the device of an entry the user deleted, and with it its entities.

        HA restores what the user had set when the id is used again. That would
        give the next group in this slot the name of the deleted one.
        """
        devices, entities = dr.async_get(self.hass), er.async_get(self.hass)
        for device in dr.async_entries_for_config_entry(devices, self.config_entry.entry_id):
            if (DOMAIN, f"{type.value}{id}") not in device.identifiers:
                continue
            for entity in er.async_entries_for_device(entities, device.id, include_disabled_entities=True):
                entities.async_update_entity(entity.entity_id, name=None, area_id=None)
            devices.async_update_device(device.id, name_by_user=None, area_id=None)
            devices.async_remove_device(device.id)

    async def _load_taught_sender(self, id):
        if not await self._load(id, SelveTypes.SENDER):
            self._taught_sender = None

    def _get_device(self, id, type):
        """Return a known device or tell the user that the id does not exist."""
        device = self.controller.devices.get(type.value, {}).get(id)
        if device is None:
            raise ServiceValidationError(f"No Selve device with id {id} of type {type.name}")
        return device

    #Services

    
    async def ping_gateway(
            self, service: ServiceCall
    ) -> None:
        """Reset GW"""
        response = await self.controller.pingGateway()

        return {
            "state": response,
        }

    async def gateway_state(
            self, service: ServiceCall
    ) -> None:
        """Reset GW"""
        response = await self.controller.gatewayState()

        return {
            "state": response,
        }

    async def reset(
            self, service: ServiceCall
    ) -> None:
        """Reset GW"""
        response = await self.controller.resetGateway()

        return {
            "state": response is not False,
        }

    
    async def get_gateway_firmware_version(
            self, service: ServiceCall
    ) -> None:
        """"""
        response = await self.controller.getGatewayFirmwareVersion()

        return {
            "version": response,
        }
    
    async def get_gateway_serial(
            self, service: ServiceCall
    ) -> None:
        """"""
        response = await self.controller.getGatewaySerial()

        return {
            "state": response,
        }
    
    async def get_gateway_spec(
            self, service: ServiceCall
    ) -> None:
        """"""
        response = await self.controller.getGatewaySpec()

        return {
            "state": response,
        }
    
    async def factory_reset_gateway(
            self, service: ServiceCall
    ) -> None:
        """"""
        response = await self.controller.factoryResetGateway()

        return {
            "state": response,
        }
    
    async def update_all_devices(
            self, service: ServiceCall
    ) -> None:
        """"""
        response = await self.controller.updateAllDevices()

        return {
            "state": True,
        }
    
    async def set_forward(
            self, service: ServiceCall
    ) -> None:
        """"""
        state = service.data["state"]
        response = await self.controller.setForward(state)

        return {
            "state": response,
        }
    
    async def get_forward(
            self, service: ServiceCall
    ) -> None:
        """"""
        response = _require(await self.controller.getForward(), "get_forward")

        return {
            "forwarding": response.forwarding,
        }
    
    async def set_events(
            self, service: ServiceCall
    ) -> None:
        """"""
        
        eventDevice = service.data["event_device"]
        eventSensor = service.data["event_sensor"]
        eventSender = service.data["event_sender"]
        eventLogging = service.data["event_logging"]
        eventDuty = service.data["event_duty"]
        response = await self.controller.setEvents(eventDevice, eventSensor, eventSender, eventLogging, eventDuty)

        return {
            "state": response is not False,
        }
    
    async def get_events(
            self, service: ServiceCall
    ) -> None:
        """"""
        response = _require(await self.controller.getEvents(), "get_events")

        return {
            "eventDevice": response.eventDevice,
            "eventDuty": response.eventDuty,
            "eventLogging": response.eventLogging,
            "eventSender": response.eventSender,
            "eventSensor": response.eventSensor,
        }
    
    async def get_duty(
            self, service: ServiceCall
    ) -> None:
        """"""
        response = _require(await self.controller.getDuty(), "get_duty")

        return {
            "dutyMode": response.dutyMode,
            "rfTraffic": response.rfTraffic,
        }
    
    async def get_rf(
            self, service: ServiceCall
    ) -> None:
        """"""
        response = _require(await self.controller.getRF(), "get_rf")

        return {
            "iveoResetCount": response.iveoResetCount,
            "netAddress": response.netAddress,
            "parameters": response.parameters,
            "rfBaseId": response.rfBaseId,
            "rfIveoId": response.rfIveoId,
            "sensorNetAddress": response.sensorNetAddress,
            "rfSensorId": response.rfSensorId,
            "resetCount": response.resetCount,
        }
    
    async def set_duty(
            self, service: ServiceCall
    ) -> None:
        """Set duty cycle mode."""
        mode = int(service.data["mode"])
        response = await self.controller.setDuty(mode)

        return {
            "state": response,
        }
    
    async def set_rf(
            self, service: ServiceCall
    ) -> None:
        """Set RF parameters."""
        net_address = int(service.data["net_address"])
        reset_count = int(service.data["reset_count"])
        response = await self.controller.setRF(net_address, reset_count)

        return {
            "state": response,
        }
    
    async def get_temperature(
            self, service: ServiceCall
    ) -> None:
        """Get gateway temperature."""
        response = _require(await self.controller.getTemperature(), "get_temperature")

        return {
            "temperature": response.temperature,
        }
    
    async def device_scan_start(
            self, service: ServiceCall
    ) -> None:
        """"""
        response = await self.controller.scanStart()

        return {
            "state": response,
        }
    
    async def device_scan_stop(
            self, service: ServiceCall
    ) -> None:
        """"""
        response = await self.controller.scanStop()

        return {
            "state": response,
        }
    
    async def device_scan_result(
            self, service: ServiceCall
    ) -> None:
        """"""
        response = _require(await self.controller.scanResult(), "device_scan_result")

        return {
            "foundIds": response.foundIds,
            "noNewDevices": response.noNewDevices,
            "scanState": response.scanState,
        }
    
    async def device_save(
            self, service: ServiceCall
    ) -> None:
        """"""
        id = int(service.data["id"])
        response = await self.controller.deviceSave(id)
        if response:
            await self._load(id, SelveTypes.DEVICE)

        return {
            "state": response,
        }
    
    async def device_get_ids(
            self, service: ServiceCall
    ) -> None:
        """"""
        response = _require(await self.controller.deviceGetIds(), "device_get_ids")

        return {
            "state": response.ids,
        }
    
    async def device_get_info(
            self, service: ServiceCall
    ) -> None:
        """"""
        id = int(service.data["id"])
        response = _require(await self.controller.deviceGetInfo(id), "device_get_info")

        return {
            "name": response.name,
            "rfAddress": response.rfAddress,
            "deviceType": response.deviceType,
            "state": response.state,
        }
    
    async def device_get_values(
            self, service: ServiceCall
    ) -> None:
        """"""
        id = int(service.data["id"])
        response = _require(await self.controller.deviceGetValues(id), "device_get_values")

        return {
            "movementState": response.movementState,
            "value": response.value,
            "targetValue": response.targetValue,
            "unreachable": response.unreachable,
            "overload": response.overload,
            "obstructed": response.obstructed,
            "alarm": response.alarm,
            "lostSensor": response.lostSensor,
            "automaticMode": response.automaticMode,
            "gatewayNotLearned": response.gatewayNotLearned,
            "windAlarm": response.windAlarm,
            "rainAlarm": response.rainAlarm,
            "freezingAlarm": response.freezingAlarm,
            "dayMode": response.dayMode,
        }
    
    async def device_set_function(
            self, service: ServiceCall
    ) -> None:
        """"""
        id = int(service.data["id"])
        function = DeviceFunctions[service.data["function"]]
        response = await self.controller.deviceSetFunction(id, function)

        return {
            "state": response,
        }
    
    async def device_set_label(
            self, service: ServiceCall
    ) -> None:
        """"""
        id = int(service.data["id"])
        label = service.data["label"]
        response = await self.controller.deviceSetLabel(id, label)
        if response:
            await self._show_label(id, SelveTypes.DEVICE)

        return {
            "state": response,
        }
    
    async def device_set_type(
            self, service: ServiceCall
    ) -> None:
        """"""
        id = int(service.data["id"])
        type = DeviceType[service.data["type"]]
        response = await self.controller.deviceSetType(id, type)

        return {
            "state": response,
        }
    
    async def device_delete(
            self, service: ServiceCall
    ) -> None:
        """"""
        id = int(service.data["id"])
        response = await self.controller.deviceDelete(id)
        if response:
            self._remove(id, SelveTypes.DEVICE)

        return {
            "state": response,
        }
    
    async def device_write_manual(
            self, service: ServiceCall
    ) -> None:
        """"""
        id = int(service.data["id"])
        address = int(service.data["address"])
        name = service.data["name"]
        type = DeviceType[service.data["type"]]
        response = await self.controller.deviceWriteManual(id, address, name, type)
        if response:
            await self._load(id, SelveTypes.DEVICE)

        return {
            "state": response,
        }
    
    async def device_update_values(
            self, service: ServiceCall
    ) -> None:
        """"""
        id = int(service.data["id"])
        await self.controller.updateCommeoDeviceValuesAsync(id)

        return {
            "state": True,
        }
    
    async def device_set_value(
            self, service: ServiceCall
    ) -> None:
        """"""
        id = int(service.data["id"])
        value = int(service.data["value"])
        type = _device_type(service.data["type"])
        self._get_device(id, type)
        self.controller.setDeviceValue(id, value, type)

        return {
            "state": True,
        }
    
    async def device_set_target_value(
            self, service: ServiceCall
    ) -> None:
        """"""
        id = int(service.data["id"])
        value = int(service.data["value"])
        type = _device_type(service.data["type"])
        self._get_device(id, type)
        self.controller.setDeviceTargetValue(id, value, type)

        return {
            "state": True,
        }
    
    async def device_set_state(
            self, service: ServiceCall
    ) -> None:
        """"""
        id = int(service.data["id"])
        state = MovementState[service.data["state"]]
        type = _device_type(service.data["type"])
        self._get_device(id, type)
        self.controller.setDeviceState(id, state, type)

        return {
            "state": True,
        }
    
    async def device_move_up(
            self, service: ServiceCall
    ) -> None:
        """"""
        id = int(service.data["id"])
        type = _device_type(service.data["type"])
        command = DeviceCommandType[service.data["command"]]

        dev = self._get_device(id, type)
        response = await self.controller.moveDeviceUp(dev, command)

        return {
            "state": response is not False,
        }
    
    async def device_move_down(
            self, service: ServiceCall
    ) -> None:
        """"""
        id = int(service.data["id"])
        type = _device_type(service.data["type"])
        command = DeviceCommandType[service.data["command"]]

        dev = self._get_device(id, type)
        response = await self.controller.moveDeviceDown(dev, command)

        return {
            "state": response is not False,
        }
    
    async def device_move_pos1(
            self, service: ServiceCall
    ) -> None:
        """"""
        id = int(service.data["id"])
        type = _device_type(service.data["type"])
        command = DeviceCommandType[service.data["command"]]

        dev = self._get_device(id, type)
        response = await self.controller.moveDevicePos1(dev, command)

        return {
            "state": response is not False,
        }
    
    async def device_move_pos2(
            self, service: ServiceCall
    ) -> None:
        """"""
        id = int(service.data["id"])
        type = _device_type(service.data["type"])
        command = DeviceCommandType[service.data["command"]]

        dev = self._get_device(id, type)
        response = await self.controller.moveDevicePos2(dev, command)

        return {
            "state": response is not False,
        }
    
    async def device_move_pos(
            self, service: ServiceCall
    ) -> None:
        """"""
        id = int(service.data["id"])
        type = _device_type(service.data["type"])
        command = DeviceCommandType[service.data.get("command", "MANUAL")]
        position = int(service.data.get("position", 0))

        _commeo_only(type)
        dev = self._get_device(id, type)
        response = await self.controller.moveDevicePos(dev, position, command)

        return {
            "state": response is not False,
        }
    
    async def device_move_stop(
            self, service: ServiceCall
    ) -> None:
        """"""
        id = int(service.data["id"])
        type = _device_type(service.data["type"])
        command = DeviceCommandType[service.data["command"]]

        dev = self._get_device(id, type)
        response = await self.controller.stopDevice(dev, command)

        return {
            "state": response is not False,
        }
    
    async def device_move_step_up(
            self, service: ServiceCall
    ) -> None:
        """"""
        id = int(service.data["id"])
        degrees = int(service.data["degrees"])
        type = _device_type(service.data["type"])
        command = DeviceCommandType[service.data["command"]]

        _commeo_only(type)
        dev = self._get_device(id, type)
        response = await self.controller.moveDeviceStepUp(dev, degrees, command)

        return {
            "state": response is not False,
        }
    
    async def device_move_step_down(
            self, service: ServiceCall
    ) -> None:
        """"""
        id = int(service.data["id"])
        degrees = int(service.data["degrees"])
        type = _device_type(service.data["type"])
        command = DeviceCommandType[service.data["command"]]

        _commeo_only(type)
        dev = self._get_device(id, type)
        response = await self.controller.moveDeviceStepDown(dev, degrees, command)

        return {
            "state": response is not False,
        }
    
    async def device_save_pos1(
            self, service: ServiceCall
    ) -> None:
        """Save current position as Position 1."""
        id = int(service.data["id"])
        type = _device_type(service.data.get("type", "DEVICE"))
        command = DeviceCommandType[service.data.get("command", "MANUAL")]

        _commeo_only(type)
        dev = self._get_device(id, type)
        response = await self.controller.deviceSavePos1(dev, command)

        return {
            "state": response is not False,
        }
    
    async def device_save_pos2(
            self, service: ServiceCall
    ) -> None:
        """Save current position as Position 2."""
        id = int(service.data["id"])
        type = _device_type(service.data.get("type", "DEVICE"))
        command = DeviceCommandType[service.data.get("command", "MANUAL")]

        _commeo_only(type)
        dev = self._get_device(id, type)
        response = await self.controller.deviceSavePos2(dev, command)

        return {
            "state": response is not False,
        }
    
    async def command_result(
            self, service: ServiceCall
    ) -> None:
        """Get result of last command execution."""
        response = _require(await self.controller.commandResult(), "command_result")

        return {
            "command": response.command.name if hasattr(response.command, 'name') else str(response.command),
            "command_type": response.commandType.name if hasattr(response.commandType, 'name') else str(response.commandType),
            "executed": response.executed,
            "success_ids": response.successIds,
            "failed_ids": response.failedIds,
        }
    
    async def group_read(
            self, service: ServiceCall
    ) -> None:
        """"""
        id = int(service.data["id"])
        response = _require(await self.controller.groupRead(id), "group_read")

        return {
            "id": response.id,
            "mask": response.mask,
            "ids": Util.b64_mask_to_list(response.mask),
            "name": response.groupName,
        }
    
    async def group_write(
            self, service: ServiceCall
    ) -> None:
        """"""
        id = int(service.data["id"])
        name = str(service.data["name"])
        response = await self.controller.groupWrite(id, service.data["ids"], name)
        if response:
            await self._load(id, SelveTypes.GROUP)

        return {
            "state": response,
        }
    
    async def group_get_ids(
            self, service: ServiceCall
    ) -> None:
        """"""
        response = _require(await self.controller.groupGetIds(), "group_get_ids")

        return {
            "ids": response.ids,
        }
    
    async def group_delete(
            self, service: ServiceCall
    ) -> None:
        """"""
        id = int(service.data["id"])
        response = await self.controller.groupDelete(id)
        if response:
            self._remove(id, SelveTypes.GROUP)

        return {
            "state": response,
        }
    
    async def group_move_up(
            self, service: ServiceCall
    ) -> None:
        """"""
        id = int(service.data["id"])
        type = SelveTypes.GROUP
        command = DeviceCommandType[service.data["command"]]

        dev = self._get_device(id, type)
        response = await self.controller.moveGroupUp(dev, command)

        return {
            "state": response is not False,
        }
    
    async def group_move_down(
            self, service: ServiceCall
    ) -> None:
        """"""
        id = int(service.data["id"])
        type = SelveTypes.GROUP
        command = DeviceCommandType[service.data["command"]]

        dev = self._get_device(id, type)
        response = await self.controller.moveGroupDown(dev, command)

        return {
            "state": response is not False,
        }
    
    async def group_stop(
            self, service: ServiceCall
    ) -> None:
        """"""
        id = int(service.data["id"])
        type = SelveTypes.GROUP
        command = DeviceCommandType[service.data["command"]]

        dev = self._get_device(id, type)
        response = await self.controller.stopGroup(dev, command)

        return {
            "state": response is not False,
        }
    
    async def iveo_set_repeater(
            self, service: ServiceCall
    ) -> None:
        """"""
        config = service.data["config"]
        conf = 0
        if config == "SINGLEREPEAT":
            conf = 1
        if config == "MULTIREPEAT":
            conf = 2
        response = await self.controller.iveoSetRepeater(conf)

        return {
            "state": response,
        }
    
    async def iveo_get_repeater(
            self, service: ServiceCall
    ) -> None:
        """"""
        response = _require(await self.controller.iveoGetRepeater(), "iveo_get_repeater")

        return {
            "repeater_state": response.repeaterState.name,
        }
    
    async def iveo_set_label(
            self, service: ServiceCall
    ) -> None:
        """"""
        id = int(service.data["id"])
        label = service.data["label"]
        response = await self.controller.iveoSetLabel(id, label)
        if response:
            await self._show_label(id, SelveTypes.IVEO)

        return {
            "state": response,
        }
    
    async def iveo_set_type(
            self, service: ServiceCall
    ) -> None:
        """"""
        id = int(service.data["id"])
        activity = int(service.data["activity"])
        type = DeviceType[service.data["type"]]
        response = await self.controller.iveoSetType(id, activity, type)
        if response and activity:
            await self._load(id, SelveTypes.IVEO)

        return {
            "state": response,
        }
    
    async def iveo_get_type(
            self, service: ServiceCall
    ) -> None:
        """"""
        id = int(service.data["id"])
        response = _require(await self.controller.iveoGetType(id), "iveo_get_type")

        return {
            "name": response.name,
            "activity": response.activity,
            "device_type": response.deviceType,
        }
    
    async def iveo_get_ids(
            self, service: ServiceCall
    ) -> None:
        """"""
        response = _require(await self.controller.iveoGetIds(), "iveo_get_ids")

        return {
            "ids": response.ids,
        }
    
    async def iveo_factory_reset(
            self, service: ServiceCall
    ) -> None:
        """"""
        id = int(service.data["id"])
        response = await self.controller.iveoFactoryReset(id)
        if response:
            self._remove(id, SelveTypes.IVEO)

        return {
            "state": response,
        }
    
    async def iveo_teach(
            self, service: ServiceCall
    ) -> None:
        """"""
        id = int(service.data["id"])
        response = await self.controller.iveoTeach(id)

        return {
            "state": response,
        }
    
    async def iveo_learn(
            self, service: ServiceCall
    ) -> None:
        """"""
        id = int(service.data["id"])
        response = await self.controller.iveoLearn(id)

        return {
            "state": response,
        }
    
    async def iveo_command_manual(
            self, service: ServiceCall
    ) -> None:
        """"""
        id = int(service.data["id"])
        command = DriveCommandIveo[service.data["command"]]
        response = await self.controller.iveoCommandManual(id, command)
        if response and command in _IVEO_POSITION and id in self.controller.devices[SelveTypes.IVEO.value]:
            # IVEO never reports a position, so the cover has to be told.
            self.controller.setDeviceValue(id, _IVEO_POSITION[command], SelveTypes.IVEO)
            self.controller.setDeviceTargetValue(id, _IVEO_POSITION[command], SelveTypes.IVEO)

        return {
            "state": response,
        }
    
    async def iveo_command_automatic(
            self, service: ServiceCall
    ) -> None:
        """"""
        id = int(service.data["id"])
        command = DriveCommandIveo[service.data["command"]]
        response = await self.controller.iveoCommandAutomatic(id, command)

        return {
            "state": response,
        }
    
    async def iveo_command_result(
            self, service: ServiceCall
    ) -> None:
        """Get result of last iveo command execution."""
        response = _require(await self.controller.iveoCommandResult(), "iveo_command_result")

        return {
            "command": response.command.name if hasattr(response.command, 'name') else str(response.command),
            "state": response.state.name if hasattr(response.state, 'name') else str(response.state),
            "executed_ids": response.executedIds,
        }
    
    async def sensor_teach_start(
            self, service: ServiceCall
    ) -> None:
        """"""
        response = await self.controller.sensorTeachStart()

        return {
            "state": response,
        }
    
    async def sensor_teach_stop(
            self, service: ServiceCall
    ) -> None:
        """"""
        response = await self.controller.sensorTeachStop()

        return {
            "state": response,
        }
    
    async def sensor_teach_result(
            self, service: ServiceCall
    ) -> None:
        """"""
        response = _require(await self.controller.sensorTeachResult(), "sensor_teach_result")

        return {
            "teach_state": response.teachState,
            "time_left": response.timeLeft,
            "found_id": response.foundId,
        }
    
    async def sensor_get_ids(
            self, service: ServiceCall
    ) -> None:
        """"""
        response = _require(await self.controller.sensorGetIds(), "sensor_get_ids")

        return {
            "ids": response.ids,
        }
    
    async def sensor_get_info(
            self, service: ServiceCall
    ) -> None:
        """"""
        id = int(service.data["id"])
        response = _require(await self.controller.sensorGetInfo(id), "sensor_get_info")

        return {
            "name": response.name,
            "rf_address": response.rfAddress,
        }
    
    async def sensor_get_values(
            self, service: ServiceCall
    ) -> None:
        """"""
        id = int(service.data["id"])
        response = _require(await self.controller.sensorGetValues(id), "sensor_get_values")

        return {
            "wind_digital": response.windDigital,
            "rain_digital": response.rainDigital,
            "temp_digital": response.tempDigital,
            "light_digital": response.lightDigital,
            "sensor_state": response.sensorState,
            "temp_analog": response.tempAnalog,
            "wind_analog": response.windAnalog,
            "sun_1_analog": response.sun1Analog,
            "day_light_analog": response.dayLightAnalog,
            "sun_2_analog": response.sun2Analog,
            "sun_3_analog": response.sun3Analog,
        }
    
    async def sensor_set_label(
            self, service: ServiceCall
    ) -> None:
        """"""
        id = int(service.data["id"])
        label = service.data["label"]
        response = await self.controller.sensorSetLabel(id, label)

        return {
            "state": response,
        }
    
    async def sensor_delete(
            self, service: ServiceCall
    ) -> None:
        """"""
        id = int(service.data["id"])
        response = await self.controller.sensorDelete(id)

        return {
            "state": response,
        }
    
    async def sensor_write_manual(
            self, service: ServiceCall
    ) -> None:
        """"""
        id = int(service.data["id"])
        address = int(service.data["address"])
        name = service.data["name"]
        response = await self.controller.sensorWriteManual(id, address, name)

        return {
            "state": response,
        }
    
    async def sensor_update_values(
            self, service: ServiceCall
    ) -> None:
        """"""
        id = int(service.data["id"])
        await self.controller.updateSensorValuesAsync(id)

        return {
            "state": True,
        }
    
    async def sender_teach_start(
            self, service: ServiceCall
    ) -> None:
        """"""
        response = await self.controller.senderTeachStart()

        return {
            "state": response,
        }
    
    async def sender_teach_stop(
            self, service: ServiceCall
    ) -> None:
        """"""
        response = await self.controller.senderTeachStop()

        return {
            "state": response,
        }
    
    async def sender_teach_result(
            self, service: ServiceCall
    ) -> None:
        """"""
        response = _require(await self.controller.senderTeachResult(), "sender_teach_result")

        return {
            "name": response.name,
            "teach_state": response.teachState,
            "time_left": response.timeLeft,
            "sender_id": response.senderId,
            "sender_event": response.senderEvent,
        }
    
    async def sender_get_ids(
            self, service: ServiceCall
    ) -> None:
        """"""
        response = _require(await self.controller.senderGetIds(), "sender_get_ids")

        return {
            "ids": response.ids,
        }
    
    async def sender_get_info(
            self, service: ServiceCall
    ) -> None:
        """"""
        id = int(service.data["id"])
        response = _require(await self.controller.senderGetInfo(id), "sender_get_info")

        return {
            "name": response.name,
            "rf_address": response.rfAddress,
            "rf_channel": response.rfChannel,
            "rf_reset_count": response.rfResetCount,
        }
    
    async def sender_get_values(
            self, service: ServiceCall
    ) -> None:
        """"""
        id = int(service.data["id"])
        response = _require(await self.controller.senderGetValues(id), "sender_get_values")

        return {
            "last_event": response.lastEvent,
        }
    
    async def sender_set_label(
            self, service: ServiceCall
    ) -> None:
        """"""
        id = int(service.data["id"])
        label = service.data["label"]
        response = await self.controller.senderSetLabel(id, label)
        if response:
            await self._show_label(id, SelveTypes.SENDER)

        return {
            "state": response,
        }
    
    async def sender_delete(
            self, service: ServiceCall
    ) -> None:
        """"""
        id = int(service.data["id"])
        response = await self.controller.senderDelete(id)
        if response:
            self._remove(id, SelveTypes.SENDER)

        return {
            "state": response,
        }
    
    async def sender_write_manual(
            self, service: ServiceCall
    ) -> None:
        """"""
        id = int(service.data["id"])
        address = int(service.data["address"])
        channel = int(service.data["channel"])
        reset_count = int(service.data["reset_count"])
        name = service.data["name"]
        response = await self.controller.senderWriteManual(id, address, channel, reset_count, name)
        if response:
            await self._load(id, SelveTypes.SENDER)

        return {
            "state": response,
        }
    
    async def sender_update_values(
            self, service: ServiceCall
    ) -> None:
        """"""
        id = int(service.data["id"])
        await self.controller.updateSenderValuesAsync(id)

        return {
            "state": True,
        }
    
    # SenSim Services

    async def sensim_get_ids(
            self, service: ServiceCall
    ) -> None:
        """Get all SenSim IDs."""
        response = _require(await self.controller.senSimGetIds(), "sensim_get_ids")

        return {
            "ids": response.ids,
        }
    
    async def sensim_get_config(
            self, service: ServiceCall
    ) -> None:
        """Get SenSim configuration."""
        id = int(service.data["id"])
        response = _require(await self.controller.senSimGetConfig(id), "sensim_get_config")

        return {
            "name": response.name,
            "sensim_id": response.senSimId,
            "activity": response.activity,
        }
    
    async def sensim_set_config(
            self, service: ServiceCall
    ) -> None:
        """Set SenSim configuration (activity)."""
        id = int(service.data["id"])
        activity = bool(service.data["activity"])
        response = await self.controller.senSimSetConfig(id, activity)

        return {
            "state": response,
        }
    
    async def sensim_get_values(
            self, service: ServiceCall
    ) -> None:
        """Get SenSim sensor values."""
        id = int(service.data["id"])
        response = _require(await self.controller.senSimGetValues(id), "sensim_get_values")

        return {
            "wind_digital": response.windDigital.value if hasattr(response.windDigital, 'value') else response.windDigital,
            "rain_digital": response.rainDigital.value if hasattr(response.rainDigital, 'value') else response.rainDigital,
            "temp_digital": response.tempDigital.value if hasattr(response.tempDigital, 'value') else response.tempDigital,
            "light_digital": response.lightDigital.value if hasattr(response.lightDigital, 'value') else response.lightDigital,
            "temp_analog": response.tempAnalog,
            "wind_analog": response.windAnalog,
            "sun_1_analog": response.sun1Analog,
            "day_light_analog": response.dayLightAnalog,
            "sun_2_analog": response.sun2Analog,
            "sun_3_analog": response.sun3Analog,
        }
    
    async def sensim_set_values(
            self, service: ServiceCall
    ) -> None:
        """Set SenSim sensor values."""
        id = int(service.data["id"])
        wind_digital = int(service.data.get("wind_digital", 0))
        rain_digital = int(service.data.get("rain_digital", 0))
        temp_digital = int(service.data.get("temp_digital", 0))
        light_digital = int(service.data.get("light_digital", 0))
        temp_analog = int(service.data.get("temp_analog", 0))
        wind_analog = int(service.data.get("wind_analog", 0))
        sun_1_analog = int(service.data.get("sun_1_analog", 0))
        day_light_analog = int(service.data.get("day_light_analog", 0))
        sun_2_analog = int(service.data.get("sun_2_analog", 0))
        sun_3_analog = int(service.data.get("sun_3_analog", 0))
        response = await self.controller.senSimSetValues(
            id, wind_digital, rain_digital, temp_digital, light_digital,
            temp_analog, wind_analog, sun_1_analog, day_light_analog,
            sun_2_analog, sun_3_analog
        )

        return {
            "state": response,
        }
    
    async def sensim_set_label(
            self, service: ServiceCall
    ) -> None:
        """Set SenSim label."""
        id = int(service.data["id"])
        label = service.data["label"]
        response = await self.controller.senSimSetLabel(id, label)

        return {
            "state": response,
        }
    
    async def sensim_drive(
            self, service: ServiceCall
    ) -> None:
        """Drive SenSim (send simulated sensor values to actuators)."""
        id = int(service.data["id"])
        command = SenSimCommandType[service.data["command"]]
        response = await self.controller.senSimDrive(id, command)

        return {
            "state": response,
        }
    
    async def sensim_store(
            self, service: ServiceCall
    ) -> None:
        """Store SenSim to actor."""
        id = int(service.data["id"])
        actor_id = int(service.data["actor_id"])
        response = await self.controller.senSimStore(id, actor_id)

        return {
            "state": response,
        }
    
    async def sensim_delete(
            self, service: ServiceCall
    ) -> None:
        """Delete SenSim from actor."""
        id = int(service.data["id"])
        actor_id = int(service.data["actor_id"])
        response = await self.controller.senSimDelete(id, actor_id)

        return {
            "state": response,
        }
    
    async def sensim_factory(
            self, service: ServiceCall
    ) -> None:
        """Factory reset SenSim."""
        id = int(service.data["id"])
        response = await self.controller.senSimFactory(id)

        return {
            "state": response,
        }
    
    async def sensim_get_test(
            self, service: ServiceCall
    ) -> None:
        """Get SenSim test mode."""
        id = int(service.data["id"])
        response = _require(await self.controller.senSimGetTest(id), "sensim_get_test")

        return {
            "id": response.id,
            "test_mode": response.testMode,
        }
    
    async def sensim_set_test(
            self, service: ServiceCall
    ) -> None:
        """Set SenSim test mode."""
        id = int(service.data["id"])
        test_mode = int(service.data["test_mode"])
        response = await self.controller.senSimSetTest(id, test_mode)

        return {
            "state": response,
        }
    
    # Firmware Services

    async def firmware_get_version(
            self, service: ServiceCall
    ) -> None:
        """Get firmware version information."""
        response = _require(await self.controller.firmwareGetVersion(), "firmware_get_version")

        return {
            "version": response.version if hasattr(response, 'version') else "unknown",
            "state": response.state if hasattr(response, 'state') else "unknown",
        }
    
    async def firmware_update(
            self, service: ServiceCall
    ) -> None:
        """Trigger firmware update."""
        response = await self.controller.firmwareUpdate()

        return {
            "state": response,
        }
    
    async def set_led(
            self, service: ServiceCall
    ) -> ServiceResponse:
        """Set LED"""
        state = service.data["state"]
        await self.controller.setLED(state)
        response = _require(await self.controller.getLED(), "set_led")

        return {
            "state": response.ledmode,
        }
    
    async def get_led(
            self, service: ServiceCall
    ) -> ServiceResponse:
        """Set LED"""
        response = _require(await self.controller.getLED(), "get_led")

        return {
            "state": response.ledmode,
        }


    #Listeners
    async def update_listener(self, hass: HomeAssistant, entry: ConfigEntry):
        """Handle options update."""
        await hass.config_entries.async_reload(entry.entry_id)

    #Callbacks

    @callback
    def _event_callback(self, response):
        """Is called when an event arrives."""

        event_data = {}

        if isinstance(response, SenderEventResponse):

            event_data = {
                "device_id": self.gatewayId,
                "type": "sender_event",
                "senderName": response.senderName,
                "id": response.id,
                "event": response.event,
                "parameters": response.parameters
            }

        
        if isinstance(response, DutyCycleResponse):
            
            event_data = {
                "device_id": self.gatewayId,
                "type": "dutycycle_event",
                "mode": response.mode,
                "traffic": response.traffic
            }

        if isinstance(response, CommeoDeviceEventResponse):
            
            event_data = {
                "device_id": self.gatewayId,
                "type": "commeo_event",
                "parameters": response.parameters,
                "actorState": response.actorState,
                "alarm": response.alarm,
                "automaticMode": response.automaticMode,
                "dayMode": response.dayMode,
                "deviceType": response.deviceType,
                "freezingAlarm": response.freezingAlarm,
                "gatewayNotLearned": response.gatewayNotLearned,
                "id": response.id,
                "lostSensor": response.lostSensor,
                "name": response.name,
                "obstructed": response.obstructed,
                "overload": response.overload,
                "rainAlarm": response.rainAlarm,
                "targetValue": response.targetValue,
                "value": response.value,
                "unreachable": response.unreachable,
                "windAlarm": response.windAlarm
            }

        if isinstance(response, SensorEventResponse):
            
            event_data = {
                "device_id": self.gatewayId,
                "type": "sensor_event",
                "dayLightAnalog": response.dayLightAnalog,
                "id": response.id,
                "lightDigital": response.lightDigital,
                "name": response.name,
                "parameters": response.parameters,
                "rainDigital": response.rainDigital,
                "sensorState": response.sensorState,
                "sun1Analog": response.sun1Analog,
                "sun2Analog": response.sun2Analog,
                "sun3Analog": response.sun3Analog,
                "tempAnalog": response.tempAnalog,
                "tempDigital": response.tempDigital,
                "windAnalog": response.windAnalog,
                "windDigital": response.windDigital
            }

        if isinstance(response, LogEventResponse):
            
            event_data = {
                "device_id": self.gatewayId,
                "type": "log_event",
                "parameters": response.parameters,
                "logCode": response.logCode,
                "logDescription": response.logDescription,
                "logStamp": response.logStamp,
                "logType": response.logType,
                "logValue": response.logValue,
                "name": response.name
            }
        

        if isinstance(response, SenderTeachResultResponse):
            
            event_data = {
                "device_id": self.gatewayId,
                "type": "sender_teach_event",
                "parameters": response.parameters,
                "name": response.name,
                "senderEvent": response.senderEvent,
                "senderId": response.senderId,
                "teachState": response.teachState,
                "timeLeft": response.timeLeft
            }

            # The success may be reported more than once.
            if response.teachState is not TeachState.END_SUCCESS:
                self._taught_sender = None
            elif response.senderId >= 0 and response.senderId != self._taught_sender:
                self._taught_sender = response.senderId
                self.config_entry.async_create_background_task(
                    self.hass, self._load_taught_sender(response.senderId), "selve load taught sender"
                )

        if isinstance(response, SensorTeachResultResponse):
            
            event_data = {
                "device_id": self.gatewayId,
                "type": "sensor_teach_event",
                "parameters": response.parameters,
                "foundId": response.foundId,
                "name": response.name,
                "teachState": response.teachState,
                "timeLeft": response.timeLeft
            }

        if isinstance(response, DeviceScanResultResponse):
            event_data = {
                "device_id": self.gatewayId,
                "type": "device_scan_event",
                "parameters": response.parameters,
                "name": response.name,
                "foundIds": response.foundIds,
                "noNewDevices": response.noNewDevices,
                "scanState": response.scanState
            }

        if not event_data:
            event_data = {
                "device_id": self.gatewayId,
                "type": "unknown_event"
            }

        self.hass.bus.async_fire("selve_event", {k: _serialize_event_value(v) for k, v in event_data.items()})


    async def async_reset(self):
        """Stop the gateway connection.

        Platform unload is async_unload_entry's job — doing it here as well
        unloaded every platform twice and broke config entry reloads.
        """
        if self.port is None:
            return True

        if self.controller is None:
            return True

        await self.controller.stopGateway()
