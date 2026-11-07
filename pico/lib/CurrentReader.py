import math
from machine import I2C, Pin
from time import ticks_ms, ticks_diff, sleep_ms, sleep_us
from lib.external.ADS1115 import ADS1115
from lib.Mux16 import Mux16
from constants.constants import (get_debug, CT_TURNS, BURDEN_OHMS, ADS_GAIN, ADS_RATE, SAMPLE_WINDOW_MS,
                                 NOISE_FLOOR_A, CAL_GAIN, CHANNEL_CAL_GAIN)

d_print = get_debug("ADS")

SCL_PIN = 5
SDA_PIN = 4

# ADS1115 addresses: ADDR -> GND, VCC, SDA, SCL
ADS_ADDRESSES = (0x48, 0x49, 0x4A, 0x4B)

# ADS1115 full-scale voltage for each ADS_GAIN index
FULL_SCALE_V = (6.144, 4.096, 2.048, 1.024, 0.512, 0.256)

# Free a bus left stuck by a brownout: a slave holding SDA low mid-byte is released by clocking
# SCL up to 9 times, then a STOP condition is sent.
def _recover_i2c_bus():
    sda = Pin(SDA_PIN, Pin.IN, Pin.PULL_UP)
    scl = Pin(SCL_PIN, Pin.OUT)
    scl.value(1)
    sleep_us(5)
    for _ in range(9):
        if sda.value():
            break
        scl.value(0)
        sleep_us(5)
        scl.value(1)
        sleep_us(5)
    scl.value(0)
    sleep_us(5)
    sda = Pin(SDA_PIN, Pin.OUT)
    sda.value(0)
    sleep_us(5)
    scl.value(1)
    sleep_us(5)
    sda.value(1)
    sleep_us(5)

# Attempt to define an ADS
def _get_ads(address, i2c):
    try:
        ads = ADS1115(i2c, address, ADS_GAIN)
        ads.read(rate=ADS_RATE, channel1=0, channel2=1)
        return ads
    except Exception as e:
        d_print("ADS addressed with %s unavailable: %s", hex(address), e)
        return None
    
    
# Calculate RMS of the AC component (DC offset removed before squaring)
def calculate_rms(data):
    if not data:
        return 0
    mean = sum(data) / len(data)
    squared_sum = sum((x - mean) * (x - mean) for x in data)
    return math.sqrt(squared_sum / len(data))

# RMS ADC counts -> RMS amps on the CT primary: burden volts / burden ohms × turns ratio
def counts_to_amps(rms_counts):
    volts = rms_counts * FULL_SCALE_V[ADS_GAIN] / 32768
    return volts / BURDEN_OHMS * CT_TURNS


# Noise adds in quadrature (RMS² = signal² + noise²), so remove it the same way. A plain
# subtraction would under-read every real load by NOISE_FLOOR_A.
def remove_noise(amps):
    if amps <= NOISE_FLOOR_A:
        return 0.0
    return math.sqrt(amps * amps - NOISE_FLOOR_A * NOISE_FLOOR_A)


# Full conversion for one channel
def to_amps(rms_counts, device, pin):
    amps = remove_noise(counts_to_amps(rms_counts))
    return amps * CAL_GAIN * CHANNEL_CAL_GAIN.get((device, pin), 1.0)

class CurrentReader:
    def __init__(self, tick=None, probe_attempts=5):
        tick = tick or (lambda: None)

        # ADS boards can come up after the Pico (slow power ramp after an outage), so retry the probe
        self.ads = [None] * len(ADS_ADDRESSES)
        for attempt in range(probe_attempts):
            _recover_i2c_bus()
            # Configure I2C
            i2c = I2C(0, scl=Pin(SCL_PIN), sda=Pin(SDA_PIN), freq=400000)
            for i, address in enumerate(ADS_ADDRESSES):
                d_print("Checking for ADS addressed with %s", hex(address))
                self.ads[i] = _get_ads(address, i2c)
            if self.get_active():
                break
            d_print("No ADS found (attempt %d of %d)", attempt + 1, probe_attempts)
            tick()
            sleep_ms(1000)
            tick()

        # Configure Mux
        self.mux = Mux16(18, 19, 20, 21)

    # Return which ADSs are active
    def get_active(self):
        return [i for i, ads in enumerate(self.ads) if ads is not None]

    def read_next(self):
        # Next Mux
        self.mux.next()

        # Throw away one conversion per ADS so the mux switch has settled
        for ads in self.ads:
            if ads is not None:
                ads.read(rate=ADS_RATE, channel1=0, channel2=1)

        # Record Start time
        start_time = ticks_ms()

        # Raw readings for each ADS
        readings = [[] for _ in self.ads]

        # Sample for a whole number of mains cycles
        while ticks_diff(ticks_ms(), start_time) < SAMPLE_WINDOW_MS:
            for i, ads in enumerate(self.ads):
                if ads is not None:
                    readings[i].append(ads.read(rate=ADS_RATE, channel1=0, channel2=1))

        final = []
        pin = self.mux.get_active()

        # Calc and append for each ADS we have
        for i, ads in enumerate(self.ads):
            if ads is not None and readings[i]:
                rms = calculate_rms(readings[i])
                amps = to_amps(rms, i, pin)
                d_print("ADS %s pin %s: %s samples, %s counts RMS -> %s A", i, pin, len(readings[i]), rms, amps)
                final.append({"device": i, "pin": pin, "current": amps})

        return final
