"""
Pytest conftest: inject MicroPython stubs before any project code is imported.

All project source files live under the `pico/` root. We add that root to
sys.path so that `from lib.Foo import Foo` and `from constants.bar import x`
resolve correctly in standard Python.
"""

import sys
import os
import time
import types
import binascii

# ---------------------------------------------------------------------------
# sys.path: add pico/ project root
# ---------------------------------------------------------------------------
PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

# ---------------------------------------------------------------------------
# Patch stdlib `time` with MicroPython extras
# ticks_ms() returns a 30-bit millisecond counter (wraps at 2^30 ≈ 12 days)
# ticks_diff(newer, older) handles wraparound correctly
# ---------------------------------------------------------------------------
_TICKS_MODULO = 1 << 30


def _ticks_ms():
    return int(time.monotonic() * 1000) & (_TICKS_MODULO - 1)


def _ticks_diff(newer, older):
    diff = (newer - older) % _TICKS_MODULO
    if diff >= _TICKS_MODULO >> 1:
        diff -= _TICKS_MODULO
    return diff


def _ticks_add(ticks, delta):
    return (ticks + delta) & (_TICKS_MODULO - 1)


time.ticks_ms = _ticks_ms
time.ticks_diff = _ticks_diff
time.ticks_add = _ticks_add
time.sleep_ms = lambda ms: time.sleep(ms / 1000.0)
time.sleep_us = lambda us: time.sleep(us / 1_000_000.0)

# ---------------------------------------------------------------------------
# Mock: machine
# ---------------------------------------------------------------------------
machine_mod = types.ModuleType("machine")


class _Pin:
    OUT = 1
    IN = 0
    PULL_UP = 1

    def __init__(self, pin, mode=None, pull=None):
        self._pin = pin
        self._value = 0

    def value(self, v=None):
        if v is None:
            return self._value
        self._value = int(v)

    def toggle(self):
        self._value ^= 1


class _WDT:
    def __init__(self, **kwargs):
        pass

    def feed(self):
        pass


class _I2C:
    def __init__(self, id=0, **kwargs):
        pass

    def writeto_mem(self, addr, reg, data):
        pass

    def readfrom_mem_into(self, addr, reg, buf):
        # Fill with zeros so callers don't see uninitialized memory
        for i in range(len(buf)):
            buf[i] = 0


class _Timer:
    ONE_SHOT = 0
    PERIODIC = 1

    def __init__(self, id=-1, mode=1, period=-1, callback=None):
        self.mode = mode
        self.period = period
        self.callback = callback
        self.active = True

    def deinit(self):
        self.active = False


machine_mod.Pin = _Pin
machine_mod.Timer = _Timer
machine_mod.WDT = _WDT
machine_mod.I2C = _I2C
machine_mod.unique_id = lambda: b"\x00\x11\x22\x33\x44\x55\x66\x77"
machine_mod.reset = lambda: None
machine_mod.PWRON_RESET = 1
machine_mod.WDT_RESET = 3
machine_mod.reset_cause = lambda: 1
sys.modules["machine"] = machine_mod

# ---------------------------------------------------------------------------
# Mock: network
# ---------------------------------------------------------------------------
network_mod = types.ModuleType("network")
network_mod.STA_IF = 0
network_mod.AP_IF = 1


class _WLAN:
    def __init__(self, interface):
        self._connected = False
        self._status = 0

    def active(self, val=None):
        pass

    def connect(self, ssid, password):
        self._connected = True
        self._status = 3

    def disconnect(self):
        self._connected = False
        self._status = 0

    def isconnected(self):
        return self._connected

    def status(self):
        return self._status

    def ifconfig(self, config=None):
        if config is None:
            return ("192.168.1.100", "255.255.255.0", "192.168.1.1", "8.8.8.8")

    def config(self, key=None, **kwargs):
        if key == "mac":
            return b"\xAA\xBB\xCC\xDD\xEE\xFF"


network_mod.WLAN = _WLAN
sys.modules["network"] = network_mod

# ---------------------------------------------------------------------------
# Mock: utime  (MicroPython's time module alias used by ADS1115.py)
# ---------------------------------------------------------------------------
import time as _stdlib_time
utime_mod = types.ModuleType("utime")
utime_mod.sleep_ms = lambda ms: _stdlib_time.sleep(ms / 1000.0)
utime_mod.sleep_us = lambda us: _stdlib_time.sleep(us / 1_000_000.0)
utime_mod.ticks_ms = time.ticks_ms
utime_mod.ticks_diff = time.ticks_diff
utime_mod.time = _stdlib_time.time
sys.modules["utime"] = utime_mod

# ---------------------------------------------------------------------------
# Mock: ubinascii  (delegate to stdlib binascii)
# ---------------------------------------------------------------------------
ubinascii_mod = types.ModuleType("ubinascii")
ubinascii_mod.hexlify = binascii.hexlify
ubinascii_mod.unhexlify = binascii.unhexlify
sys.modules["ubinascii"] = ubinascii_mod

# ---------------------------------------------------------------------------
# Mock: constants.secrets
# ---------------------------------------------------------------------------
secrets_mod = types.ModuleType("constants.secrets")
secrets_mod.SSID = "TestSSID"
secrets_mod.PASSWORD = "TestPassword"
secrets_mod.STATIC = None
secrets_mod.MQTT = {
    "client_id": "test_client",
    "server_ip": "192.168.1.1",
    "username": "test",
    "password": "test",
    "topic": "test_topic",
}
sys.modules["constants.secrets"] = secrets_mod

# ---------------------------------------------------------------------------
# Mock: lib.external.umqttsimple
# A minimal in-memory MQTT client so MQTT.py can be imported and tested.
# ---------------------------------------------------------------------------
umqtt_mod = types.ModuleType("lib.external.umqttsimple")


class _MockMQTTClient:
    def __init__(self, client_id, server, **kwargs):
        self.published = []
        self.retained = []
        self.subscribed = []
        self.connected = False
        self.ping_outstanding = 0
        self.cb = None
        self.fail_publish = False

    def connect(self, clean_session=False, timeout=None):
        self.connected = True

    def close(self):
        self.connected = False

    def disconnect(self):
        self.connected = False

    def publish(self, topic, msg, retain=False):
        if self.fail_publish:
            raise OSError(104)
        self.published.append((topic, msg))
        if retain:
            self.retained.append(topic)

    def subscribe(self, topic, qos=0):
        self.subscribed.append(topic)

    def set_callback(self, cb):
        self.cb = cb

    def set_last_will(self, topic, msg, retain=False, qos=0):
        self.last_will = (topic, msg, retain)

    def check_msg(self):
        return None

    def ping(self):
        self.ping_outstanding += 1


umqtt_mod.MQTTClient = _MockMQTTClient
sys.modules["lib.external.umqttsimple"] = umqtt_mod
