import json
from lib.external.umqttsimple import MQTTClient
from constants.secrets import MQTT
from constants.constants import get_debug, VERSION, AC_VOLTS, POWER_FACTOR, APPARENT_POWER
from machine import unique_id
from ubinascii import hexlify
from time import ticks_ms, ticks_diff, ticks_add

serial = hexlify(unique_id()).decode()
d_print = get_debug("MQTT")

# Socket timeout for every broker operation. Must stay well under the 8.4 s watchdog.
SOCKET_TIMEOUT_S = 3
# Broker drops us after 1.5 × keepalive without traffic; we ping every PING_INTERVAL_MS regardless
KEEPALIVE_S = 60
PING_INTERVAL_MS = 20000
# Consider the connection dead once this many pings go unanswered
MAX_OUTSTANDING_PINGS = 2
# Reconnect backoff
RECONNECT_MIN_MS = 2000
RECONNECT_MAX_MS = 60000
# Re-send every reading periodically even if unchanged, so HA never sits on a stale/unknown value
FULL_REFRESH_MS = 300000
# HA rejects states longer than 255 characters
MAX_LOG_LEN = 250
# Logs held while disconnected, flushed on reconnect
MAX_PENDING_LOGS = 5

# amps × volts is apparent power; real power needs the power factor
POWER_UNIT = "VA" if APPARENT_POWER else "W"
POWER_DEVICE_CLASS = "apparent_power" if APPARENT_POWER else "power"


def amps_to_power(amps, volts=AC_VOLTS):
    if APPARENT_POWER:
        return amps * volts
    return amps * volts * POWER_FACTOR


# Home Assistant publishes "online" here whenever it (re)starts
HA_STATUS_TOPIC = "homeassistant/status"
AVAILABILITY_TOPIC = f"{MQTT['topic']}/availability"
LOG_STATE_TOPIC = f"homeassistant/sensor/{MQTT['topic']}_logs/state"


# Get HA device block
def _get_discovery_device(mac):
    return {
        "connections": [["mac", mac]],
        "identifiers": [serial],
        "suggested_area": "Utility",
        "name": "Current Sensors",
        "manufacturer": "SPZ Software",
        "model": "n16 Current",
        "sw_version": VERSION,
    }

# Get HA discovery string for a current entity
def _get_discovery_current_entity(device, pin, mac):
    unique_id = f'{MQTT["topic"]}_{device}_{pin}'
    return json.dumps({
        "name": f'Power Sensor #{device+1}-{pin}',
        "device_class": POWER_DEVICE_CLASS,
        # Keeps long-term statistics so history outlives the recorder's purge window
        "state_class": "measurement",
        "state_topic": f'homeassistant/sensor/{unique_id}/state',
        "unique_id": unique_id,
        "unit_of_measurement": POWER_UNIT,
        "availability_topic": AVAILABILITY_TOPIC,
        "device": _get_discovery_device(mac),
    })

# Get HA discovery string for the logging entity (text state, so no device_class).
# No availability topic, so the last message before going offline stays visible.
def _get_discovery_log_entity(mac):
    return json.dumps({
        "name": "Current Sensor Logs",
        "state_topic": LOG_STATE_TOPIC,
        "unique_id": f'{MQTT["topic"]}_logs',
        "entity_category": "diagnostic",
        "icon": "mdi:text-box-outline",
        "device": _get_discovery_device(mac),
    })


class PicoMQTTClient:
    # Initilize
    def __init__(self, mac_address, devices=(), tick=None):
        self.last = [[-1] * 16 for _ in range(4)]
        d_print("Initializing MQTT")
        self.mac_address = mac_address
        # ADS indexes we publish discovery for
        self.devices = list(devices)
        # Optional callback to feed the watchdog during long operations
        self._tick = tick or (lambda: None)

        self.connected = False
        self.needs_sync = False
        self.last_error = "not connected yet"
        self.pending_logs = []
        self._next_attempt = ticks_ms()
        self._backoff_ms = RECONNECT_MIN_MS
        self._last_ping = ticks_ms()
        self._last_refresh = ticks_ms()
        # Extra subscriptions (topic bytes -> fn(msg)) and callbacks run on every sync()
        self._handlers = {}
        self._sync_hooks = []

        self.client = MQTTClient(MQTT["client_id"], MQTT["server_ip"], user=MQTT["username"], password=MQTT["password"], keepalive=KEEPALIVE_S)
        # Broker marks every entity unavailable if we vanish
        self.client.set_last_will(AVAILABILITY_TOPIC, "offline", retain=True)
        self.client.set_callback(self._on_message)

    # Connect to MQTT (raises on failure, never leaves a socket open)
    def connect(self):
        self.client.close()
        self._tick()
        self.client.connect(clean_session=True, timeout=SOCKET_TIMEOUT_S)
        self._tick()
        try:
            self.client.subscribe(HA_STATUS_TOPIC)
            for topic in self._handlers:
                self.client.subscribe(topic)
            self.client.publish(AVAILABILITY_TOPIC, "online", retain=True)
        except Exception:
            self.client.close()
            raise
        self.connected = True
        self.needs_sync = True
        self._backoff_ms = RECONNECT_MIN_MS
        self._last_ping = ticks_ms()
        d_print("Connected to %s MQTT Broker as %s", MQTT['server_ip'], MQTT['username'])

    # Disconnect from MQTT
    def disconnect(self):
        self.connected = False
        try:
            self.client.disconnect()
        except Exception:
            pass
        d_print("Disconnected from %s", MQTT['server_ip'])

    # Drop the connection (dead socket); next loop() reconnects after backoff
    def _fail(self, e):
        self.connected = False
        self.last_error = str(e) or repr(e)
        self.client.close()
        self._next_attempt = ticks_add(ticks_ms(), self._backoff_ms)
        self._backoff_ms = min(self._backoff_ms * 2, RECONNECT_MAX_MS)
        d_print("Connection lost: %s", self.last_error)

    # Socket is known stale (e.g. WiFi re-associated): reconnect immediately
    def drop(self, reason):
        self.connected = False
        self.last_error = reason
        self.client.close()
        self._next_attempt = ticks_ms()

    # Call every main-loop iteration. Raises while the broker is unreachable.
    def loop(self):
        if not self.connected:
            if ticks_diff(ticks_ms(), self._next_attempt) < 0:
                raise RuntimeError("MQTT disconnected: %s" % self.last_error)
            try:
                self.connect()
            except Exception as e:
                self._fail(e)
                raise RuntimeError("MQTT disconnected: %s" % self.last_error)

        try:
            # Handle incoming (HA birth message, PINGRESP)
            self.client.check_msg()

            now = ticks_ms()
            if ticks_diff(now, self._last_ping) >= PING_INTERVAL_MS:
                if self.client.ping_outstanding >= MAX_OUTSTANDING_PINGS:
                    raise OSError("Broker stopped answering pings")
                self.client.ping()
                self._last_ping = now

            if self.needs_sync:
                self.sync()
            elif ticks_diff(now, self._last_refresh) >= FULL_REFRESH_MS:
                self.reset_cache()
        except Exception as e:
            self._fail(e)
            raise

    # Incoming message callback
    def _on_message(self, topic, msg):
        if topic == HA_STATUS_TOPIC.encode() and msg == b"online":
            d_print("Home Assistant came online, resyncing")
            self.needs_sync = True
        elif topic in self._handlers:
            self._handlers[topic](msg)

    # Subscribe to an extra topic (takes effect on the next connect)
    def on_message(self, topic, fn):
        self._handlers[topic.encode()] = fn

    # Run fn at the end of every sync(), e.g. to send more discovery payloads
    def on_sync(self, fn):
        self._sync_hooks.append(fn)

    def discovery_device(self):
        return _get_discovery_device(self.mac_address)

    # Send everything HA needs: discovery, queued logs, and fresh readings
    def sync(self):
        for device in self.devices:
            self.discover(device)
        self.discover_logs()
        while self.pending_logs:
            self.publish(LOG_STATE_TOPIC, self.pending_logs[0], retain=True)
            self.pending_logs.pop(0)
        for fn in self._sync_hooks:
            fn()
        self.reset_cache()
        self.needs_sync = False

    # Forget last published values so every reading is sent again
    def reset_cache(self):
        self.last = [[-1] * 16 for _ in range(4)]
        self._last_refresh = ticks_ms()

    # Send discovery payloads for one ADS to MQTT Broker (retained, so HA gets them whenever it starts)
    def discover(self, device):
        for x in range(16):
            self.publish(f"homeassistant/sensor/{MQTT['topic']}_{device}_{x}/config", _get_discovery_current_entity(device, x, self.mac_address), retain=True)
            self._tick()

    # Register Logging Entity
    def discover_logs(self):
        self.publish(f"homeassistant/sensor/{MQTT['topic']}_logs/config", _get_discovery_log_entity(self.mac_address), retain=True)

    # Publish Log message (queued and re-raised if the broker is unreachable)
    def publish_log(self, data):
        data = str(data)[:MAX_LOG_LEN]
        try:
            self.publish(LOG_STATE_TOPIC, data, retain=True)
        except Exception:
            self.queue_log(data)
            raise

    # Hold a log until we're connected
    def queue_log(self, data):
        data = str(data)[:MAX_LOG_LEN]
        if self.pending_logs and self.pending_logs[-1] == data:
            return
        self.pending_logs.append(data)
        if len(self.pending_logs) > MAX_PENDING_LOGS:
            self.pending_logs.pop(0)

    # Publish Measured Current to MQTT
    def publish_current(self, device, pin, data, volts=AC_VOLTS):
        # Calculate power
        calc = round(amps_to_power(data, volts), 2)

        # Check if the data has changed
        whole_number = int(calc)
        if self.last[device][pin] == whole_number:
            d_print("Data hasn't changed, not publishing device %s pin %s (%s)", device, pin, data)
        else:
            self.publish(f"homeassistant/sensor/{MQTT['topic']}_{device}_{pin}/state", calc)
            self.last[device][pin] = whole_number

    # Raw publish. On failure the socket is dropped and the error re-raised; loop() reconnects.
    def publish(self, topic, payload, retain=False):
        if not self.connected:
            raise RuntimeError("MQTT disconnected: %s" % self.last_error)
        try:
            self.client.publish(topic, str(payload), retain=retain)
        except Exception as e:
            self._fail(e)
            raise
        d_print("Published '%s' to '%s'", payload, topic)
