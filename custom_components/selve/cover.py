"""
Support for Selve cover - shutters etc.
"""
from .const import DOMAIN, add_loaded_entities, entry_name, via_gateway
import logging
from selve import Selve

from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.components.cover import (
    CoverDeviceClass,
    CoverEntity,
    ATTR_POSITION,
    CoverEntityFeature,
)
from homeassistant.helpers.entity import DeviceInfo
from homeassistant.config_entries import ConfigEntry
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.restore_state import RestoredExtraData, RestoreEntity
from .const import DOMAIN

DEPENDENCIES = ["selve"]

_LOGGER = logging.getLogger(__name__)

SELVE_CLASSTYPES = {
    0: None,
    1: CoverDeviceClass.SHUTTER,
    2: CoverDeviceClass.BLIND,
    3: CoverDeviceClass.AWNING,
    4: None,
    5: None,
    6: None,
    7: None,
    8: None,
    9: None,
    10: None,
    11: None,
}


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
    discovery_info=None,
):
    selve: Selve = hass.data[DOMAIN][config_entry.entry_id].controller

    devicelist = []
    for id in selve.devices["device"]:
        devicelist.append(SelveCover(selve.devices["device"][id], selve, config_entry))

    for id in selve.devices["iveo"]:
        devicelist.append(SelveCover(selve.devices["iveo"][id], selve, config_entry))

    for id in selve.devices["group"]:
        devicelist.append(SelveCover(selve.devices["group"][id], selve, config_entry))

    async_add_entities(devicelist, True)

    add_loaded_entities(
        hass, config_entry, async_add_entities,
        lambda device: [SelveCover(device, selve, config_entry)]
        if device.device_type.value in ("device", "iveo", "group") else [],
    )


class SelveCover(CoverEntity, RestoreEntity):
    """Representation a Selve Cover."""

    def __init__(self, device, selve, config_entry) -> None:
        self.selve_device = device
        self.selve_device.openState = 50
        self.selve = selve
        self._config_entry = config_entry
        self._name = entry_name(self.selve_device)
        self._kind = self.selve_device.device_type.value
        # Fixed: the registry must never see another id for the same cover.
        self._unique_id = self._kind + str(self.selve_device.id)

    @property
    def open_close_fix(self) -> bool:
        """Return True if the open/close boundary fix is enabled."""
        return self._config_entry.options.get("open_close_fix", False)

    @property
    def available(self) -> bool:
        """Bind availability to the gateway connection and the gateway's entry.

        Without this, entities on a dead gateway kept their last (frozen)
        state for hours and commands vanished without any visible failure.
        """
        if self.selve_device.id not in self.selve.devices[self._kind]:
            return False  # deleted
        connected = getattr(self.selve, "connected", None)
        if connected is None:  # older library without the property
            return True
        return bool(connected)

    @property
    def unique_id(self):
        """Return the unique id base on the id returned by gateway."""
        return self._unique_id

    @property
    def name(self):
        """Return the name of the device."""
        return self._name

    async def async_added_to_hass(self) -> None:
        """Run when this Entity has been added to HA."""
        # Values are already fresh from the gateway discovery at startup,
        # no extra serial round-trip needed here. IVEO is one-way: the gateway
        # does not know the position, so use the one from before the restart.
        if self.isIveo and (last := await self.async_get_last_extra_data()):
            value = last.as_dict().get("value")
            self.selve_device.value = value
            self.selve_device.targetValue = value
        self.selve.register_callback(self._on_device_update)

    @property
    def extra_restore_state_data(self) -> RestoredExtraData | None:
        """Position to restore; unlike the state also valid while unavailable."""
        if not self.isIveo:
            return None
        return RestoredExtraData({"value": self.selve_device.value})

    async def async_will_remove_from_hass(self) -> None:
        """Entity being removed from hass."""
        self.selve.remove_callback(self._on_device_update)

    @callback
    def _on_device_update(self, device=None) -> None:
        """Write state only when our own device changed."""
        if device is not None:
            if (
                getattr(device, "id", None) != self.selve_device.id
                or getattr(device, "device_type", None)
                != self.selve_device.device_type
            ):
                return
            if self.isIveo and device is not self.selve_device:
                # read again from the gateway, which does not know the position
                device.state = self.selve_device.state
                device.value = self.selve_device.value
                device.targetValue = self.selve_device.targetValue
            # discovery may replace the stored object - follow it
            self.selve_device = device
        self.async_write_ha_state()

    async def async_update(self):
        """Update method. Not needed when using callbacks."""

        # self.controller.state = self.controller.gatewayState()

        # self.controller.updateAllDevices()

        if self.isCommeo and not self.isGroup:
            await self.selve.updateCommeoDeviceValuesAsync(self.selve_device.id)

    @property
    def isCommeo(self):
        return self.selve_device.communicationType.name == "COMMEO"

    @property
    def isIveo(self):
        return self.selve_device.communicationType.name == "IVEO"

    @property
    def isGroup(self):
        return self.selve_device.device_type.name == "GROUP"

    @property
    def should_poll(self):
        # Disable polling when using push
        return False

    @property
    def supported_features(self):
        """Flag supported features."""
        if self.isGroup:
            return (
                CoverEntityFeature.OPEN
                | CoverEntityFeature.CLOSE
                | CoverEntityFeature.STOP
            )

        if self.isCommeo:
            return (
                CoverEntityFeature.OPEN
                | CoverEntityFeature.CLOSE
                | CoverEntityFeature.STOP
                | CoverEntityFeature.SET_POSITION
                | CoverEntityFeature.OPEN_TILT
                | CoverEntityFeature.CLOSE_TILT
                | CoverEntityFeature.STOP_TILT
            )
        elif self.isIveo:
            return (
                CoverEntityFeature.OPEN
                | CoverEntityFeature.CLOSE
                | CoverEntityFeature.STOP
                | CoverEntityFeature.OPEN_TILT
                | CoverEntityFeature.CLOSE_TILT
                | CoverEntityFeature.STOP_TILT
            )
        else:
            return CoverEntityFeature(0)

    @property
    def device_info(self) -> DeviceInfo:
        """Return the device info."""
        # fwV = self.controller.getGatewayFirmwareVersion()
        # gId = self.controller.getGatewaySerial()
        return DeviceInfo(
            identifiers={
                # Serial numbers are unique identifiers within a specific domain
                (DOMAIN, self.unique_id)
            },
            name=self.name,
            manufacturer="Selve",
            model=self.selve_device.communicationType.name,
            sw_version="1",
            **via_gateway(self.selve),
        )

    @property
    def current_cover_position(self):
        """
        Return current position of cover.
        0 is closed, 100 is fully open.
        When open_close_fix is enabled, values 0-1 are clamped to 0 (closed)
        and values 99-100 are clamped to 100 (open) to fix incorrect state
        reporting for covers that report 99 when fully open or 1 when fully closed.
        """
        if self.isGroup:
            # A group has no position of its own. Reporting 50 made is_closed
            # permanently False, so automations checking a group never worked.
            return None

        value = self.selve_device.value
        if value is None:
            # Gateway reported "position unknown" (0x8000 sentinel) or an
            # IVEO send was never confirmed — better no position than a wrong one.
            return None
        if self.open_close_fix:
            value = (
                0 if value < 2
                else 100 if value > 98
                else value
            )
        return 100 - value

    @property
    def current_cover_tilt_position(self):
        """
        Return current position of cover.
        2 is closed, 98 is fully open. Can be reversed by options.
        """
        # if self.isCommeo:

        if self.isGroup:
            return None

        if self.selve_device.value is None:
            return None
        value = (
            2
            if self.selve_device.value < 2
            else 98
            if self.selve_device.value > 98
            else self.selve_device.value
        )
        # if self.controller.config.get("switch_dir"):
        #    return value

        return 100 - value

    @property
    def assumed_state(self) -> bool:
        """IVEO is one-way and groups have no position of their own.

        Their state is only a guess (e.g. "open" after a restart while the
        screen is actually closed), so the frontend must keep open and close
        enabled instead of greying out the button the guess says is pointless.
        """
        return self.isIveo or self.isGroup

    @property
    def is_closed(self):
        """Return if the cover is closed."""
        if self.current_cover_position is not None:
            #    if self.controller.config.get("switch_dir"):
            #        return self.current_cover_position == 100

            return self.current_cover_position == 0
        return None

    @property
    def is_opening(self):
        if self.isGroup:
            return None
        return self.selve_device.state.name == "UP_ON"

    @property
    def is_closing(self):
        if self.isGroup:
            return None
        return self.selve_device.state.name == "DOWN_ON"

    @property
    def device_class(self):
        """Return the class of the device."""
        return SELVE_CLASSTYPES.get(self.selve_device.device_sub_type.value)

    @property
    def extra_state_attributes(self):
        gatewayState = ""

        # try:
        #     self.controller.gatewayState()

        # except Exception as e:
        #     _LOGGER.exception(f"Error when trying to get the gateway state:  {e}")

        # if self.controller.state:
        #     if self.controller.state.name:
        #         gatewayState = self.controller.state.name

        if self.isGroup:
            return {
                "value": None,
                "tiltValue": 0,
                "targetValue": None,
                "communicationType": self.selve_device.communicationType.name
                if self.selve_device.communicationType.name
                else "",
                "gatewayState": gatewayState,
            }

        return {
            "value": self.selve_device.value,
            "tiltValue": self.current_cover_tilt_position,
            "targetValue": self.selve_device.targetValue,
            "communicationType": self.selve_device.communicationType.name
            if self.selve_device.communicationType.name
            else "",
            "gatewayState": gatewayState,
        }

    async def _command(self, description, coro):
        """Run a gateway command and surface failures to the user.

        Without this the library exception surfaces as a bare "unknown error"
        toast, and automations abort on a raw traceback.
        """
        try:
            accepted = await coro
        except Exception as ex:
            raise HomeAssistantError(
                f"{description} failed for {self._name}: {ex}"
            ) from ex
        # None: not sent because a newer command replaced it
        if accepted is False:
            raise HomeAssistantError(
                f"{description} failed for {self._name}: the gateway refused the command or did not answer"
            )

    async def async_open_cover(self, **kwargs):
        """Open the cover."""
        if self.isGroup:
            await self._command("Open", self.selve.moveGroupUp(self.selve_device))
            return
        await self._command("Open", self.selve.moveDeviceUp(self.selve_device))

    async def async_open_cover_tilt(self, **kwargs):
        """Open the cover."""
        await self._command("Open tilt", self.selve.moveDevicePos1(self.selve_device))

    async def async_close_cover(self, **kwargs):
        """Close the cover."""
        if self.isGroup:
            await self._command("Close", self.selve.moveGroupDown(self.selve_device))
            return
        await self._command("Close", self.selve.moveDeviceDown(self.selve_device))

    async def async_close_cover_tilt(self, **kwargs):
        """Close the cover."""
        await self._command("Close tilt", self.selve.moveDevicePos2(self.selve_device))

    async def async_stop_cover(self, **kwargs):
        """Stop the cover."""
        if self.isGroup:
            await self._command("Stop", self.selve.stopGroup(self.selve_device))
            return
        await self._command("Stop", self.selve.stopDevice(self.selve_device))

    async def async_stop_cover_tilt(self, **kwargs):
        """Stop the cover."""
        await self._command("Stop tilt", self.selve.stopDevice(self.selve_device))

    async def async_set_cover_position(self, **kwargs):
        """Move the cover to a specific position."""

        if self.isCommeo:
            _current_cover_position = 100 - kwargs.get(ATTR_POSITION)
            await self._command(
                "Set position",
                self.selve.moveDevicePos(self.selve_device, _current_cover_position),
            )
        else:
            if kwargs.get(ATTR_POSITION) >= 50:
                await self._command("Open", self.selve.moveDeviceUp(self.selve_device))
            else:
                await self._command("Close", self.selve.moveDeviceDown(self.selve_device))
