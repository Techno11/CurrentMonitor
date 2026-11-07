"""
Tests for lib/Mux16.py

Bugs covered:
  Bug #2 – `current = 0` is a class variable (shared across instances).
            After fix: moved to __init__ as self.current = 0.
  Bug #5 – Negative channel numbers bypass the `> 15` guard.
            After fix: guard becomes `if input < 0 or input > 15`.
"""

import pytest
from lib.Mux16 import Mux16


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _make_mux():
    """Create a Mux16 on dummy pin numbers."""
    return Mux16(0, 1, 2, 3)


def _pin_state(mux):
    """Return (s0, s1, s2, s3) integer values from the mux's pins."""
    return (
        mux.s0.value(),
        mux.s1.value(),
        mux.s2.value(),
        mux.s3.value(),
    )


# ---------------------------------------------------------------------------
# Binary pin-output correctness for channels 0–15
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("channel,expected_s0_s1_s2_s3", [
    # channel → (S0=LSB, S1, S2, S3=MSB)
    (0,  (0, 0, 0, 0)),
    (1,  (1, 0, 0, 0)),
    (2,  (0, 1, 0, 0)),
    (3,  (1, 1, 0, 0)),
    (4,  (0, 0, 1, 0)),
    (7,  (1, 1, 1, 0)),
    (8,  (0, 0, 0, 1)),
    (15, (1, 1, 1, 1)),
])
def test_pin_output_for_channel(channel, expected_s0_s1_s2_s3):
    mux = _make_mux()
    mux.mux(channel)
    assert _pin_state(mux) == expected_s0_s1_s2_s3


# ---------------------------------------------------------------------------
# get_active returns the current channel
# ---------------------------------------------------------------------------

def test_get_active_after_mux():
    mux = _make_mux()
    mux.mux(7)
    assert mux.get_active() == 7


# ---------------------------------------------------------------------------
# next() wraps from 15 → 0 (initial state is 0, so first next() → 1)
# ---------------------------------------------------------------------------

def test_next_advances_channel():
    mux = _make_mux()
    mux.mux(0)
    mux.next()
    assert mux.get_active() == 1


def test_next_wraps_at_16():
    mux = _make_mux()
    mux.mux(15)
    mux.next()           # tries channel 16 → wraps to 0
    assert mux.get_active() == 0


# ---------------------------------------------------------------------------
# Bug #5: negative channel numbers
# Before fix: mux(-1) sets current = -1 (get_bin(-1) breaks or gives wrong bits)
# After fix:  mux(-1) resets to channel 0, same as out-of-range high values
# ---------------------------------------------------------------------------

def test_negative_channel_resets_to_zero():
    mux = _make_mux()
    mux.mux(5)
    mux.mux(-1)          # invalid – should reset to 0
    assert mux.get_active() == 0


def test_negative_channel_pins_are_all_low():
    mux = _make_mux()
    mux.mux(-1)
    assert _pin_state(mux) == (0, 0, 0, 0)


# ---------------------------------------------------------------------------
# Bug #2: class-variable isolation between instances
# Before fix: Mux16.current is shared – mux1.mux(5) also changes mux2.current
# After fix:  each instance has its own self.current
# ---------------------------------------------------------------------------

def test_two_instances_have_independent_current():
    mux1 = Mux16(0, 1, 2, 3)
    mux2 = Mux16(4, 5, 6, 7)

    mux1.mux(5)
    # mux2 was never explicitly moved; it should still be at channel 0
    assert mux1.get_active() == 5
    assert mux2.get_active() == 0


def test_two_instances_next_independent():
    mux1 = Mux16(0, 1, 2, 3)
    mux2 = Mux16(4, 5, 6, 7)

    mux1.mux(10)
    mux1.next()          # mux1 → 11
    # mux2 untouched
    assert mux1.get_active() == 11
    assert mux2.get_active() == 0
