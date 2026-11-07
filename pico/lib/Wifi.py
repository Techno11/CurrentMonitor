from ubinascii import hexlify
import network
from constants.secrets import PASSWORD, SSID, STATIC
from time import sleep
from constants.constants import get_debug

try:
    from constants.secrets import COUNTRY
except ImportError:
    COUNTRY = None

try:
    import rp2
except ImportError:
    rp2 = None

status_map = {
    3: "Got IP (Connection Successful)",
    1: "Connecting",
    2: "Connected, No IP",
    0: "Idle",
    -1: "Connection Failed",
    -2: "No Access Point Found",
    -3: "Wrong Password"
}

# Disable CYW43 power saving; the default power-save mode drops packets and connections
PM_NONE = getattr(network.WLAN, "PM_NONE", 0xa11140)

d_print = get_debug("Wifi")


class PicoWifi:

    def __init__(self, tick=None):
        d_print("Initilizing Wifi Module")

        # Optional callback invoked between retry sleeps (pass hb.hb to feed watchdog)
        self._tick = tick or (lambda: None)

        if COUNTRY and rp2 is not None:
            rp2.country(COUNTRY)

        self.wlan = network.WLAN(network.STA_IF)
        self._activate()

    def _activate(self):
        self.wlan.active(True)
        try:
            self.wlan.config(pm=PM_NONE)
        except Exception as e:
            d_print("Unable to disable power saving: %s", e)

    def connect(self, max_retries=None, attempt_timeout=15):
        """
        Block until WiFi is connected.

        max_retries=None  → no retry limit.
        max_retries=N     → raise RuntimeError after N failed attempts (~1 s each).

        If a single attempt sits in "Connecting" / "Connected, No IP" for attempt_timeout
        seconds (e.g. AP is up but DHCP isn't yet after a power outage) the radio is power
        cycled and the attempt restarted, so we can never wedge here.

        Calls self._tick() between every 1-second sleep so the watchdog is fed
        regardless of how long connecting takes.
        """
        self._hw_connect()
        sleep(1)
        self._tick()

        retries = 0
        attempt = 0
        while not self.is_connected():
            if max_retries is not None and retries >= max_retries:
                raise RuntimeError(
                    "WiFi failed to reconnect after %d attempts: %s" % (max_retries, self.status_friendly())
                )
            status = self.status()
            if status < 0:
                d_print("Failed to connect. %s. Retrying...", self.status_friendly())
                self.disconnect()
                self._hw_connect()
                attempt = 0
            elif status == 0:
                self._hw_connect()
                attempt = 0
            elif attempt >= attempt_timeout:
                d_print("Stuck at '%s', restarting radio", self.status_friendly())
                self.reset_radio()
                self._hw_connect()
                attempt = 0
            else:
                d_print("Wifi Connecting: %s", self.status_friendly())
            sleep(1)
            self._tick()
            retries += 1
            attempt += 1

        d_print("Connected to %s", SSID)

    def ensure_connected(self, max_retries=20):
        """
        Call in the main loop. Reconnects if WiFi dropped.

        Returns True if a reconnect happened (any open sockets are now stale).
        Raises RuntimeError after max_retries × 1 s so the caller's exception
        handler (HealthManager) can log and eventually reset.
        """
        if self.is_connected():
            return False
        d_print("WiFi not connected, attempting to connect...")
        self.connect(max_retries=max_retries)
        return True

    def _hw_connect(self):
        d_print("Attempting to connect to %s", SSID)
        if STATIC is not None:
            dns = STATIC.get("DNS", STATIC.get("dns"))
            self.wlan.ifconfig((STATIC["ip"], STATIC["subnet"], STATIC["gateway"], dns))
        self.wlan.connect(SSID, PASSWORD)

    # Power cycle the radio to clear a wedged CYW43 state
    def reset_radio(self):
        self.deinit()
        sleep(1)
        self._tick()
        self._activate()

    # Leave the radio cleanly (call before machine.reset())
    def deinit(self):
        try:
            self.wlan.disconnect()
        except Exception:
            pass
        self.wlan.active(False)

    def disconnect(self):
        d_print("Disconnecting")
        self.wlan.disconnect()

    def is_connected(self):
        return self.wlan.isconnected()

    def status_friendly(self):
        status = self.wlan.status()
        return status_map.get(status, "Unknown status %s" % status)

    def get_mac(self):
        wlan_mac = self.wlan.config('mac')
        return hexlify(wlan_mac).decode()

    def status(self):
        # -3 – failed due to incorrect password,
        # -2 – failed because no access point replied,
        # -1 – failed due to other problems,
        # 0 – no connection and no activity,
        # 1 – connecting in progress,
        # 2 – connected, waiting for DHCP,
        # 3 – connection successful.
        return self.wlan.status()
