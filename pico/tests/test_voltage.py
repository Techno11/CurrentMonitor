"""
Tests for lib/Voltage.py: live mains voltage from MQTT with a fallback to AC_VOLTS.
"""

import pytest
import lib.MQTT as mqtt_mod
import lib.Voltage as v_mod
from lib.MQTT import PicoMQTTClient
from lib.Voltage import Voltage, VOLTAGE_TOPIC
from constants.constants import AC_VOLTS


def _setup():
    mqtt = PicoMQTTClient("aabbccddeeff")
    voltage = Voltage(mqtt)
    mqtt.connect()
    return mqtt, voltage


def _send(mqtt, payload):
    mqtt.client.cb(VOLTAGE_TOPIC.encode(), payload)


def _logs(mqtt):
    return [p for t, p in mqtt.client.published if t == mqtt_mod.LOG_STATE_TOPIC]


def test_subscribes_to_voltage_topic():
    mqtt, _ = _setup()
    assert VOLTAGE_TOPIC.encode() in mqtt.client.subscribed


def test_falls_back_until_a_reading_arrives():
    _, voltage = _setup()
    assert voltage.get() == AC_VOLTS
    assert not voltage.is_live()


def test_uses_live_reading():
    mqtt, voltage = _setup()
    _send(mqtt, b"124.0")
    assert voltage.get() == 124.0


@pytest.mark.parametrize("payload", [b"unavailable", b"", b"0", b"240", b"89.9"])
def test_ignores_bad_readings(payload):
    mqtt, voltage = _setup()
    _send(mqtt, b"121")
    _send(mqtt, payload)
    assert voltage.get() == 121.0


def test_stale_reading_falls_back(monkeypatch):
    mqtt, voltage = _setup()
    _send(mqtt, b"124")
    voltage._received -= v_mod.VOLTAGE_STALE_S * 1000 + 1
    assert voltage.get() == AC_VOLTS


def test_logs_only_when_source_changes():
    mqtt, voltage = _setup()
    voltage.poll()
    voltage.poll()
    _send(mqtt, b"124")
    voltage.poll()
    voltage.poll()
    voltage._received -= v_mod.VOLTAGE_STALE_S * 1000 + 1
    voltage.poll()
    assert _logs(mqtt) == [
        "Voltage: no live reading, using %s V" % AC_VOLTS,
        "Voltage: live (124.0 V)",
        "Voltage: no live reading, using %s V" % AC_VOLTS,
    ]


def test_power_scales_with_live_voltage():
    mqtt, voltage = _setup()
    _send(mqtt, b"120")
    mqtt.publish_current(0, 0, 10.0, voltage.get())
    topic, payload = mqtt.client.published[-1]
    assert topic.endswith("_0_0/state")
    assert float(payload) == pytest.approx(mqtt_mod.amps_to_power(10.0, 120.0))
