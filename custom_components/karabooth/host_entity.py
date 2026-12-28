"""Home Assistant entities advertised by a KaraBooth MQTT host."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from homeassistant.components.button import ButtonEntity
from homeassistant.components.number import NumberEntity
from homeassistant.components.select import SelectEntity
from homeassistant.components.sensor import SensorEntity
from homeassistant.components.switch import SwitchEntity
from homeassistant.const import EntityCategory
from homeassistant.core import callback
from homeassistant.exceptions import HomeAssistantError

from .api import KaraBoothError, valid_control_key
from .const import CONF_CONTROL_KEY, CONF_TRANSPORT, DOMAIN, TRANSPORT_MQTT
from .entity import KaraBoothEntity
from .entity_descriptor import EntityKind, KaraBoothHostEntity

if TYPE_CHECKING:
    from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

    from . import KaraBoothConfigEntry


class KaraBoothPublishedEntity(KaraBoothEntity):
    """Track a stable host entity even when the host withdraws it."""

    def __init__(
        self, entry: KaraBoothConfigEntry, descriptor: KaraBoothHostEntity
    ) -> None:
        super().__init__(entry, descriptor.id)
        self._attr_translation_key = None
        self._descriptor = descriptor
        if descriptor.category is not None:
            self._attr_entity_category = EntityCategory(descriptor.category)

    @property
    def _current_descriptor(self) -> KaraBoothHostEntity | None:
        descriptor = self.coordinator.host_entities.get(self._descriptor.id)
        return (
            descriptor
            if descriptor is not None and descriptor.type == self._descriptor.type
            else None
        )

    @property
    def name(self) -> str:
        """Apply YAML labels without changing the registry identity."""
        return self._descriptor.name

    @property
    def available(self) -> bool:
        """Only expose commands when host and local control are both enabled."""
        data = self.coordinator.data
        return (
            super().available
            and data.host_online
            and self._current_descriptor is not None
            and (
                self._descriptor.type == "sensor"
                or (
                    data.host_control
                    and valid_control_key(self._entry.options.get(CONF_CONTROL_KEY))
                )
            )
        )

    @callback
    def _handle_coordinator_update(self) -> None:
        if (descriptor := self._current_descriptor) is not None:
            self._descriptor = descriptor
        super()._handle_coordinator_update()

    async def _async_command(self, value: str) -> None:
        descriptor = self._current_descriptor
        if not self.available or descriptor is None:
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="host_control_unavailable"
            )
        if not descriptor.accepts_command(value):
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="host_control_value_invalid"
            )
        try:
            await self.coordinator.client.async_set_host(descriptor.id, value)
        except KaraBoothError:
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="host_action_failed"
            ) from None
        finally:
            await self.coordinator.async_refresh()


class KaraBoothHostButton(KaraBoothPublishedEntity, ButtonEntity):
    """An explicit host action."""

    async def async_press(self) -> None:
        await self._async_command("press")


class KaraBoothHostSwitch(KaraBoothPublishedEntity, SwitchEntity):
    """An on/off host setting."""

    @property
    def is_on(self) -> bool | None:
        value = self._descriptor.value
        return value if type(value) is bool else None

    async def async_turn_on(self, **kwargs: Any) -> None:
        await self._async_command("true")

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self._async_command("false")


class KaraBoothHostNumber(KaraBoothPublishedEntity, NumberEntity):
    """An integer control using the host's bounds and step."""

    @property
    def native_value(self) -> int | None:
        value = self._descriptor.value
        return value if type(value) is int else None

    @property
    def native_min_value(self) -> int:
        return self._descriptor.min

    @property
    def native_max_value(self) -> int:
        return self._descriptor.max

    @property
    def native_step(self) -> int:
        return self._descriptor.step

    async def async_set_native_value(self, value: float) -> None:
        if type(value) not in (int, float) or value % 1 != 0:
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="host_control_value_invalid"
            )
        await self._async_command(str(int(value)))


class KaraBoothHostSelect(KaraBoothPublishedEntity, SelectEntity):
    """A control with explicit options provided by the host."""

    @property
    def options(self) -> list[str]:
        return list(self._descriptor.options)

    @property
    def current_option(self) -> str | None:
        value = self._descriptor.value
        return value if isinstance(value, str) else None

    async def async_select_option(self, option: str) -> None:
        await self._async_command(option)


class KaraBoothHostSensor(KaraBoothPublishedEntity, SensorEntity):
    """A read-only value usable without a control key."""

    @property
    def native_value(self) -> float | int | str | bool | None:
        return self._descriptor.value


_ENTITY_FACTORIES: dict[EntityKind, type[KaraBoothPublishedEntity]] = {
    "button": KaraBoothHostButton,
    "switch": KaraBoothHostSwitch,
    "number": KaraBoothHostNumber,
    "select": KaraBoothHostSelect,
    "sensor": KaraBoothHostSensor,
}


@callback
def async_add_host_entities(
    entry: KaraBoothConfigEntry,
    kind: EntityKind,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add newly enabled host entities as MQTT snapshots arrive."""
    if entry.data.get(CONF_TRANSPORT) != TRANSPORT_MQTT:
        return

    coordinator = entry.runtime_data
    factory = _ENTITY_FACTORIES[kind]
    added: set[str] = set()

    @callback
    def update() -> None:
        pending = [
            descriptor
            for descriptor in coordinator.host_entities.values()
            if descriptor.type == kind and descriptor.id not in added
        ]
        if pending:
            added.update(descriptor.id for descriptor in pending)
            async_add_entities(factory(entry, descriptor) for descriptor in pending)

    entry.async_on_unload(coordinator.async_add_listener(update))
    update()
