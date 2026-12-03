# Live mains voltage, used in place of the fixed AC_VOLTS.
# A Home Assistant automation publishes a smart plug's voltage (retained) to VOLTAGE_TOPIC.
from time import ticks_ms, ticks_diff
from constants.constants import get_debug, AC_VOLTS, VOLTAGE_STALE_S, VOLTAGE_RANGE
from constants.secrets import MQTT

d_print = get_debug("Voltage")

VOLTAGE_TOPIC = f"{MQTT['topic']}/voltage"


class Voltage:

    def __init__(self, mqtt):
        self.mqtt = mqtt
        self.volts = None
        self._received = None
        self._was_live = None
        mqtt.on_message(VOLTAGE_TOPIC, self._on_voltage)

    # MQTT callback; ignores anything that isn't a plausible mains reading
    def _on_voltage(self, msg):
        try:
            volts = float(msg)
        except ValueError:
            d_print("Ignoring voltage %s", msg)
            return
        if VOLTAGE_RANGE[0] <= volts <= VOLTAGE_RANGE[1]:
            self.volts = volts
            self._received = ticks_ms()
        else:
            d_print("Voltage %s out of range", volts)

    def is_live(self):
        return self._received is not None and ticks_diff(ticks_ms(), self._received) <= VOLTAGE_STALE_S * 1000

    # Volts to use for power right now
    def get(self):
        return self.volts if self.is_live() else AC_VOLTS

    # Call every main-loop iteration: logs when the source switches between live and fallback
    def poll(self):
        live = self.is_live()
        if live == self._was_live:
            return
        msg = "Voltage: live (%s V)" % self.volts if live else "Voltage: no live reading, using %s V" % AC_VOLTS
        try:
            self.mqtt.publish_log(msg)
        except Exception:
            return  # retried next loop
        self._was_live = live
