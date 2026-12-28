"""Selection controls for the paired KaraBooth host."""

from typing import TYPE_CHECKING

from .host_entity import async_add_host_entities

if TYPE_CHECKING:
    from homeassistant.core import HomeAssistant
    from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

    from . import KaraBoothConfigEntry


async def async_setup_entry(
    hass: HomeAssistant,
    entry: KaraBoothConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Expose enabled selection controls."""
    async_add_host_entities(entry, "select", async_add_entities)
