"""Test KaraBooth against Home Assistant's MQTT subscriptions and publisher."""

import asyncio
import hmac
import json
from time import time
from uuid import UUID

import pytest
from homeassistant.components import mqtt
from homeassistant.const import STATE_OFF, STATE_ON, STATE_UNAVAILABLE
from homeassistant.core import HomeAssistant
from homeassistant.helpers.dispatcher import async_dispatcher_send
from pytest_homeassistant.common import MockConfigEntry, async_fire_mqtt_message

from custom_components.karabooth.api import KaraBoothActionError
from custom_components.karabooth.const import (
    CONF_CONTROL_KEY,
    CONF_TRANSPORT,
    DOMAIN,
    TRANSPORT_MQTT,
)
from custom_components.karabooth.mqtt_transport import KaraBoothMqttClient

DEVICE = "0df0bafc-92ee-4f54-82ed-cdb628370bbd"
TOPIC = f"karabooth/v1/{DEVICE}/"


@pytest.fixture
async def mqtt_broker(hass: HomeAssistant, mqtt_mock):
    """Unload the real MQTT component to cancel its fixture-side timer."""
    try:
        yield mqtt_mock
    finally:
        # The mocked Paho socket never reports a disconnect.
        client = mqtt_mock.return_value
        client.connected = mqtt_mock.connected = False
        mqtt_entry = hass.config_entries.async_entries(mqtt.DOMAIN)[0]
        await hass.config_entries.async_unload(mqtt_entry.entry_id)
        if timer := client._misc_timer:
            timer.cancel()


def wire_status(
    published_at: float,
    *,
    desktop_online: bool = True,
    control_key_required: bool = False,
    bumper: dict | None = None,
    host_control: bool | None = None,
    entities: list[dict] | None = None,
    legacy_entities: dict[str, str] | None = None,
) -> str:
    """Publish only the explicit bridge projection."""
    return json.dumps(
        {
            "api_version": 1,
            "device_id": DEVICE,
            "kara_booth_version": "0.10.31" if desktop_online else None,
            "host_online": desktop_online,
            "room": {
                "available": True,
                "state": "online",
                "slug": "demo-room",
                "join_url": "https://queue.thepropervolume.com/demo-room",
            }
            if desktop_online
            else None,
            "queue": {"queued": 4, "pending": 2, "truncated": False}
            if desktop_online
            else None,
            "playback": None,
            "screen_configured": True,
            "control_key_required": control_key_required,
            "published_at": published_at,
            **({"bumper": bumper} if bumper is not None else {}),
            **({"host_control": host_control} if host_control is not None else {}),
            **({"entities": entities} if entities is not None else {}),
            **({"legacy_entities": legacy_entities} if legacy_entities is not None else {}),
        }
    )


async def test_available_heartbeat_offline_and_subscription_cleanup(
    hass: HomeAssistant, mqtt_broker
) -> None:
    """Ignore stale retained data and withdraw live state on LWT or broker loss."""
    client = KaraBoothMqttClient(hass, DEVICE)
    updates = []
    await client.async_start()
    client.async_set_listener(updates.append)
    await hass.async_block_till_done()
    try:
        async_fire_mqtt_message(hass, TOPIC + "availability", "online", 1, True)
        async_fire_mqtt_message(
            hass, TOPIC + "status", wire_status(time() - 50), 1, True
        )
        assert not (await client.async_get_status()).host_online
        async_fire_mqtt_message(hass, TOPIC + "status", wire_status(time()), 1)
        fresh = await client.async_pair()
        assert fresh.host_online
        assert fresh.queue.queued == 4
        assert not fresh.screen_configured
        assert await client.async_get_screen() is None
        async_fire_mqtt_message(hass, TOPIC + "availability", "offline", 1)
        assert not updates[-1].host_online
        async_fire_mqtt_message(hass, TOPIC + "availability", "online", 1)
        async_fire_mqtt_message(
            hass, TOPIC + "status", wire_status(time(), desktop_online=False), 1
        )
        assert (await client.async_pair()).host_online is False
        async_fire_mqtt_message(hass, TOPIC + "status", wire_status(time()), 1)
        assert updates[-1].host_online
        async_dispatcher_send(hass, mqtt.MQTT_CONNECTION_STATE, False)
        await hass.async_block_till_done()
        assert not updates[-1].host_online
        async_dispatcher_send(hass, mqtt.MQTT_CONNECTION_STATE, True)
        await hass.async_block_till_done()
        assert not (await client.async_get_status()).host_online
        async_fire_mqtt_message(hass, TOPIC + "status", wire_status(time()), 1)
        async_fire_mqtt_message(hass, TOPIC + "availability", "online", 1)
        assert updates[-1].host_online
    finally:
        client.async_close()
    count = len(updates)
    async_fire_mqtt_message(hass, TOPIC + "availability", "offline", 1)
    assert len(updates) == count


async def test_correlated_nonretained_commands_and_optional_refresh(
    hass: HomeAssistant, mqtt_broker
) -> None:
    """Do not acknowledge retained, uncorrelated or rejected commands."""
    client = KaraBoothMqttClient(hass, DEVICE)
    await client.async_start()
    await hass.async_block_till_done()
    async_fire_mqtt_message(hass, TOPIC + "availability", "online", 1)
    async_fire_mqtt_message(hass, TOPIC + "status", wire_status(time()), 1)
    task = asyncio.create_task(client.async_set_room("start", "demo-room"))
    try:
        await hass.async_block_till_done()
        sent_args = mqtt_broker.async_publish.call_args.args
        assert sent_args[0] == TOPIC + "room/command"
        assert sent_args[2:] == (1, False)
        command = json.loads(sent_args[1])
        request_id = command["request_id"]
        assert UUID(request_id).version == 4
        assert abs(command["sent_at"] - time()) < 2
        assert command["action"] == "start"
        assert command["slug"] == "demo-room"
        assert set(command) == {"request_id", "sent_at", "action", "slug"}
        reply = json.dumps({"request_id": request_id, "accepted": True})
        async_fire_mqtt_message(hass, TOPIC + "room/reply", reply, 1, True)
        async_fire_mqtt_message(
            hass, TOPIC + "room/reply", '{"request_id":"unrelated","accepted":true}', 1
        )
        await hass.async_block_till_done()
        assert not task.done()
        async_fire_mqtt_message(hass, TOPIC + "room/reply", reply, 1)
        await task
        await client.async_request_status()
        assert mqtt_broker.async_publish.call_args.args == (
            TOPIC + "request/status",
            "{}",
            1,
            False,
        )
        async_fire_mqtt_message(hass, TOPIC + "availability", "offline", 1)
        with pytest.raises(KaraBoothActionError):
            await client.async_set_room("stop")
    finally:
        client.async_close()
        if not task.done():
            await asyncio.gather(task, return_exceptions=True)


async def test_native_mqtt_requires_key_and_verifies_signed_replies(
    hass: HomeAssistant, mqtt_broker
) -> None:
    """Native publishers keep status available and verify scoped command receipts."""
    key = "k" * 43
    reader = KaraBoothMqttClient(hass, DEVICE)
    controller = KaraBoothMqttClient(hass, DEVICE, control_key=key)
    await reader.async_start()
    await controller.async_start()
    await hass.async_block_till_done()
    async_fire_mqtt_message(hass, TOPIC + "availability", "online", 1)
    async_fire_mqtt_message(
        hass, TOPIC + "status", wire_status(time(), control_key_required=True), 1
    )

    task = None
    try:
        read_status = await reader.async_get_status()
        assert read_status.host_online and read_status.room and not read_status.room.available
        with pytest.raises(KaraBoothActionError):
            await reader.async_set_room("stop")
        mqtt_broker.async_publish.assert_not_called()

        task = asyncio.create_task(controller.async_set_room("stop"))
        await hass.async_block_till_done()
        topic, body, qos, retain = mqtt_broker.async_publish.call_args.args
        assert (topic, qos, retain) == (TOPIC + "room/command", 1, False)
        command = json.loads(body)
        request_id = command["request_id"]
        sent_at = command["sent_at"]
        assert type(sent_at) is int
        signed_command = f'["{DEVICE}","{request_id}",{sent_at},"stop",null]'
        assert command["signature"] == hmac.digest(
            key.encode(), signed_command.encode(), "sha256"
        ).hex()

        receipt = {"request_id": request_id, "accepted": True}
        async_fire_mqtt_message(hass, TOPIC + "room/reply", json.dumps(receipt), 1)
        receipt["signature"] = "0" * 64
        async_fire_mqtt_message(hass, TOPIC + "room/reply", json.dumps(receipt), 1)
        await hass.async_block_till_done()
        assert not task.done()
        signed_reply = f'["{DEVICE}","{request_id}",null]'
        receipt["signature"] = hmac.digest(key.encode(), signed_reply.encode(), "sha256").hex()
        async_fire_mqtt_message(hass, TOPIC + "room/reply", json.dumps(receipt), 1)
        await task
    finally:
        reader.async_close()
        controller.async_close()
        if task and not task.done():
            await asyncio.gather(task, return_exceptions=True)


async def test_bumper_switch_follows_playback_and_requires_signed_command_receipts(
    hass: HomeAssistant, mqtt_broker, enable_custom_integrations: None
) -> None:
    """Exercise the MQTT switch through Home Assistant's real entity services."""
    key = "k" * 43
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={CONF_TRANSPORT: TRANSPORT_MQTT},
        options={CONF_CONTROL_KEY: key},
        unique_id=DEVICE,
        title="KaraBooth",
    )
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    switch_ids = hass.states.async_entity_ids("switch")
    entity_id = next(item for item in switch_ids if item.endswith("_bumper_music"))
    assert hass.states.get(entity_id).state == STATE_UNAVAILABLE

    def present(state: str, *, allowed: bool = True, can_start: bool = True):
        async_fire_mqtt_message(
            hass,
            TOPIC + "status",
            wire_status(time(), control_key_required=True, bumper={
                "state": state,
                "available": allowed,
                "can_start": can_start,
            }),
            1,
        )

    async_fire_mqtt_message(hass, TOPIC + "availability", "online", 1)
    present("stopped")
    await hass.async_block_till_done()
    assert hass.states.get(entity_id).state == STATE_OFF

    task = None
    try:
        for action, before, after in [
            ("on", STATE_OFF, "playing"),
            ("off", STATE_ON, "stopped"),
        ]:
            mqtt_broker.async_publish.reset_mock()
            task = asyncio.create_task(
                hass.services.async_call(
                    "switch", f"turn_{action}", {"entity_id": entity_id}, blocking=True
                )
            )
            async with asyncio.timeout(2):
                while not mqtt_broker.async_publish.called:
                    if task.done():
                        await task
                    await asyncio.sleep(0)
            topic, body, qos, retain = mqtt_broker.async_publish.call_args.args
            command = json.loads(body)
            request_id = command["request_id"]
            assert (topic, qos, retain) == (TOPIC + "bumper/command", 1, False)
            assert command["action"] == action
            expected = json.dumps(
                [DEVICE, request_id, command["sent_at"], "bumper", action], separators=(",", ":")
            ).encode()
            assert command["signature"] == hmac.digest(key.encode(), expected, "sha256").hex()
            signed_receipt = json.dumps([DEVICE, request_id, "bumper", None], separators=(",", ":")).encode()
            receipt = json.dumps({
                "request_id": request_id,
                "accepted": True,
                "signature": hmac.digest(key.encode(), signed_receipt, "sha256").hex(),
            })
            async_fire_mqtt_message(hass, TOPIC + "bumper/reply", receipt, 1, True)
            async_fire_mqtt_message(hass, TOPIC + "room/reply", receipt, 1)
            await asyncio.sleep(0)
            assert not task.done()
            assert hass.states.get(entity_id).state == before
            async_fire_mqtt_message(hass, TOPIC + "bumper/reply", receipt, 1)
            await task
            assert hass.states.get(entity_id).state == before
            present(after, can_start=after == "stopped")
            await hass.async_block_till_done()
            assert hass.states.get(entity_id).state == action

        present("playing", allowed=False)
        await hass.async_block_till_done()
        assert hass.states.get(entity_id).state == STATE_UNAVAILABLE
    finally:
        if task is not None:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        await hass.config_entries.async_unload(entry.entry_id)


@pytest.mark.parametrize(
    ("descriptor", "value", "invalid"), [
        ({"id": "play_pause", "name": "Play or Pause", "type": "button"}, "press", "on"),
        ({"id": "show_banner", "name": "Show Banner", "type": "switch", "value": False},
         "true", "True"),
        ({"id": "playback_level", "name": "Playback Level", "type": "number",
          "value": 0, "min": -10, "max": 10, "step": 5}, "-5", "-05"),
        ({"id": "appearance", "name": "Appearance", "type": "select",
          "value": "day", "options": ["system", "day", "night"]}, "night", "Night"),
    ],
)
async def test_host_command_requires_current_descriptor_and_signed_host_receipt(
    hass: HomeAssistant, mqtt_broker, descriptor: dict, value: str, invalid: str
) -> None:
    """Send the canonical value and accept only the matching signed host reply."""
    key = "k" * 43
    client = KaraBoothMqttClient(hass, DEVICE, control_key=key)
    await client.async_start()
    await hass.async_block_till_done()
    async_fire_mqtt_message(hass, TOPIC + "availability", "online", 1)
    async_fire_mqtt_message(
        hass,
        TOPIC + "status",
        wire_status(time(), host_control=True, entities=[descriptor]),
        1,
    )
    task = None
    try:
        with pytest.raises(KaraBoothActionError):
            await client.async_set_host(descriptor["id"], invalid)
        with pytest.raises(KaraBoothActionError):
            await client.async_set_host("absent_control", value)
        mqtt_broker.async_publish.assert_not_called()

        task = asyncio.create_task(client.async_set_host(descriptor["id"], value))
        await hass.async_block_till_done()
        topic, body, qos, retain = mqtt_broker.async_publish.call_args.args
        assert (topic, qos, retain) == (TOPIC + "host/command", 1, False)
        command = json.loads(body)
        assert set(command) == {"request_id", "sent_at", "action", "value", "signature"}
        assert (command["action"], command["value"]) == (descriptor["id"], value)
        request_id = command["request_id"]
        sent_at = command["sent_at"]
        assert UUID(request_id).version == 4
        assert type(sent_at) is int
        expected = json.dumps(
            [DEVICE, request_id, sent_at, "host", descriptor["id"], value],
            separators=(",", ":"),
        ).encode("ascii")
        assert command["signature"] == hmac.digest(key.encode(), expected, "sha256").hex()

        def receipt(kind: str, *, accepted: bool = True, error: str | None = None) -> str:
            fields = json.dumps(
                [DEVICE, request_id, kind, error], separators=(",", ":")
            ).encode("ascii")
            payload = {"request_id": request_id, "accepted": accepted}
            if error is not None:
                payload["error"] = error
            payload["signature"] = hmac.digest(key.encode(), fields, "sha256").hex()
            return json.dumps(payload)

        async_fire_mqtt_message(hass, TOPIC + "host/reply", receipt("bumper"), 1)
        async_fire_mqtt_message(hass, TOPIC + "bumper/reply", receipt("host"), 1)
        async_fire_mqtt_message(hass, TOPIC + "host/reply", receipt("host"), 1, True)
        async_fire_mqtt_message(
            hass, TOPIC + "host/reply", receipt("host", error="unavailable"), 1
        )
        await hass.async_block_till_done()
        assert not task.done()
        async_fire_mqtt_message(hass, TOPIC + "host/reply", receipt("host"), 1)
        await task

        async_fire_mqtt_message(
            hass, TOPIC + "status", wire_status(time(), host_control=True, entities=[]), 1
        )
        with pytest.raises(KaraBoothActionError):
            await client.async_set_host(descriptor["id"], value)
        assert mqtt_broker.async_publish.call_count == 1
    finally:
        client.async_close()
        if task is not None:
            await asyncio.gather(task, return_exceptions=True)


async def test_host_permission_absence_and_legacy_bumper_group(
    hass: HomeAssistant, mqtt_broker
) -> None:
    """Withhold host mutations without both permissions and preserve YAML during outages."""
    reader = KaraBoothMqttClient(hass, DEVICE)
    controller = KaraBoothMqttClient(hass, DEVICE, control_key="k" * 43)
    await reader.async_start()
    await controller.async_start()
    await hass.async_block_till_done()
    async_fire_mqtt_message(hass, TOPIC + "availability", "online", 1)
    descriptor = {"id": "play_pause", "name": "Play or Pause", "type": "button"}
    bumper = {"state": "stopped", "available": True, "can_start": True}
    try:
        async_fire_mqtt_message(hass, TOPIC + "status", wire_status(time(), bumper=bumper), 1)
        with pytest.raises(KaraBoothActionError):
            await controller.async_set_host("play_pause", "press")
        assert (await controller.async_get_status()).bumper.available
        async_fire_mqtt_message(
            hass,
            TOPIC + "status",
            wire_status(time(), bumper=bumper, host_control=False, entities=[descriptor]),
            1,
        )
        with pytest.raises(KaraBoothActionError):
            await controller.async_set_host("play_pause", "press")
        legacy = {"start_live_queue": "Open Show Room"}
        async_fire_mqtt_message(
            hass,
            TOPIC + "status",
            wire_status(time(), bumper=bumper, host_control=True, entities=[descriptor],
                        legacy_entities=legacy),
            1,
        )
        assert not (await reader.async_get_status()).host_control
        with pytest.raises(KaraBoothActionError):
            await reader.async_set_host("play_pause", "press")
        status = await controller.async_get_status()
        assert status.host_control
        assert status.room.available
        assert not status.bumper.available
        with pytest.raises(KaraBoothActionError):
            await controller.async_set_bumper("on")
        async_fire_mqtt_message(hass, TOPIC + "availability", "offline", 1)
        offline = await controller.async_get_status()
        assert not offline.host_online
        assert not offline.host_control
        assert not offline.entities
        assert offline.legacy_entities == legacy
        with pytest.raises(KaraBoothActionError):
            await controller.async_set_host("play_pause", "press")
        mqtt_broker.async_publish.assert_not_called()
    finally:
        reader.async_close()
        controller.async_close()
