"""Key presses of the transmitters stored in the gateway."""
from selve import Selve, SenderEventResponse, senderEvents

from homeassistant.components.event import EventEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import DOMAIN, add_loaded_entities, entry_name, via_gateway

# Not operated by the user: NAME (renamed by a MultiSend), KEYRELEASE (only
# while teaching) and DELETE (link to the gateway removed).
_NO_KEY = {senderEvents.UNKNOWN, senderEvents.NAME, senderEvents.KEYRELEASE, senderEvents.DELETE}


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
):
    selve: Selve = hass.data[DOMAIN][config_entry.entry_id].controller

    async_add_entities(
        [SelveSenderEvent(sender, selve) for sender in selve.devices["sender"].values()]
    )

    add_loaded_entities(
        hass, config_entry, async_add_entities,
        lambda device: [SelveSenderEvent(device, selve)] if device.device_type.value == "sender" else [],
    )


class SelveSenderEvent(EventEntity):
    """The last key pressed on a transmitter."""

    _attr_has_entity_name = True
    _attr_name = None
    _attr_should_poll = False
    _attr_icon = "mdi:remote"
    _attr_translation_key = "sender"
    _attr_event_types = [event.name.lower() for event in senderEvents if event not in _NO_KEY]

    def __init__(self, sender, selve: Selve) -> None:
        self.selve = selve
        self._id = sender.id
        self._attr_unique_id = f"sender{sender.id}"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, self._attr_unique_id)},
            name=entry_name(sender),
            manufacturer="Selve",
            model=sender.communicationType.name,
            **via_gateway(selve),
        )

    async def async_added_to_hass(self) -> None:
        """Subscribe to key presses and to changes of the availability."""
        self.selve.register_event_callback(self._on_event)
        self.selve.register_callback(self._on_update)

    async def async_will_remove_from_hass(self) -> None:
        self.selve.remove_event_callback(self._on_event)
        self.selve.remove_callback(self._on_update)

    @callback
    def _on_event(self, response) -> None:
        if (
            isinstance(response, SenderEventResponse)
            and response.id == self._id
            and response.event not in _NO_KEY
        ):
            self._trigger_event(response.event.name.lower())
            self.async_write_ha_state()

    @callback
    def _on_update(self, device=None) -> None:
        """No device: the connection changed or an entry was deleted."""
        if device is None or (
            device.id == self._id and device.device_type.value == "sender"
        ):
            self.async_write_ha_state()

    @property
    def available(self) -> bool:
        """Bind availability to the gateway connection and the gateway's entry."""
        return self._id in self.selve.devices["sender"] and bool(self.selve.connected)
