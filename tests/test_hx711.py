"""HX711 scale: read_np_arr8 must work with numpy 2.x (the old numpy.uint8(ragged list) raised
"inhomogeneous shape" and crashed hector-server at start). RPi.GPIO is replaced by a stub."""
import sys
import types

import pytest

numpy = pytest.importorskip("numpy")


@pytest.fixture
def hx711(monkeypatch):
    rpi = types.ModuleType("RPi")
    gpio = types.ModuleType("RPi.GPIO")
    rpi.GPIO = gpio
    monkeypatch.setitem(sys.modules, "RPi", rpi)
    monkeypatch.setitem(sys.modules, "RPi.GPIO", gpio)
    monkeypatch.delitem(sys.modules, "Hector9000.conf.hx711", raising=False)
    from Hector9000.conf import hx711 as mod
    return mod


def make(mod, raw):
    hx = mod.HX711.__new__(mod.HX711)          # no GPIO access
    hx.read = lambda: raw
    return hx


def test_read_np_arr8_accepts_the_ragged_list_read_returns(hx711):
    # read() returns three one-element arrays (packbits) and a plain int, as on the real device
    raw = [numpy.array([0x56], dtype=numpy.uint8), numpy.array([0x34], dtype=numpy.uint8),
           numpy.array([0x12 ^ 0x80], dtype=numpy.uint8), 0]
    arr = make(hx711, raw).read_np_arr8()
    assert arr.dtype == numpy.uint8 and arr.shape == (4,)
    assert list(arr) == [0x56, 0x34, 0x12 ^ 0x80, 0]


def test_read_long_is_one_32_bit_value(hx711):
    raw = [numpy.array([1], dtype=numpy.uint8), numpy.array([0], dtype=numpy.uint8),
           numpy.array([0], dtype=numpy.uint8), 0]
    value = make(hx711, raw).read_long()
    assert int(numpy.ravel(value)[0]) == 1


class Chip:
    """The HX711 on the pins DOUT = 1 and PD_SCK = 2. alive=False: no power, DOUT is always low."""

    def __init__(self, value, alive=True):
        self.value, self.alive, self.pulses, self.clock = value, alive, 0, False

    def output(self, pin, on):
        self.pulses += bool(on and not self.clock)
        self.clock = bool(on)

    def input(self, pin):
        if not self.alive:
            return 0
        if self.pulses == 0:
            return 0                                    # a conversion is ready
        if self.pulses <= 24:
            return self.value >> (24 - self.pulses) & 1
        return 1


def on_chip(mod, monkeypatch, chip):
    monkeypatch.setattr(mod.GPIO, "output", chip.output, raising=False)
    monkeypatch.setattr(mod.GPIO, "input", chip.input, raising=False)
    hx = mod.HX711.__new__(mod.HX711)
    hx.DOUT, hx.PD_SCK, hx.GAIN = 1, 2, 1
    hx.LSByte, hx.MSByte, hx.MSBit, hx.LSBit = (2, -1, -1), (0, 3, 1), (0, 8, 1), (7, -1, -1)
    hx.set_reading_format("LSB", "MSB")
    return hx


def test_a_scale_without_power_is_an_error_and_not_zero_grams(hx711, monkeypatch):
    with pytest.raises(hx711.ScaleError):
        on_chip(hx711, monkeypatch, Chip(0, alive=False)).read()


@pytest.mark.parametrize("value", [0, 1, 0x7FFFFF, 0x800000, 0xFFFFFF])
def test_every_value_of_a_living_scale_is_accepted(hx711, monkeypatch, value):
    assert isinstance(on_chip(hx711, monkeypatch, Chip(value)).read_long(), int)


@pytest.mark.parametrize("times", [3, 5, 15])
@pytest.mark.parametrize("wrong", [0, 2 ** 24 - 1])
def test_one_wrong_reading_does_not_move_the_weight(hx711, monkeypatch, times, wrong):
    hx = hx711.HX711.__new__(hx711.HX711)
    values = [6000000] * times
    values[1] = wrong
    monkeypatch.setattr(hx, "read_long", iter(values).__next__, raising=False)
    assert hx.read_average(times) == 6000000
