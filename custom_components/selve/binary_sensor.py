from .const import DOMAIN, via_gateway
import logging
import asyncio
from selve import Selve, PortError
from selve.util.protocol import DayMode

from homeassistant.const import CONF_PORT
from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
    BinarySensorEntityDescription,
)
from homeassistant.exceptions import PlatformNotReady
from homeassistant.core import HomeAssistant
from homeassistant.core import callback
from homeassistant.config_entries import ConfigEntry
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.entity import DeviceInfo
from homeassistant.helpers import device_registry
from .const import DOMAIN

DEPENDENCIES = ["selve"]

_LOGGER = logging.getLogger(__name__)


BINARY_SENSORS_TYPES: tuple[BinarySensorEntityDescription, ...] = (
    BinarySensorEntityDescription(
        key="unreachable",
        name="Unreachable",
        # not CONNECTIVITY: there "on" would mean connected
        device_class=BinarySensorDeviceClass.PROBLEM,
    ),
    BinarySensorEntityDescription(
        key="overload",
        name="Shutter overloaded",
        device_class=BinarySensorDeviceClass.PROBLEM,
    ),
    BinarySensorEntityDescription(
        key="alarm",
        name="Alarm",
        device_class=BinarySensorDeviceClass.TAMPER,
    ),
    BinarySensorEntityDescription(
        key="lostSensor",
        name="Sensor lost",
    ),
    BinarySensorEntityDescription(key="automaticMode", name="Automatic Mode"),
    BinarySensorEntityDescription(key="gatewayNotLearned", name="Gateway not learned"),
    BinarySensorEntityDescription(key="windAlarm", name="Wind Alarm"),
    BinarySensorEntityDescription(key="rainAlarm", name="Rain Alarm"),
    BinarySensorEntityDescription(key="freezingAlarm", name="Freezing Alarm"),
    BinarySensorEntityDescription(key="dayMode", name="Day Mode"),
)


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
    discovery_info=None,
):
    selve: Selve = hass.data[DOMAIN][config_entry.data[CONF_PORT]].controller
    # try:
    #     selve.pingGateway() #gateway should already be discovered by cover platform, just ping to make sure
    # except PortError as ex:
    #     _LOGGER.exception("Error when trying to connect to the selve gateway")
    #     raise PlatformNotReady(f"Connection error while connecting to gateway: {ex}") from ex

    devicelist = []
    # Sensors can only be available for commeo devices, due to lack of return channel on iveo
    for id in selve.devices["device"]:
        for description in BINARY_SENSORS_TYPES:
            try:
                devicelist.append(
                    SelveSensor(selve.devices["device"][id], selve, description)
                )
            except Exception as e:
                pass
    async_add_entities(devicelist, True)


class SelveSensor(BinarySensorEntity):
    def __init__(
        self, device, selve, description: BinarySensorEntityDescription
    ) -> None:
        self.selve_device = device
        self._name = f"{str(self.selve_device.name)}  {description.name}"
        self.selve = selve
        self.description = description

    async def async_added_to_hass(self) -> None:
        """Run when this Entity has been added to HA."""
        self.selve.register_callback(self._on_device_update)

    async def async_will_remove_from_hass(self) -> None:
        """Entity being removed from hass."""
        self.selve.remove_callback(self._on_device_update)

    @property
    def available(self) -> bool:
        """Bind availability to the gateway connection."""
        connected = getattr(self.selve, "connected", None)
        if connected is None:
            return True
        return bool(connected)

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
            # discovery may replace the stored object - follow it
            self.selve_device = device
        self.async_write_ha_state()

    @property
    def device_info(self) -> DeviceInfo:
        """Return the device info."""
        return DeviceInfo(
            identifiers={
                # Serial numbers are unique identifiers within a specific domain
                (
                    DOMAIN,
                    str(self.selve_device.device_type.value)
                    + str(self.selve_device.id),
                )
            },
            name=str(self.selve_device.name),
            manufacturer="Selve",
            model=self.selve_device.communicationType.name,
            sw_version="1",
            **via_gateway(self.selve),
        )

    @property
    def should_poll(self) -> bool:
        """Data update is triggered from Selve."""
        return False

    @property
    def unique_id(self):
        """Return the unique id base on the id returned by gateway."""
        return (
            str(self.selve_device.device_type.value)
            + str(self.selve_device.id)
            + self.description.key
        )

    @property
    def name(self):
        """Return the name of the device."""
        return self._name

    @property
    def isCommeo(self):
        return self.selve_device.communicationType.name == "COMMEO"

    @property
    def isIveo(self):
        return self.selve_device.communicationType.name == "IVEO"

    @property
    def is_on(self) -> bool | None:
        """Return the state of the sensor.

        Overriding ``state`` instead leaked raw values ("True", "DayMode.DAY")
        into HA, so nothing waiting for "on"/"off" ever triggered.
        """
        value = getattr(self.selve_device, self.description.key, None)
        if value is None or value is DayMode.UNKOWN:
            return None
        if isinstance(value, DayMode):
            return value is DayMode.DAY
        return bool(value)

    @property
    def device_class(self):
        return self.description.device_class if self.description.device_class else None

    @property
    def extra_state_attributes(self):
        """Return the state attributes of the device."""
        attributes = {"selve_device_id": self.selve_device.id}
        value = getattr(self.selve_device, self.description.key, None)
        if isinstance(value, DayMode):
            # on/off can't express dawn and dusk
            attributes["day_mode"] = value.name
        return attributes
