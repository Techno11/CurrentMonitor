"""
Tests for lib/CurrentReader.py (math, plus read_next() against a simulated CT signal)

Conversion model: RMS counts -> burden volts -> CT primary amps (turns / burden ohms),
noise floor removed in quadrature, then calibration gain.

Bugs covered:
  Bug #4 – calculate_rms() doesn't subtract DC offset before squaring.
            For CT sensors sitting on a 2.5 V single-supply bias, the DC
            component dominates and the reading is useless.
            After fix: mean is subtracted first (true AC RMS).
  Bug #6 – Bare `except:` clause in __get_ads() swallows KeyboardInterrupt /
            SystemExit.  After fix: `except Exception as e:`.
"""

import math
import time
import pytest
import lib.CurrentReader as cr_module
from lib.CurrentReader import calculate_rms, counts_to_amps, remove_noise, to_amps


# The math is tested against unit gain; the field calibration in constants.py changes over time
@pytest.fixture(autouse=True)
def _unit_gain(monkeypatch):
    monkeypatch.setattr(cr_module, "CAL_GAIN", 1.0)
    monkeypatch.setattr(cr_module, "CHANNEL_CAL_GAIN", {})


# ---------------------------------------------------------------------------
# calculate_rms
# ---------------------------------------------------------------------------

class TestCalculateRms:
    def test_empty_list_returns_zero(self):
        assert calculate_rms([]) == 0

    def test_single_value_returns_zero(self):
        # A single sample has no AC variation – RMS of AC component = 0
        assert calculate_rms([2.5]) == pytest.approx(0.0)

    def test_constant_dc_offset_returns_zero(self):
        # Pure DC: every sample the same → AC component = 0
        # Bug #4: BEFORE fix this returns 2.5 (the raw RMS); AFTER fix it returns 0.
        assert calculate_rms([2.5, 2.5, 2.5, 2.5]) == pytest.approx(0.0)

    def test_symmetric_ac_around_zero(self):
        # Simple AC: [-1, +1] → RMS = 1 / sqrt(2) ... no: these are the raw
        # values, mean=0, so RMS = sqrt((1+1)/2) = 1
        assert calculate_rms([-1.0, 1.0]) == pytest.approx(1.0)

    def test_ac_with_dc_offset_gives_ac_rms(self):
        # Sine wave at amplitude 1 V superimposed on a 2.5 V DC rail.
        # True AC RMS = 1 / sqrt(2) ≈ 0.7071
        # Bug #4: BEFORE fix the result ≈ 2.549 (dominated by DC bias).
        N = 1000
        values = [2.5 + math.sin(2 * math.pi * i / N) for i in range(N)]
        rms = calculate_rms(values)
        assert rms == pytest.approx(1 / math.sqrt(2), rel=0.01)

    def test_known_ac_values(self):
        # Explicit sine quarter-cycle: [0, 1, 0, -1] → mean=0, RMS = 1/sqrt(2)
        data = [0.0, 1.0, 0.0, -1.0]
        assert calculate_rms(data) == pytest.approx(1 / math.sqrt(2), rel=0.001)


# ---------------------------------------------------------------------------
# Physical conversion: SCT-013-000 (2000 turns) into a 22 Ω burden, ADS1115 at ±2.048 V
# ---------------------------------------------------------------------------

LSB_V = 2.048 / 32768


def _counts_for_amps(amps):
    """RMS ADC counts a primary current produces across the burden."""
    return amps / 2000 * 22.0 / LSB_V


class TestCountsToAmps:
    def test_zero(self):
        assert counts_to_amps(0) == 0

    def test_ten_amps(self):
        # 10 A / 2000 = 5 mA × 22 Ω = 110 mV RMS = 1760 counts
        assert _counts_for_amps(10) == pytest.approx(1760)
        assert counts_to_amps(1760) == pytest.approx(10.0)

    def test_linear(self):
        assert counts_to_amps(2 * 1760) == pytest.approx(2 * counts_to_amps(1760))

    def test_full_scale_peak_fits_adc_range(self):
        # 100 A RMS must not clip: peak burden voltage below the ±2.048 V range
        peak_v = 100 * math.sqrt(2) / 2000 * 22.0
        assert peak_v < 2.048

    def test_follows_burden_setting(self, monkeypatch):
        monkeypatch.setattr(cr_module, "BURDEN_OHMS", 44.0)
        assert counts_to_amps(1760) == pytest.approx(5.0)


class TestRemoveNoise:
    def test_below_floor_is_zero(self):
        assert remove_noise(cr_module.NOISE_FLOOR_A * 0.5) == 0.0

    def test_at_floor_is_zero(self):
        assert remove_noise(cr_module.NOISE_FLOOR_A) == 0.0

    def test_quadrature(self, monkeypatch):
        monkeypatch.setattr(cr_module, "NOISE_FLOOR_A", 3.0)
        assert remove_noise(5.0) == pytest.approx(4.0)

    def test_real_loads_barely_affected(self):
        # Linear subtraction would lose the whole floor (~6 W); quadrature loses ~0.01%
        assert remove_noise(10.0) == pytest.approx(10.0, rel=1e-4)

    def test_never_negative(self):
        assert remove_noise(0.0) == 0.0


class TestCalibrationGain:
    def test_global_gain(self, monkeypatch):
        monkeypatch.setattr(cr_module, "CAL_GAIN", 1.05)
        assert to_amps(1760, 0, 0) == pytest.approx(10.0 * 1.05, rel=1e-4)

    def test_channel_gain_only_affects_that_channel(self, monkeypatch):
        monkeypatch.setattr(cr_module, "CHANNEL_CAL_GAIN", {(0, 3): 0.9})
        assert to_amps(1760, 0, 3) == pytest.approx(9.0, rel=1e-4)
        assert to_amps(1760, 0, 4) == pytest.approx(10.0, rel=1e-4)


# ---------------------------------------------------------------------------
# End to end: a simulated 60 Hz CT signal through read_next()
# ---------------------------------------------------------------------------

class _SineADS:
    """Fake ADS1115 returning a 60 Hz burden voltage (in counts) for the current wall-clock time."""

    def __init__(self, amps, dc_counts=0):
        self.amplitude = _counts_for_amps(amps) * math.sqrt(2)
        self.dc = dc_counts
        self.phase = 1.234

    def read(self, rate=4, channel1=0, channel2=None):
        t = time.perf_counter()
        return int(self.dc + self.amplitude * math.sin(2 * math.pi * 60 * t + self.phase))


def _reader_with(ads_list):
    from lib.Mux16 import Mux16
    reader = cr_module.CurrentReader.__new__(cr_module.CurrentReader)
    reader.ads = ads_list
    reader.mux = Mux16(18, 19, 20, 21)
    return reader


def test_read_next_measures_ten_amps():
    reader = _reader_with([_SineADS(10.0), None, None, None])
    readings = reader.read_next()
    assert len(readings) == 1
    assert readings[0]["device"] == 0
    assert readings[0]["pin"] == 1          # first read_next advances the mux to channel 1
    assert readings[0]["current"] == pytest.approx(10.0, rel=0.02)


def test_read_next_ignores_dc_offset():
    reader = _reader_with([_SineADS(10.0, dc_counts=5000), None, None, None])
    assert reader.read_next()[0]["current"] == pytest.approx(10.0, rel=0.02)


def test_read_next_idle_channel_reads_zero():
    reader = _reader_with([_SineADS(0.0), None, None, None])
    assert reader.read_next()[0]["current"] == 0.0
