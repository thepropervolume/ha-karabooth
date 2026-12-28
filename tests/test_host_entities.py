"""Exercise advertised Home Assistant host entities with synthetic snapshots."""

from dataclasses import replace
from unittest.mock import AsyncMock, call, patch

import pytest
from homeassistant.const import STATE_UNAVAILABLE
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import device_registry, entity_registry
from pytest_homeassistant.common import MockConfigEntry

from custom_components.karabooth.api import parse_status
from custom_components.karabooth.const import (
    CONF_CONTROL_KEY,
    CONF_TRANSPORT,
    DOMAIN,
    TRANSPORT_MQTT,
)
from custom_components.karabooth.mqtt_transport import KaraBoothMqttClient

_DEVICE_ID = "9d7dd87a-b925-4347-911d-6806108f6f37"
_STATUS = {
    "api_version": 1,
    "device_id": _DEVICE_ID,
    "kara_booth_version": "1.2.0",
    "host_online": True,
    "room": None,
    "queue": None,
    "playback": None,
    "screen_configured": False,
}
_ENTITIES = [
    {"id": "playback_play", "name": "Resume performance", "type": "button"},
    {
        "id": "auto_advance",
        "name": "Start next performance",
        "type": "switch",
        "value": False,
    },
    {
        "id": "master_volume",
        "name": "Show volume",
        "type": "number",
        "min": 0,
        "max": 100,
        "step": 5,
        "value": 60,
    },
    {
        "id": "show_layout",
        "name": "Host layout",
        "type": "select",
        "options": ["standard", "library"],
        "value": "standard",
        "category": "config",
    },
    {
        "id": "device_name",
        "name": "Host label",
        "type": "sensor",
        "value": "KaraBooth Demo",
        "category": "diagnostic",
    },
]


def test_capability_parsing_keeps_legacy_absence_and_validates_commands():
    legacy = parse_status(_STATUS)
    assert legacy.entities is None
    assert legacy.legacy_entities is None
    assert legacy.host_control is False
    status = parse_status(
        {
            **_STATUS,
            "host_control": True,
            "legacy_entities": {"live_queue": "Requests", "room_code": "Invalid"},
            "entities": [
                *_ENTITIES,
                {"id": "live_queue", "name": "Duplicate native", "type": "switch"},
                {"id": "duplicate", "name": "First", "type": "button"},
                {"id": "duplicate", "name": "Second", "type": "sensor"},
                {
                    "id": "bad-select",
                    "name": "Bad",
                    "type": "select",
                    "options": ["usable"],
                },
                {"id": "bad_step", "name": "Bad", "type": "number", "step": 0.5},
                {
                    "id": "bad_option",
                    "name": "Bad",
                    "type": "select",
                    "options": ["line\nbreak"],
                },
            ],
        }
    )
    assert status.legacy_entities == {"live_queue": "Requests"}
    assert status.host_control
    assert status.entities is not None
    assert [entity.id for entity in status.entities] == [
        entity["id"] for entity in _ENTITIES
    ]
    button, switch, number, select, sensor = status.entities
    assert button.accepts_command("press") and not button.accepts_command("true")
    assert switch.accepts_command("false") and not switch.accepts_command("0")
    assert number.accepts_command("55")
    assert all(
        not number.accepts_command(value)
        for value in ("055", "+55", "55.0", "51", "105")
    )
    assert select.accepts_command("library") and not select.accepts_command("unlisted")
    assert not sensor.accepts_command("press")
    assert parse_status({**_STATUS, "entities": [{}] * 257}).entities == ()
    assert parse_status({**_STATUS, "legacy_entities": {}}).legacy_entities == {}
    assert (
        parse_status(
            {**_STATUS, "entities": [], "host_control": True}, allow_host_entities=False
        )
        == legacy
    )


@pytest.fixture
async def mqtt_device(hass):
    """Set up the real HA platforms with a disposable MQTT transport fixture."""
    status = parse_status(
        {**_STATUS, "entities": [], "legacy_entities": {}, "host_control": True}
    )
    client = AsyncMock(spec=KaraBoothMqttClient)
    client.async_get_status.return_value = status
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={CONF_TRANSPORT: TRANSPORT_MQTT},
        options={CONF_CONTROL_KEY: "a" * 43},
        title="KaraBooth QA",
        unique_id=_DEVICE_ID,
    )
    entry.add_to_hass(hass)
    with patch(
        "custom_components.karabooth.mqtt_transport.KaraBoothMqttClient",
        return_value=client,
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        yield entry, client, status
        assert await hass.config_entries.async_unload(entry.entry_id)


async def _update(hass, entry, client, status):
    client.async_get_status.return_value = status
    entry.runtime_data.async_set_updated_data(status)
    await hass.async_block_till_done()


async def test_dynamic_entities_share_device_and_send_canonical_actions(
    hass, mqtt_device
):
    entry, client, status = mqtt_device
    registry = entity_registry.async_get(hass)
    assert (
        registry.async_get_entity_id("number", DOMAIN, f"{_DEVICE_ID}_master_volume")
        is None
    )
    proposed = parse_status(
        {**_STATUS, "entities": _ENTITIES, "legacy_entities": {}, "host_control": True}
    )
    await _update(hass, entry, client, proposed)

    device = device_registry.async_get(hass).async_get_device_by_identifier(
        (DOMAIN, _DEVICE_ID), entry.entry_id
    )
    assert device is not None
    ids = {}
    for descriptor in _ENTITIES:
        entity_id = registry.async_get_entity_id(
            descriptor["type"], DOMAIN, f"{_DEVICE_ID}_{descriptor['id']}"
        )
        assert entity_id and registry.async_get(entity_id).device_id == device.id
        ids[descriptor["type"]] = entity_id
    assert hass.states.get(ids["sensor"]).state == "KaraBooth Demo"
    assert hass.states.get(ids["number"]).attributes["step"] == 5
    assert hass.states.get(ids["select"]).attributes["options"] == [
        "standard",
        "library",
    ]

    for kind, service, params in (
        ("button", "press", {}),
        ("switch", "turn_on", {}),
        ("number", "set_value", {"value": 55}),
        ("select", "select_option", {"option": "library"}),
    ):
        await hass.services.async_call(
            kind, service, {"entity_id": ids[kind], **params}, blocking=True
        )
    assert client.async_set_host.await_args_list == [
        call("playback_play", "press"),
        call("auto_advance", "true"),
        call("master_volume", "55"),
        call("show_layout", "library"),
    ]

    with pytest.raises(HomeAssistantError):
        await hass.services.async_call(
            "number",
            "set_value",
            {"entity_id": ids["number"], "value": 51},
            blocking=True,
        )

    await _update(hass, entry, client, replace(proposed, host_control=False))
    assert hass.states.get(ids["sensor"]).state == "KaraBooth Demo"
    assert hass.states.get(ids["switch"]).state == STATE_UNAVAILABLE
    await hass.services.async_call(
        "switch", "turn_on", {"entity_id": ids["switch"]}, blocking=True
    )
    assert client.async_set_host.await_count == 4

    await _update(hass, entry, client, status)
    assert hass.states.get(ids["sensor"]).state == STATE_UNAVAILABLE
    assert registry.async_get(ids["number"]).unique_id == f"{_DEVICE_ID}_master_volume"
    renamed = [
        dict(item, name="Renamed show volume")
        if item["id"] == "master_volume"
        else item
        for item in _ENTITIES
    ]
    await _update(
        hass,
        entry,
        client,
        parse_status(
            {
                **_STATUS,
                "entities": renamed,
                "legacy_entities": {},
                "host_control": True,
            }
        ),
    )
    assert registry.async_get(ids["number"]).original_name.endswith(
        "Renamed show volume"
    )
    assert hass.states.get(ids["number"]).state == "60"
    await _update(hass, entry, client, replace(status, host_online=False))
    assert all(
        hass.states.get(entity_id).state == STATE_UNAVAILABLE
        for entity_id in ids.values()
    )
