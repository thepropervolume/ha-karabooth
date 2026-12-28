"""Shared state updates for the KaraBooth device."""

import asyncio
import logging
from collections.abc import Awaitable, Callable, Mapping
from typing import TYPE_CHECKING

from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .api import KaraBoothAuthError, KaraBoothError, KaraBoothStatus, KaraBoothTransport
from .const import DOMAIN, NAME, UPDATE_INTERVAL
from .entity_descriptor import KaraBoothHostEntity

if TYPE_CHECKING:
    from . import KaraBoothConfigEntry

_LOGGER = logging.getLogger(__name__)


class KaraBoothCoordinator(DataUpdateCoordinator[KaraBoothStatus]):
    """Share validated transport updates across all entities."""

    config_entry: KaraBoothConfigEntry

    def __init__(
        self,
        hass: HomeAssistant,
        entry: KaraBoothConfigEntry,
        client: KaraBoothTransport,
        request_status: Callable[[], Awaitable[None]] | None = None,
    ) -> None:
        """Create a coordinator bound to this config entry."""
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=NAME,
            update_interval=UPDATE_INTERVAL if request_status is None else None,
            always_update=False,
        )
        self.client = client
        self._request_status = request_status
        self.room_action_lock = asyncio.Lock()
        self._host_descriptor_source: tuple[KaraBoothHostEntity, ...] | None = None
        self._host_entities: dict[str, KaraBoothHostEntity] = {}

    @property
    def host_entities(self) -> Mapping[str, KaraBoothHostEntity]:
        """Index the current descriptors once per push snapshot."""
        descriptors = self.data.entities
        if descriptors is not self._host_descriptor_source:
            self._host_descriptor_source = descriptors
            self._host_entities = {entity.id: entity for entity in descriptors or ()}
        return self._host_entities

    async def _async_update_data(self) -> KaraBoothStatus:
        try:
            if self._request_status is not None:
                await self._request_status()
            status = await self.client.async_get_status()
        except KaraBoothAuthError:
            raise ConfigEntryAuthFailed(
                translation_domain=DOMAIN, translation_key="invalid_token"
            ) from None
        except KaraBoothError:
            raise UpdateFailed(
                translation_domain=DOMAIN, translation_key="update_failed"
            ) from None
        if status.device_id != self.config_entry.unique_id:
            raise UpdateFailed(
                translation_domain=DOMAIN, translation_key="bridge_identity_changed"
            )
        return status
