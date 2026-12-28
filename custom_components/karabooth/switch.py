"""Switch Live Queue admission and Bumper Music playback."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from homeassistant.components.switch import SwitchEntity
from homeassistant.exceptions import HomeAssistantError

from .api import BumperAction, KaraBoothError
from .const import CONF_TRANSPORT, DOMAIN, TRANSPORT_MQTT
from .entity import (
    ACTIVE_ROOM_STATES,
    KaraBoothEntity,
    async_change_room,
    room_available,
)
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
    """Add switches supported by the entry's transport."""
    switches = [KaraBoothLiveQueueSwitch(entry)]
    if entry.data.get(CONF_TRANSPORT) == TRANSPORT_MQTT:
        switches.append(KaraBoothBumperSwitch(entry))
    async_add_entities(switches)
    async_add_host_entities(entry, "switch", async_add_entities)


class KaraBoothLiveQueueSwitch(KaraBoothEntity, SwitchEntity):
    """Represent an active or starting Live Queue room."""

    def __init__(self, entry: KaraBoothConfigEntry) -> None:
        """Set the Live Queue entity identity."""
        super().__init__(entry, "live_queue")

    @property
    def available(self) -> bool:
        """Require a reachable host with Live Queue support."""
        return self.entity_configured and room_available(self.coordinator)

    @property
    def is_on(self) -> bool:
        """Reflect host state after each refresh."""
        room = self.coordinator.data.room
        return room is not None and room.state in ACTIVE_ROOM_STATES

    async def async_turn_on(self, **kwargs: Any) -> None:
        """Start Live Queue with the optional room code."""
        await async_change_room(self._entry, start=True)

    async def async_turn_off(self, **kwargs: Any) -> None:
        """Stop Live Queue."""
        await async_change_room(self._entry, start=False)


class KaraBoothBumperSwitch(KaraBoothEntity, SwitchEntity):
    """Control actual bumper playback in the desktop application."""

    _attr_icon = "mdi:music-note"

    def __init__(self, entry: KaraBoothConfigEntry) -> None:
        """Set the Bumper Music entity identity."""
        super().__init__(entry, "bumper_music")

    @property
    def available(self) -> bool:
        """Require a reachable host and authorized bumper control."""
        data = self.coordinator.data
        return bool(
            super().available and data.host_online and data.bumper and data.bumper.available
        )

    @property
    def is_on(self) -> bool:
        """Reflect confirmed playback."""
        bumper = self.coordinator.data.bumper
        return bumper is not None and bumper.state == "playing"

    async def async_turn_on(self, **kwargs: Any) -> None:
        """Start bumper playback."""
        await self._async_set_bumper("on")

    async def async_turn_off(self, **kwargs: Any) -> None:
        """Stop bumper playback."""
        await self._async_set_bumper("off")

    async def _async_set_bumper(self, action: BumperAction) -> None:
        if not self.available:
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="bumper_control_unavailable"
            )
        try:
            await self.coordinator.client.async_set_bumper(action)
        except KaraBoothError:
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="bumper_action_failed"
            ) from None
        finally:
            await self.coordinator.async_refresh()
