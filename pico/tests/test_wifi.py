"""
Tests for lib/Wifi.py

Bugs covered:
  Bug #1 – `ensure_connected()` referenced `self.is_connected` without calling
            it.  After fix: `self.is_connected()`.

Reconnection strategy (new):
  - connect(max_retries=N) raises RuntimeError after N failed attempts so the
    HealthManager can log and reset rather than the watchdog killing the device.
  - connect() calls self._tick() between retry sleeps to feed the watchdog.
  - Initial boot uses max_retries=None (wait indefinitely, watchdog fed).
  - Runtime calls (ensure_connected) use max_retries=20.
"""

import pytest
import lib.Wifi as wifi_mod
from lib.Wifi import PicoWifi


# ---------------------------------------------------------------------------
# Bug #1 – ensure_connected() actually reconnects when disconnected
# ---------------------------------------------------------------------------

class TestEnsureConnected:
    def test_ensure_connected_calls_connect_when_not_connected(self, monkeypatch):
        wifi = PicoWifi()
        wifi.wlan._connected = False
        wifi.wlan._status = 0

        connect_calls = []

        def _mock_connect(max_retries=20):
            connect_calls.append(True)
            wifi.wlan._connected = True
            wifi.wlan._status = 3

        monkeypatch.setattr(wifi, "connect", _mock_connect)
        wifi.ensure_connected()

        assert len(connect_calls) == 1, (
            "ensure_connected() must call connect() when not connected."
        )

    def test_ensure_connected_does_not_reconnect_when_already_connected(self, monkeypatch):
        wifi = PicoWifi()
        wifi.wlan._connected = True
        wifi.wlan._status = 3

        connect_calls = []

        def _mock_connect(max_retries=20):
            connect_calls.append(True)

        monkeypatch.setattr(wifi, "connect", _mock_connect)
        wifi.ensure_connected()

        assert len(connect_calls) == 0

    def test_ensure_connected_passes_max_retries_to_connect(self, monkeypatch):
        wifi = PicoWifi()
        wifi.wlan._connected = False

        received = {}

        def _mock_connect(max_retries=None):
            received["max_retries"] = max_retries
            wifi.wlan._connected = True

        monkeypatch.setattr(wifi, "connect", _mock_connect)
        wifi.ensure_connected(max_retries=5)

        assert received["max_retries"] == 5


# ---------------------------------------------------------------------------
# connect() – retry limit and watchdog tick
# ---------------------------------------------------------------------------

class TestConnectRetry:
    def _never_connecting_wifi(self, monkeypatch):
        """
        Return a PicoWifi whose WLAN never reports connected and whose
        status stays at 1 (connecting in progress).  sleep() is a no-op.
        """
        wifi = PicoWifi()
        wifi.wlan._connected = False
        wifi.wlan._status = 1
        # Prevent wlan.connect() from flipping _connected to True
        wifi.wlan.connect = lambda ssid, pw: None
        monkeypatch.setattr(wifi_mod, "sleep", lambda s: None)
        return wifi

    def test_raises_runtime_error_after_max_retries(self, monkeypatch):
        wifi = self._never_connecting_wifi(monkeypatch)
        with pytest.raises(RuntimeError, match="WiFi failed to reconnect after 3"):
            wifi.connect(max_retries=3)

    def test_no_retry_limit_with_max_retries_none(self, monkeypatch):
        # With max_retries=None, connect() never raises on its own.
        # We verify it loops at least once past retries=0 by using a counter.
        wifi = self._never_connecting_wifi(monkeypatch)

        call_count = [0]

        def _counting_status():
            call_count[0] += 1
            if call_count[0] >= 5:
                wifi.wlan._connected = True   # simulate eventual success
            return 1

        wifi.wlan.status = _counting_status

        wifi.connect(max_retries=None)   # should not raise
        assert wifi.wlan._connected is True

    def test_tick_called_between_retries(self, monkeypatch):
        ticks = []
        wifi = PicoWifi(tick=lambda: ticks.append(1))
        wifi.wlan._connected = False
        wifi.wlan._status = 1
        wifi.wlan.connect = lambda ssid, pw: None
        monkeypatch.setattr(wifi_mod, "sleep", lambda s: None)

        with pytest.raises(RuntimeError):
            wifi.connect(max_retries=3)

        # tick() called after initial sleep + once per retry = 4 total
        assert len(ticks) >= 4

    def test_tick_called_on_successful_connect(self, monkeypatch):
        ticks = []
        wifi = PicoWifi(tick=lambda: ticks.append(1))
        # WLAN mock connects immediately when wlan.connect() is called
        monkeypatch.setattr(wifi_mod, "sleep", lambda s: None)

        wifi.connect()

        assert len(ticks) >= 1   # at least the post-initial-sleep tick

    def test_negative_status_triggers_disconnect_and_retry(self, monkeypatch):
        """When status < 0, connect() must call disconnect() then retry __hw_connect."""
        wifi = PicoWifi()
        wifi.wlan._status = -1
        wifi.wlan._connected = False
        monkeypatch.setattr(wifi_mod, "sleep", lambda s: None)

        # Track calls to wlan.disconnect (not wifi.disconnect, to avoid method rebinding issues)
        disconnect_calls = []
        original_wlan_disconnect = wifi.wlan.disconnect
        wifi.wlan.disconnect = lambda: (disconnect_calls.append(1), original_wlan_disconnect())[1]

        # Replace __hw_connect so wlan.connect() doesn't auto-set _connected=True.
        # Succeed on the 3rd invocation.
        hw_calls = [0]

        def _counting_hw():
            hw_calls[0] += 1
            if hw_calls[0] >= 3:
                wifi.wlan._connected = True
                wifi.wlan._status = 3

        wifi._hw_connect = _counting_hw

        wifi.connect(max_retries=5)

        assert len(disconnect_calls) >= 1


# ---------------------------------------------------------------------------
# status_friendly – human-readable status messages
# ---------------------------------------------------------------------------

class TestStatusFriendly:
    @pytest.mark.parametrize("code,expected_fragment", [
        (3,  "Connection Successful"),
        (1,  "Connecting"),
        (0,  "Idle"),
        (-1, "Connection Failed"),
        (-2, "No Access Point"),
        (-3, "Wrong Password"),
    ])
    def test_known_status_codes(self, monkeypatch, code, expected_fragment):
        wifi = PicoWifi()
        wifi.wlan._status = code
        result = wifi.status_friendly()
        assert expected_fragment in result

    def test_is_connected_true_when_wlan_connected(self):
        wifi = PicoWifi()
        wifi.wlan._connected = True
        assert wifi.is_connected() is True

    def test_is_connected_false_when_wlan_disconnected(self):
        wifi = PicoWifi()
        wifi.wlan._connected = False
        assert wifi.is_connected() is False


# ---------------------------------------------------------------------------
# get_mac – returns a hex string from the WLAN MAC bytes
# ---------------------------------------------------------------------------

def test_get_mac_returns_hex_string():
    wifi = PicoWifi()
    mac = wifi.get_mac()
    assert isinstance(mac, str)
    assert len(mac) == 12
    assert all(c in "0123456789abcdef" for c in mac.lower())


# ---------------------------------------------------------------------------
# Static IP – ifconfig called when STATIC is set
# ---------------------------------------------------------------------------

def test_static_ip_applied_when_configured(monkeypatch):
    monkeypatch.setattr(wifi_mod, "STATIC", {
        "ip": "10.0.0.5",
        "subnet": "255.255.255.0",
        "gateway": "10.0.0.1",
        "DNS": "8.8.8.8",
    })

    ifconfig_calls = []
    wifi = PicoWifi()
    original_ifconfig = wifi.wlan.ifconfig

    def _record_ifconfig(config=None):
        if config is not None:
            ifconfig_calls.append(config)
        return original_ifconfig(config)

    wifi.wlan.ifconfig = _record_ifconfig
    wifi.wlan.connect = lambda ssid, pw: None

    wifi._hw_connect()

    assert len(ifconfig_calls) == 1
    assert ifconfig_calls[0][0] == "10.0.0.5"


def test_no_static_ip_when_static_is_none(monkeypatch):
    monkeypatch.setattr(wifi_mod, "STATIC", None)

    ifconfig_calls = []
    wifi = PicoWifi()
    original_ifconfig = wifi.wlan.ifconfig

    def _record_ifconfig(config=None):
        if config is not None:
            ifconfig_calls.append(config)
        return original_ifconfig(config)

    wifi.wlan.ifconfig = _record_ifconfig
    wifi.wlan.connect = lambda ssid, pw: None

    wifi._hw_connect()

    assert len(ifconfig_calls) == 0


# ---------------------------------------------------------------------------
# Resilience
# ---------------------------------------------------------------------------

def test_stuck_connecting_resets_radio(monkeypatch):
    wifi = PicoWifi()
    wifi.wlan._connected = False
    wifi.wlan._status = 1          # stuck "Connecting" (or 2, "No IP")
    wifi.wlan.connect = lambda ssid, pw: None
    monkeypatch.setattr(wifi_mod, "sleep", lambda s: None)

    resets = []
    monkeypatch.setattr(wifi, "reset_radio", lambda: resets.append(1))

    with pytest.raises(RuntimeError):
        wifi.connect(max_retries=40, attempt_timeout=10)
    assert len(resets) >= 2


def test_ensure_connected_reports_reconnect(monkeypatch):
    wifi = PicoWifi()
    monkeypatch.setattr(wifi_mod, "sleep", lambda s: None)
    wifi.wlan._connected = True
    assert wifi.ensure_connected() is False
    wifi.wlan._connected = False
    assert wifi.ensure_connected() is True


def test_unknown_status_does_not_raise():
    wifi = PicoWifi()
    wifi.wlan._status = 42
    assert "42" in wifi.status_friendly()


def test_static_ip_accepts_lowercase_dns_key(monkeypatch):
    monkeypatch.setattr(wifi_mod, "STATIC", {
        "ip": "10.0.0.5", "subnet": "255.255.255.0", "gateway": "10.0.0.1", "dns": "1.1.1.1",
    })
    calls = []
    wifi = PicoWifi()
    wifi.wlan.ifconfig = lambda config=None: calls.append(config)
    wifi.wlan.connect = lambda ssid, pw: None
    wifi._hw_connect()
    assert calls[0][3] == "1.1.1.1"
