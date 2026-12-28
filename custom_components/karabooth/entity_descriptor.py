"""Validate KaraBooth's additive MQTT entity descriptors."""

import math
import re
from collections import Counter
from collections.abc import Mapping
from dataclasses import dataclass
from types import MappingProxyType
from typing import Literal, cast

type EntityKind = Literal["button", "switch", "number", "select", "sensor"]
type EntityCategory = Literal["config", "diagnostic"]
type EntityValue = str | float | int | bool | None

MAX_HOST_ENTITIES = 256
MAX_SENSOR_STATE = 255
_SAFE_INTEGER = 2**53 - 1
_ENTITY_ID = re.compile(r"[a-z][a-z0-9_]{0,63}")
_INTEGER = re.compile(r"(?:0|-?[1-9][0-9]{0,15})")
_KINDS = ("button", "switch", "number", "select", "sensor")
LEGACY_ENTITY_IDS = frozenset(
    {
        "live_queue",
        "start_live_queue",
        "stop_live_queue",
        "playback",
        "bumper_music",
        "refresh",
        "live_queue_qr",
        "singer_screen",
        "host_online",
        "queue_truncated",
        "application_version",
        "room_state",
        "join_url",
        "queued_requests",
        "pending_requests",
        "playback_state",
        "song_title",
        "artist",
        "singer",
    }
)
_RESERVED_IDS = LEGACY_ENTITY_IDS | {"room_code", "qr_destination"}


@dataclass(frozen=True, slots=True)
class KaraBoothHostEntity:
    """An enabled entity from the host's current configuration."""

    id: str
    name: str
    type: EntityKind
    value: EntityValue = None
    min: int = 0
    max: int = 100
    step: int = 1
    options: tuple[str, ...] = ()
    category: EntityCategory | None = None

    def accepts_command(self, value: str) -> bool:
        """Check the canonical command against this device's advertised choices."""
        if self.type == "button":
            return value == "press"
        if self.type == "switch":
            return value in ("true", "false")
        if self.type == "select":
            return value in self.options
        if self.type != "number" or not _INTEGER.fullmatch(value):
            return False
        number = int(value)
        return self.min <= number <= self.max and (number - self.min) % self.step == 0


def _label(value: object) -> str | None:
    if not isinstance(value, str) or not 1 <= len(value) <= 64:
        return None
    if any(ord(char) < 32 or 127 <= ord(char) < 160 for char in value):
        return None
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        return None
    return value.strip() or None


def _whole_number(value: object) -> int | None:
    if type(value) not in (float, int) or not -_SAFE_INTEGER <= value <= _SAFE_INTEGER:
        return None
    integer = int(value)
    return integer if integer == value else None


def _option(value: object) -> bool:
    return (
        isinstance(value, str)
        and 1 <= len(value) <= 255
        and value.isascii()
        and value.isprintable()
        and value.strip() == value
    )


def _sensor_value(value: object) -> EntityValue:
    if type(value) is int and -_SAFE_INTEGER <= value <= _SAFE_INTEGER:
        return value
    if type(value) is float and math.isfinite(value):
        return value
    if type(value) is bool:
        return value
    if isinstance(value, str) and len(value) <= MAX_SENSOR_STATE:
        try:
            value.encode("utf-8")
        except UnicodeEncodeError:
            return None
        return value
    return None


def _parse_entity(raw: object) -> KaraBoothHostEntity | None:
    if not isinstance(raw, dict):
        return None
    key, kind = raw.get("id"), raw.get("type")
    name = _label(raw.get("name"))
    if (
        not isinstance(key, str)
        or not _ENTITY_ID.fullmatch(key)
        or key in _RESERVED_IDS
        or kind not in _KINDS
        or name is None
    ):
        return None
    category = raw.get("category")
    category = (
        cast("EntityCategory", category)
        if category in ("config", "diagnostic")
        else None
    )
    value = raw.get("value")
    if kind == "number":
        low = _whole_number(raw.get("min", 0))
        high = _whole_number(raw.get("max", 100))
        step = _whole_number(raw.get("step", 1))
        if low is None or high is None or step is None or step <= 0 or low > high:
            return None
        number = _whole_number(value)
        if number is not None and not (
            low <= number <= high and (number - low) % step == 0
        ):
            number = None
        return KaraBoothHostEntity(
            key, name, "number", number, low, high, step, category=category
        )
    if kind == "select":
        options = raw.get("options")
        if (
            not isinstance(options, list)
            or not options
            or not all(map(_option, options))
        ):
            return None
        choices = tuple(dict.fromkeys(options))
        selected = value if isinstance(value, str) and value in choices else None
        return KaraBoothHostEntity(
            key, name, "select", selected, options=choices, category=category
        )
    if kind == "switch":
        value = value if type(value) is bool else None
    elif kind == "sensor":
        value = _sensor_value(value)
    else:
        value = None
    return KaraBoothHostEntity(
        key, name, cast("EntityKind", kind), value, category=category
    )


def parse_host_entities(raw: object) -> tuple[KaraBoothHostEntity, ...]:
    """Project valid descriptors. Conflicting IDs cannot publish controls."""
    if not isinstance(raw, list) or len(raw) > MAX_HOST_ENTITIES:
        return ()
    counts = Counter(
        key
        for item in raw
        if isinstance(item, dict) and isinstance(key := item.get("id"), str)
    )
    return tuple(
        entity
        for item in raw
        if (entity := _parse_entity(item)) is not None and counts[entity.id] == 1
    )


def parse_legacy_entities(raw: object) -> Mapping[str, str]:
    """Keep recognized enabled legacy names in a read-only mapping."""
    if not isinstance(raw, dict):
        return MappingProxyType({})
    return MappingProxyType(
        {
            key: name
            for key, value in raw.items()
            if key in LEGACY_ENTITY_IDS and (name := _label(value)) is not None
        }
    )
