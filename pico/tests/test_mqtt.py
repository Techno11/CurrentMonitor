"""
Tests for lib/MQTT.py

Bugs covered:
  Bug #7 – `last`, `counter`, `last_message`, `message_interval` are class
            variables.  Two PicoMQTTClient instances would corrupt each other's
            deduplication state.
            After fix: all moved to __init__ as instance variables.

Also tests:
  - Discovery payload format/content
  - publish_current deduplication (only sends when whole-number changes)
  - First reading always published (initial last = -1)
"""

import json
import pytest
import lib.MQTT as mqtt_mod
from lib.MQTT import PicoMQTTClient


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

MAC = "aabbccddeeff"


def _make_client():
    client = PicoMQTTClient(MAC)
    # The underlying MQTTClient is already a stub (injected in conftest).
    # Connect so publish() can be called.
    client.connect()
    return client


def _published_topics(client):
    return [t for t, _ in client.client.published]


def _published_payloads(client):
    return [p for _, p in client.client.published]


# ---------------------------------------------------------------------------
# Instance isolation (class-variable bug)
# ---------------------------------------------------------------------------

def test_two_instances_have_independent_last_state():
    c1 = _make_client()
    c2 = _make_client()

    # Publish from c1 so it records a non-(-1) value for device 0, pin 0
    c1.publish_current(0, 0, 10.0)

    # c2's last[0][0] must still be -1 (fresh instance)
    assert c2.last[0][0] == -1, (
        "c2.last should not be shared with c1; class-variable bug would make them identical"
    )


def test_two_instances_publish_independently():
    c1 = _make_client()
    c2 = _make_client()

    c1.publish_current(0, 0, 10.0)

    # c2 should still publish for the same device/pin since its last is -1
    count_before = len(c2.client.published)
    c2.publish_current(0, 0, 10.0)
    assert len(c2.client.published) > count_before


# ---------------------------------------------------------------------------
# publish_current deduplication
# ---------------------------------------------------------------------------

class TestPublishCurrentDedup:
    def setup_method(self):
        self.client = _make_client()

    def test_first_reading_always_published(self):
        # last starts at -1, so first call must publish regardless of value
        self.client.publish_current(0, 0, 5.0)
        assert len(self.client.client.published) >= 1

    def test_same_whole_number_not_republished(self):
        self.client.publish_current(0, 0, 5.1)
        count = len(self.client.client.published)
        self.client.publish_current(0, 0, 5.9)  # still rounds to 5* (in int())
        # int(5.1 * 123) = int(627.3) = 627; int(5.9 * 123) = int(725.7) = 725
        # Actually these differ, so let's use truly identical whole numbers
        # Recalculate: 5.0 * 123 = 615; 5.004 * 123 = 615.49 → int = 615
        self.client.publish_current(1, 0, 5.0)
        count_after_first = len(self.client.client.published)
        self.client.publish_current(1, 0, 5.004)   # same whole-watt result
        assert len(self.client.client.published) == count_after_first

    def test_changed_whole_number_triggers_publish(self):
        self.client.publish_current(0, 1, 5.0)
        count = len(self.client.client.published)
        # 6.0 A * 123 V = 738 W — different whole number from 5.0 * 123 = 615 W
        self.client.publish_current(0, 1, 6.0)
        assert len(self.client.client.published) > count

    def test_independent_pins_tracked_separately(self):
        self.client.publish_current(0, 0, 5.0)
        count = len(self.client.client.published)
        # Pin 1 has its own last value (should also publish its first reading)
        self.client.publish_current(0, 1, 5.0)
        assert len(self.client.client.published) > count


# ---------------------------------------------------------------------------
# Discovery payload content
# ---------------------------------------------------------------------------

class TestDiscovery:
    def setup_method(self):
        self.client = _make_client()
        self.client.client.published.clear()
        self.client.discover(0)

    def test_discover_publishes_16_current_entities(self):
        assert len(self.client.client.published) == 16

    def test_discovery_is_retained(self):
        # Retained so HA receives it even if it starts after the device
        retained_configs = [t for t in self.client.client.retained if t.endswith("/config")]
        assert len(retained_configs) == 16

    def test_discovery_topics_include_device_and_pin(self):
        topics = _published_topics(self.client)
        # Each current entity topic should mention device 0 and pin 0–15
        current_topics = [t for t in topics if "_logs" not in t]
        assert len(current_topics) == 16
        for i in range(16):
            assert any(f"_0_{i}" in t for t in current_topics), (
                f"No discovery topic found for pin {i}"
            )

    def test_discovery_payload_has_unit_of_measurement(self):
        payloads = _published_payloads(self.client)
        current_payloads = [p for p in payloads if '"W"' in p]
        assert len(current_payloads) == 16

    def test_discovery_payload_has_device_class_power(self):
        payloads = _published_payloads(self.client)
        power_payloads = [p for p in payloads if '"power"' in p]
        assert len(power_payloads) >= 16

    def test_power_entities_keep_long_term_statistics(self):
        configs = [json.loads(p) for t, p in self.client.client.published if t.endswith("/config")]
        assert len(configs) == 16
        assert all(c["state_class"] == "measurement" for c in configs)

    def test_log_entity_has_no_state_class(self):
        # A state_class on a text sensor makes HA log errors and skip it
        self.client.discover_logs()
        log_payload = [p for t, p in self.client.client.published if "_logs/config" in t][0]
        assert "state_class" not in json.loads(log_payload)

    def test_log_entity_published(self):
        self.client.discover_logs()
        topics = _published_topics(self.client)
        assert any("_logs/config" in t for t in topics)

    def test_log_entity_has_no_power_device_class(self):
        # HA rejects text states ("Healthy") on a power sensor
        self.client.discover_logs()
        log_payload = [p for t, p in self.client.client.published if "_logs/config" in t][0]
        assert json.loads(log_payload).get("device_class") is None

    def test_discovery_payload_is_valid_json_with_availability(self):
        payload = json.loads(_published_payloads(self.client)[0])
        assert payload["availability_topic"] == mqtt_mod.AVAILABILITY_TOPIC
        assert payload["device"]["identifiers"] == [mqtt_mod.serial]


# ---------------------------------------------------------------------------
# publish_log
# ---------------------------------------------------------------------------

def test_publish_log_sends_to_log_topic():
    client = _make_client()
    client.client.published.clear()
    client.publish_log("Healthy")
    topics = _published_topics(client)
    assert any("_logs" in t for t in topics)
    payloads = _published_payloads(client)
    assert "Healthy" in payloads


# ---------------------------------------------------------------------------
# Connection lifecycle / resilience
# ---------------------------------------------------------------------------

def test_connect_sets_last_will_subscribes_and_announces_online():
    client = _make_client()
    assert client.client.last_will == (mqtt_mod.AVAILABILITY_TOPIC, "offline", True)
    assert mqtt_mod.HA_STATUS_TOPIC in client.client.subscribed
    assert (mqtt_mod.AVAILABILITY_TOPIC, "online") in client.client.published


def test_loop_after_connect_sends_discovery_for_each_device():
    client = PicoMQTTClient(MAC, devices=[0, 1])
    client.loop()
    configs = [t for t in _published_topics(client) if t.endswith("/config")]
    assert len(configs) == 33   # 2 x 16 + logs


def test_ha_birth_message_triggers_resync_and_cache_reset():
    client = PicoMQTTClient(MAC, devices=[0])
    client.loop()
    client.publish_current(0, 0, 5.0)
    assert client.last[0][0] != -1

    client.client.published.clear()
    client.client.cb(b"homeassistant/status", b"online")
    client.loop()

    assert any(t.endswith("/config") for t in _published_topics(client))
    assert client.last[0][0] == -1   # unchanged values will be re-sent


def test_publish_failure_marks_disconnected_and_raises():
    client = _make_client()
    client.client.fail_publish = True
    with pytest.raises(OSError):
        client.publish("t", "x")
    assert client.connected is False
    # Further publishes fail fast without touching the socket
    with pytest.raises(RuntimeError):
        client.publish("t", "x")


def test_loop_reconnects_after_backoff():
    client = _make_client()
    client.client.fail_publish = True
    with pytest.raises(OSError):
        client.publish("t", "x")
    client.client.fail_publish = False

    # Within backoff: no reconnect attempt
    with pytest.raises(RuntimeError):
        client.loop()
    assert client.connected is False

    # Backoff elapsed
    client._next_attempt = mqtt_mod.ticks_ms()
    client.loop()
    assert client.connected is True


def test_drop_reconnects_immediately():
    client = _make_client()
    client.drop("WiFi reconnected")
    assert client.connected is False
    client.loop()
    assert client.connected is True


def test_unanswered_pings_drop_connection():
    client = _make_client()
    client.loop()   # initial sync
    client.client.ping_outstanding = mqtt_mod.MAX_OUTSTANDING_PINGS
    client._last_ping = mqtt_mod.ticks_ms() - mqtt_mod.PING_INTERVAL_MS - 1
    with pytest.raises(OSError):
        client.loop()
    assert client.connected is False


def test_ping_sent_on_interval():
    client = _make_client()
    client.loop()
    client._last_ping = mqtt_mod.ticks_ms() - mqtt_mod.PING_INTERVAL_MS - 1
    client.loop()
    assert client.client.ping_outstanding == 1


def test_logs_queued_while_disconnected_are_flushed_on_reconnect():
    client = PicoMQTTClient(MAC)
    client.queue_log("Boot (PWRON_RESET)")
    with pytest.raises(RuntimeError):
        client.publish_log("MQTT disconnected")
    client.loop()
    logs = [p for t, p in client.client.published if t == mqtt_mod.LOG_STATE_TOPIC]
    assert logs == ["Boot (PWRON_RESET)", "MQTT disconnected"]


def test_log_truncated_for_home_assistant():
    client = _make_client()
    client.publish_log("x" * 1000)
    assert len(client.client.published[-1][1]) <= 255


# ---------------------------------------------------------------------------
# Power conversion
# ---------------------------------------------------------------------------

def test_power_uses_power_factor(monkeypatch):
    monkeypatch.setattr(mqtt_mod, "APPARENT_POWER", False)
    monkeypatch.setattr(mqtt_mod, "POWER_FACTOR", 0.8)
    assert mqtt_mod.amps_to_power(10.0) == pytest.approx(10.0 * mqtt_mod.AC_VOLTS * 0.8)


def test_apparent_power_ignores_power_factor(monkeypatch):
    monkeypatch.setattr(mqtt_mod, "APPARENT_POWER", True)
    monkeypatch.setattr(mqtt_mod, "POWER_FACTOR", 0.8)
    assert mqtt_mod.amps_to_power(10.0) == pytest.approx(10.0 * mqtt_mod.AC_VOLTS)


def test_published_state_is_power():
    client = _make_client()
    client.publish_current(0, 2, 10.0)
    topic, payload = client.client.published[-1]
    assert topic.endswith("_0_2/state")
    assert float(payload) == pytest.approx(mqtt_mod.amps_to_power(10.0), abs=0.01)
