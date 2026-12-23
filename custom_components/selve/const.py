"""Constants for the selvetest integration."""

from homeassistant.core import callback
from homeassistant.helpers import entity_platform
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.dispatcher import async_dispatcher_connect

DOMAIN = "selve"

_FALLBACK_NAMES = {"device": "Cover", "iveo": "Iveo", "group": "Group", "sender": "Sender"}


def entry_name(device) -> str:
    """Name from the gateway, or e.g. "Sender 3" for an unnamed entry."""
    return device.name or f"{_FALLBACK_NAMES[device.device_type.value]} {device.id}"


def signal_loaded(config_entry) -> str:
    """Dispatcher signal with an entry that was created or rewritten by a service."""
    return f"{DOMAIN}_loaded_{config_entry.entry_id}"


def add_loaded_entities(hass, config_entry, async_add_entities, create) -> None:
    """Add the entities of entries that are created while HA is running.

    ``create`` returns the entities for one gateway entry.
    """
    platform = entity_platform.async_get_current_platform()

    @callback
    def _loaded(device) -> None:
        present = {entity.unique_id: entity for entity in platform.entities.values()}
        new = []
        for entity in create(device):
            if entity.unique_id not in present:
                new.append(entity)
            elif hasattr(entity, "_name"):
                # rewritten, or the id is used again: the name may be a new one
                present[entity.unique_id]._name = entity._name
        async_add_entities(new)

    config_entry.async_on_unload(
        async_dispatcher_connect(hass, signal_loaded(config_entry), _loaded)
    )


def via_gateway(selve) -> dict:
    """DeviceInfo fields linking a device to the gateway device.

    HA 2026.8 deprecated ``via_device`` (identifier tuple) in favour of
    ``via_device_id`` (registry id); ``via_device`` stops working in 2027.8.
    Older HA versions don't know ``via_device_id`` yet.
    """
    gateway = getattr(selve, "via_device", None)
    if "via_device_id" in DeviceInfo.__annotations__ and gateway is not None:
        return {"via_device_id": gateway.id}
    return {"via_device": (DOMAIN, selve.gateway_id)}

SELVE_TYPES = {
    0: None,
    1: "cover",
    2: "cover",
    3: "cover",
    4: "switch",
    5: "light",
    6: "switch",
    7: "switch",
    8: "climate",
    9: "climate",
    10: "switch",
    11: "switch",
}