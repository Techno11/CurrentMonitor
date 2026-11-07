from constants.constants import get_debug, UNHEALTHY_RESET_S
from lib.MQTT import PicoMQTTClient
from lib.Restart import restart
from time import ticks_ms, ticks_diff


d_print = get_debug("HealthManager")

class HealthManager:

    def __init__(self, mqtt: PicoMQTTClient, reset_after_s=UNHEALTHY_RESET_S):
        self.healthy = False
        self.last_log = ""
        # ticks_ms() when the current run of errors began, None while healthy
        self.err_start = None
        self.reset_after_ms = reset_after_s * 1000
        d_print("Initilizing")
        self.mqtt = mqtt

    def is_healthy(self):
        self.err_start = None
        if self.healthy is not True:
            self.healthy = True
            self.last_log = ""
            d_print("Healthy")
            try:
                self.mqtt.publish_log("Healthy")
            except Exception:
                d_print("Failed to publish log")

    def is_unhealthy(self, log):
        # Error start on first error (including when we've never been healthy since boot)
        if self.err_start is None:
            self.err_start = ticks_ms()

        # If we just became unhealthy or the log has changed
        if self.healthy or self.last_log != log:
            self.healthy = False
            self.last_log = log
            d_print("Unhealthy: %s", log)
            try:
                self.mqtt.publish_log(log)
            except Exception:
                d_print("Failed to publish log")

        # Restart after prolonged failure (ticks_diff handles 30-bit wraparound)
        if ticks_diff(ticks_ms(), self.err_start) > self.reset_after_ms:
            reason = "Restarting due to prolonged error: %s" % self.last_log
            try:
                self.mqtt.publish_log(reason)
            except Exception:
                d_print("Unable to publish last log. Restarting...")
            restart(reason)
