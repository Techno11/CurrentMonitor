"""
Tests for lib/HealthManager.py

Bugs covered:
  Bug #3 – Raw `ticks_ms() - self.err_start` doesn't handle the 30-bit
            millisecond timer wraparound (~12 days).  After fix: ticks_diff()
            is used so the reset still fires correctly after overflow.
  Also covers the class-variable-vs-instance-variable hygiene fix so two
  HealthManager instances don't share state.
"""

import time
import pytest
import lib.HealthManager as hm_module
from lib.HealthManager import HealthManager

_TICKS_MODULO = 1 << 30


# ---------------------------------------------------------------------------
# Minimal MQTT stub for testing – records publish_log calls
# ---------------------------------------------------------------------------

class _FakeMQTT:
    def __init__(self):
        self.logs = []

    def publish_log(self, msg):
        self.logs.append(msg)

    def publish(self, topic, payload):
        pass


# ---------------------------------------------------------------------------
# Basic state-machine behaviour
# ---------------------------------------------------------------------------

class TestHealthManagerStateMachine:
    def setup_method(self):
        self.mqtt = _FakeMQTT()
        self.hm = HealthManager(self.mqtt)

    def test_starts_unhealthy(self):
        # The manager starts with healthy=False (it must be told it's healthy)
        assert self.hm.healthy is False

    def test_is_healthy_sets_flag(self):
        self.hm.is_healthy()
        assert self.hm.healthy is True

    def test_is_healthy_publishes_log(self):
        self.hm.is_healthy()
        assert "Healthy" in self.mqtt.logs

    def test_is_unhealthy_clears_flag(self):
        self.hm.is_healthy()
        self.hm.is_unhealthy("sensor timeout")
        assert self.hm.healthy is False

    def test_is_unhealthy_publishes_log(self):
        self.hm.is_healthy()
        self.hm.is_unhealthy("sensor timeout")
        assert "sensor timeout" in self.mqtt.logs

    def test_recovery_cycle(self):
        self.hm.is_healthy()
        self.hm.is_unhealthy("boom")
        self.hm.is_healthy()
        assert self.hm.healthy is True

    def test_duplicate_error_not_republished(self):
        self.hm.is_healthy()
        self.hm.is_unhealthy("boom")
        count_after_first = len(self.mqtt.logs)
        self.hm.is_unhealthy("boom")       # same message
        assert len(self.mqtt.logs) == count_after_first   # no new publish

    def test_different_error_does_republish(self):
        self.hm.is_healthy()
        self.hm.is_unhealthy("err1")
        count = len(self.mqtt.logs)
        self.hm.is_unhealthy("err2")       # different message
        assert len(self.mqtt.logs) > count


# ---------------------------------------------------------------------------
# Instance isolation (class-variable bug would cause shared state)
# ---------------------------------------------------------------------------

def test_two_instances_have_independent_state():
    mqtt1 = _FakeMQTT()
    mqtt2 = _FakeMQTT()
    hm1 = HealthManager(mqtt1)
    hm2 = HealthManager(mqtt2)

    hm1.is_healthy()
    # hm2 should still be in its initial unhealthy state
    assert hm1.healthy is True
    assert hm2.healthy is False


# ---------------------------------------------------------------------------
# Bug #3 – ticks_ms overflow: reset must still trigger after wraparound
#
# Setup:
#   err_start = MODULO - 5000   (5 seconds before overflow)
#   mocked ticks_ms returns 6000  (6 seconds after overflow → 11 s elapsed)
#
#   Raw subtraction: 6000 - (MODULO - 5000) = -1073730824  → NOT > 10000
#   ticks_diff:      ticks_diff(6000, MODULO-5000) = 11000  → IS  > 10000
# ---------------------------------------------------------------------------

def test_reset_fires_after_ticks_overflow(monkeypatch):
    mqtt = _FakeMQTT()
    hm = HealthManager(mqtt, reset_after_s=10)

    # Put the manager in a "stuck unhealthy" state with err_start near overflow
    hm.healthy = False
    hm.last_log = "persistent error"
    hm.err_start = _TICKS_MODULO - 5000

    restart_calls = []

    # Mock ticks_ms to return a value just past the overflow point
    monkeypatch.setattr(hm_module, "ticks_ms", lambda: 6000)
    # Mock restart() so the test doesn't actually restart the process
    monkeypatch.setattr(hm_module, "restart", lambda reason: restart_calls.append(reason))

    hm.is_unhealthy("persistent error")

    assert len(restart_calls) == 1, (
        "restart() should fire when 10 seconds have elapsed across a ticks_ms overflow"
    )


def test_reset_does_not_fire_before_threshold(monkeypatch):
    mqtt = _FakeMQTT()
    hm = HealthManager(mqtt, reset_after_s=10)

    hm.healthy = False
    hm.last_log = "error"
    hm.err_start = 0

    restart_calls = []
    monkeypatch.setattr(hm_module, "ticks_ms", lambda: 5000)   # only 5 s
    monkeypatch.setattr(hm_module, "restart", lambda reason: restart_calls.append(reason))

    hm.is_unhealthy("error")
    assert len(restart_calls) == 0


def test_reset_fires_when_never_healthy_since_boot(monkeypatch):
    # Previously err_start was only set on a healthy->unhealthy transition, so a device that
    # never got healthy after boot (WiFi/broker down) would never restart.
    mqtt = _FakeMQTT()
    hm = HealthManager(mqtt, reset_after_s=10)
    restart_calls = []
    monkeypatch.setattr(hm_module, "restart", lambda reason: restart_calls.append(reason))

    monkeypatch.setattr(hm_module, "ticks_ms", lambda: 1000)
    hm.is_unhealthy("no wifi")
    monkeypatch.setattr(hm_module, "ticks_ms", lambda: 12000)
    hm.is_unhealthy("no wifi")

    assert len(restart_calls) == 1


def test_healthy_clears_error_timer(monkeypatch):
    mqtt = _FakeMQTT()
    hm = HealthManager(mqtt, reset_after_s=10)
    restart_calls = []
    monkeypatch.setattr(hm_module, "restart", lambda reason: restart_calls.append(reason))

    monkeypatch.setattr(hm_module, "ticks_ms", lambda: 1000)
    hm.is_unhealthy("blip")
    hm.is_healthy()
    monkeypatch.setattr(hm_module, "ticks_ms", lambda: 12000)
    hm.is_unhealthy("blip")

    assert len(restart_calls) == 0


def test_publish_failure_does_not_raise():
    class _BrokenMQTT:
        def publish_log(self, msg):
            raise OSError("broker down")

    hm = HealthManager(_BrokenMQTT())
    hm.is_healthy()
    hm.is_unhealthy("x")
