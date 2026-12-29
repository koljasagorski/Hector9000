"""The abort must stop the liquid at once, in every state. Real HectorHardware, HectorServer and
HectorRemote; only the Python modules of the GPIO pins, servos and MQTT are replaced. No broker."""
import importlib
import json
import os
import random
import signal
import sys
import threading
import time
import types

import pytest

from Hector9000.conf.HectorConfig import config
from Hector9000.utils.GlassWatch import GlassWatch

LIMIT_S = 0.2                       # from the abort to "pump off and valve closed"
PUMP, SENSE, DAT = config["pump"]["MOTOR"], config["arm"]["SENSE"], config["hx711"]["DAT"]
MODULES = ("Hector9000.conf.hx711", "Hector9000.HectorHardware", "Hector9000.HectorServer",
           "Hector9000.HectorSimulator")


class Rig:
    """The robot as the faked modules see it. Knows when liquid could flow."""

    def __init__(self):
        self.pump, self.open, self.arm_out = False, set(), True
        self.changes = []           # (time, "pump" / valve number, on)
        self.ml, self.t_flow, self.ml_per_s = 0.0, None, 150.0
        self.before_write = lambda channel, opening: None       # hook: may wait or raise
        self.writing = False

    def _change(self, what, on):
        now = time.monotonic()
        if self.t_flow is not None:
            self.ml += (now - self.t_flow) * self.ml_per_s
        if what == "pump":
            self.pump = on
        else:
            (self.open.add if on else self.open.discard)(what)
        self.t_flow = now if self.pump and self.open else None
        self.changes.append((now, what, on))

    def weight(self):
        self._change("look", True)
        self.changes.pop()
        self.open.discard("look")
        return self.ml

    @property
    def dry(self):
        return not self.pump and not self.open

    def stopped_at(self):
        assert self.dry, (self.pump, self.open)
        return max([t for t, _, on in self.changes if not on], default=0.0)

    # --- RPi.GPIO
    def setup(self, pin, mode, *args, **kw):
        if pin == PUMP and self.pump != (mode == "out"):
            self._change("pump", mode == "out")

    def input(self, pin):
        return int(self.arm_out) if pin == SENSE else 0

    # --- PCA9685
    def set_pwm(self, channel, on, off):
        assert not self.writing, "two threads on the I2C bus"
        self.writing = True
        try:
            if channel < 12:
                opening = off == config["pca9685"]["valvepositions"][channel][0]
                self.before_write(channel, opening)
                if opening != (channel in self.open):
                    self._change(channel, opening)
            else:
                time.sleep(0.0005)
        finally:
            self.writing = False


class Scale:
    OFFSET, REFERENCE_UNIT = 0.0, 1.0

    def __init__(self, rig):
        self.rig, self.fail, self.hang, self.reading = rig, None, None, threading.Event()

    def get_weight(self, times):
        self.reading.set()
        if self.hang:
            self.hang.wait(5)
        if self.fail:
            raise self.fail
        time.sleep(0.02)
        return self.rig.weight()

    def tare(self):
        self.rig.ml = 0.0
        self.get_weight(1)
        self.rig.ml = 0.0

    def __getattr__(self, name):        # set_reading_format, reset, ...
        return lambda *args: None


@pytest.fixture
def rig(monkeypatch):
    rig = Rig()
    gpio = types.ModuleType("RPi.GPIO")
    gpio.BOARD, gpio.OUT, gpio.IN = "board", "out", "in"
    gpio.setmode = gpio.output = lambda *args: None
    gpio.setup, gpio.input = rig.setup, rig.input
    rpi = types.ModuleType("RPi")
    rpi.GPIO = gpio
    pca = types.ModuleType("Adafruit_PCA9685")
    pca.PCA9685 = lambda busnum: types.SimpleNamespace(set_pwm=rig.set_pwm, set_pwm_freq=lambda freq: None)
    fakes = {"RPi": rpi, "RPi.GPIO": gpio, "Adafruit_PCA9685": pca}
    try:
        import numpy  # noqa: F401
    except ImportError:
        fakes["numpy"] = types.ModuleType("numpy")      # only imported, not used here
    for name, module in fakes.items():
        monkeypatch.setitem(sys.modules, name, module)
    for name in MODULES:
        monkeypatch.delitem(sys.modules, name, raising=False)
    monkeypatch.delenv("HECTOR_SIM", raising=False)
    hardware = importlib.import_module("Hector9000.HectorHardware")
    monkeypatch.setattr(hardware, "HX711", lambda *pins: Scale(rig))
    yield rig
    for name in MODULES:                # nobody else may get the module with the fakes
        sys.modules.pop(name, None)


@pytest.fixture
def hw(rig):
    return sys.modules["Hector9000.HectorHardware"].HectorHardware(config)


class Pour(threading.Thread):
    def __init__(self, hw, index=3, amount=1000, **kw):
        super().__init__(daemon=True)
        self.args, self.kw, self.result = (index, amount), kw, None
        self.hw = hw
        self.start()

    def run(self):
        self.result = self.hw.valve_dose(*self.args, **self.kw)

    def end(self, seconds=3):
        self.join(seconds)
        assert not self.is_alive(), "valve_dose hangs"
        return self.result


def wait_for(condition, seconds=3):
    end = time.monotonic() + seconds
    while not condition():
        assert time.monotonic() < end, "timeout"
        time.sleep(0.001)


# --------------------------------------------------------------- valve_dose --
def test_a_normal_dose_is_measured_and_leaves_everything_closed(rig, hw):
    seen = []
    res = hw.valve_dose(3, 40, cback=lambda ml, s: seen.append((ml, s)))
    assert res["ok"] and res["result"] == "ok" and 40 <= res["ml"] < 90
    assert 0 <= res["first_s"] <= res["s"] < 2
    assert rig.dry and {what for _, what, _ in rig.changes} == {"pump", 3}
    assert len(seen) >= 2 and seen == sorted(seen)


class SlowScale(Scale):
    """Like the real one: a weight takes 0.5 s and is the one of the middle of that time."""

    def get_weight(self, times):
        time.sleep(0.25)
        weight = self.rig.weight()
        time.sleep(0.25)
        return weight

    def tare(self):
        self.rig.ml = 0.0


def test_the_pump_stops_before_the_amount_is_reached(rig, hw):
    rig.ml_per_s, hw.hx = 10.0, SlowScale(rig)
    stop, hose = hw.pour_stop, 6.0

    def runs_on():
        if rig.pump:
            rig.ml += hose
        stop()
    hw.pour_stop = runs_on
    for index, amount, limit in ((3, 60, 12), (3, 60, 5), (4, 20, 5), (4, 20, 4)):   # the first time it learns
        res = hw.valve_dose(index, amount)
        assert res["ok"] and abs(rig.ml - amount) <= limit and abs(res["ml"] - rig.ml) <= 1


def test_the_calibration_of_the_scale(server, monkeypatch):
    refs = []
    monkeypatch.setattr(server.hector, "set_scale_ref", refs.append, raising=False)
    old = server.glass
    for payload in (b"what", b"nan", b"0", b"-1100", b"1e9"):
        server.on_message(Client(), None, Msg("Hardware/scale_ref", payload))
    assert refs == [] and server.glass is old
    server.on_message(Client(), None, Msg("Hardware/scale_ref", b"1100.50"))
    assert refs == [1100.5] and server.glass is not old
    for raw, answer in ((123456.0, 123456.0), (None, "nan")):
        monkeypatch.setattr(server.hector, "scale_raw", lambda: raw, raising=False)
        main = Client()
        server.on_message(main, None, Msg("Hardware/scale_raw", b"true"))
        assert main.sent[-1][:2] == ("scale_raw/return", answer)


def test_an_empty_bottle_and_a_missing_arm_are_not_ok(rig, hw):
    rig.ml_per_s = 0.0
    res = hw.valve_dose(3, 40, timeout=0.3)
    assert (res["ok"], res["result"], res["ml"], res["first_s"]) == (False, "timeout", 0, None) and rig.dry
    rig.arm_out, rig.changes = False, []
    assert hw.valve_dose(3, 40)["result"] == "arm"
    assert hw.valve_dose(12, 40)["result"] == "error" and rig.changes == []


def test_a_glass_that_was_moved_does_not_change_the_measured_amount(rig, hw):
    scale, offset = hw.hx, []
    real = scale.get_weight
    scale.get_weight = lambda times: real(times) - (offset[0] if offset else 0)
    pour = Pour(hw, amount=60)
    wait_for(lambda: rig.open)
    offset.append(100)
    res = pour.end()
    assert res["result"] == "ok" and rig.dry and 60 <= res["ml"] < 130


class Platform(Scale):
    """With something on it that is no liquid (cup, grams), and a tare that can be read like the one of the HX711."""
    REFERENCE_UNIT = 1.0

    def __init__(self, rig):
        super().__init__(rig)
        self.OFFSET, self.cup = 0.0, 50.0

    def get_weight(self, times):
        super().get_weight(times)
        return self.rig.ml + self.cup - self.OFFSET

    def tare(self):
        self.OFFSET += self.get_weight(1)


@pytest.fixture
def cup(rig, hw):
    rig.ml_per_s = 30.0
    hw.hx = Platform(rig)
    return hw.hx


@pytest.mark.parametrize("grams", [-100, -50, 80, 500])     # taken away (it was heavier), pushed, something put on it
def test_a_jump_of_the_weight_stops_the_liquid(rig, hw, cup, grams):
    cup.cup = 100.0
    pour = Pour(hw, jump=20)
    wait_for(lambda: rig.ml > 15)
    cup.cup += grams
    start = time.monotonic()
    res = pour.end()
    assert res["result"] == "jump" and not res["ok"] and 5 < res["ml"] < 40
    assert_stopped(rig, start)
    assert hw.valve_dose(4, 20, jump=20)["ok"]              # confirmed: whatever stands there now is fine


def test_the_cup_never_runs_over(rig, hw, cup):
    cup.cup, hw.FULL_G = 20.0, 100
    results = [hw.valve_dose(index, 40, jump=20) for index in (3, 4, 5, 6)]
    assert [r["result"] for r in results] == ["ok", "ok", "full", "full"] and rig.dry
    assert 90 <= rig.ml <= 104 and results[3]["ml"] == 0 and not results[2]["ok"]
    rig.ml = 0.0
    hw.new_cup()                                            # the next drink
    assert hw.valve_dose(3, 40, jump=20)["ok"]
    cup.cup = 300.0                                         # another, heavy glass: a jump, and people said "go on"
    assert hw.valve_dose(4, 40, jump=20)["result"] == "jump"
    assert [hw.valve_dose(4, 40, jump=20)["result"] for _ in range(2)] == ["ok", "full"] and rig.ml < 110


def test_a_pump_that_runs_too_long_stops_without_the_scale(rig, hw, cup):
    assert hw.valve_dose(3, 30)["ok"] and 20 < hw.flow[3] < 40
    hw.SLOW_S, real = 0.5, cup.get_weight
    cup.get_weight = lambda times: real(times) / 10         # the scale sees a tenth
    before = rig.ml
    res = hw.valve_dose(3, 30)
    assert res["result"] == "timeout" and rig.dry and rig.ml - before < 110
    hw.DRINK_S = 0.2
    assert hw.valve_dose(4, 300)["result"] == "full" and rig.dry
    hw.new_cup()
    cup.get_weight = real
    hw.DRINK_S = 150
    assert hw.valve_dose(4, 30)["ok"]


def test_a_light_empty_cup_that_is_taken_at_the_start(rig, hw, cup):
    cup.cup, rig.ml_per_s = 12.0, 0.0
    pour = Pour(hw, jump=20)
    wait_for(lambda: rig.open)
    cup.cup = 0.0
    assert pour.end()["result"] == "jump" and rig.dry


def test_a_cup_that_is_taken_between_two_ingredients(rig, hw, cup):
    assert hw.valve_dose(3, 30, jump=20)["ok"]
    rig.changes, cup.cup, rig.ml = [], 0.0, 0.0
    res = hw.valve_dose(4, 30, jump=20)
    assert (res["result"], res["ml"]) == ("jump", 0) and not [c for c in rig.changes if c[2]]
    cup.cup = 60.0
    assert hw.valve_dose(4, 30, jump=20)["ok"]
    cup.cup = 5.0                                           # the next drink, another cup
    hw.new_cup()
    assert hw.valve_dose(4, 30, jump=20)["ok"]


def test_pouring_drops_and_noise_are_no_jump(rig, hw, cup):
    noise, real = random.Random(3), cup.get_weight
    cup.get_weight = lambda times: real(times) + noise.uniform(-3, 3)
    for index in range(4):
        assert hw.valve_dose(index, 40, jump=20)["result"] == "ok"
        rig.ml += 12                                        # runs out of the hose afterwards


# ------------------------------------------------------------- no cup on the scale --
@pytest.fixture
def bar(hw, cup):
    """The server knows the empty platform: 0 g."""
    hw.glass = GlassWatch()
    hw.glass.see(0.0, 0.0)
    hw.glass.see(0.0, 2.0)
    return cup


@pytest.mark.parametrize("jump", [0, 20])
def test_nothing_is_poured_until_a_cup_stands_there(rig, hw, bar, jump):
    bar.cup = 0.0
    for _ in range(3):                                      # "go on" as often as they like
        res = hw.valve_dose(3, 40, jump=jump)
        hw.new_cup()
        assert (res["result"], res["ml"]) == ("jump", 0)
    assert rig.dry and rig.changes == []
    bar.cup = 5.0                                           # light, on a scale that shows only half of it
    assert hw.valve_dose(3, 40, jump=jump)["ok"]


@pytest.mark.parametrize("jump", [0, 20, 40])
@pytest.mark.parametrize("grams", [6.0, 45.0])
def test_a_cup_that_is_lifted_stops_the_pump_at_once(rig, hw, bar, grams, jump):
    bar.cup, rig.ml_per_s = grams, 0.0                      # before the first drop, held under the outlet
    pour = Pour(hw, jump=jump)
    wait_for(lambda: rig.open)
    bar.cup, lifted = 0.0, time.monotonic()
    assert pour.end()["result"] == "jump" and rig.dry and time.monotonic() - lifted < 0.5


@pytest.mark.parametrize("jump", [0, 20])
@pytest.mark.parametrize("grams", [6.0, 45.0])
def test_lifting_the_cup_again_and_again_never_gives_more_of_it(rig, hw, bar, grams, jump):
    """What the controller does: only the rest after every stop. The guest lifts the cup five times in one
    ingredient, holds it under the outlet and also says "go on" while he holds it."""
    bar.cup, up, on_scale = grams, [], bar.get_weight
    bar.get_weight = lambda times: -bar.OFFSET if on_scale(times) is None or up else on_scale(times)
    had, lifts = 0, 0
    while True:
        pour = Pour(hw, amount=120 - had, jump=jump)
        if lifts == 5:
            assert pour.end(10)["ok"]
            break
        wait_for(lambda: rig.open)
        time.sleep(0.3)
        up.append(1)
        res = pour.end()
        assert res["result"] == "jump" and rig.dry
        had, lifts, before = had + res["ml"], lifts + 1, rig.weight()
        hw.new_cup()
        assert hw.valve_dose(3, 120 - had, jump=jump)["ml"] == 0 and rig.weight() == before     # "go on" in the air
        hw.new_cup()
        up.clear()
    assert 120 <= rig.weight() < 150, rig.weight()             # all the liquid that ever ran


def test_a_guest_never_gets_an_ingredient_twice(rig, hw, bar):
    """Kolja, 2026-12-28: held up before the first drop, put down late, "go on": three times the alcohol.
    Here even the empty platform is learned wrong, so that nothing warns."""
    hw.glass.zero, bar.cup, rig.ml_per_s = -50.0, 0.0, 0.0
    hw.UNSEEN_S = 0.2
    pour = Pour(hw, amount=40, jump=20)
    wait_for(lambda: rig.open)
    time.sleep(0.4)
    bar.cup = 90.0                                          # the cup with what has run into it
    res = pour.end()
    assert (res["result"], res["ml"]) == ("jump", 40) and rig.dry     # nothing more of this ingredient


def test_an_abort_wins_over_a_jump(rig, hw, cup):
    pour = Pour(hw, jump=20)
    wait_for(lambda: rig.ml > 10)
    cup.cup = 0.0
    hw.abort()
    assert pour.end()["result"] == "aborted" and rig.dry


@pytest.mark.parametrize("where", ["tare", "readout", "callback", "open valve"])
def test_an_exception_never_leaves_the_pump_running(rig, hw, where):
    def boom(*args):
        raise OSError("boom")

    if where == "tare":
        hw.hx.fail = RuntimeError("boom")
    elif where == "open valve":
        rig.before_write = lambda channel, opening: opening and boom()
    pour = Pour(hw, cback=boom if where == "callback" else None)
    if where == "readout":
        wait_for(lambda: rig.open)
        hw.hx.fail = RuntimeError("boom")
    res = pour.end()
    assert res["result"] == "error" and not res["ok"] and rig.dry


def test_a_dead_scale_raises_instead_of_waiting_forever(rig, monkeypatch):
    hx711 = sys.modules["Hector9000.conf.hx711"]
    monkeypatch.setattr(sys.modules["RPi.GPIO"], "input", lambda pin: 1)       # never ready
    monkeypatch.setattr(hx711.HX711, "TIMEOUT", 0.1)
    hx = hx711.HX711.__new__(hx711.HX711)
    hx.DOUT = DAT
    start = time.monotonic()
    with pytest.raises(hx711.ScaleError):
        hx.read()
    assert time.monotonic() - start < 0.5


def test_a_dead_scale_does_not_keep_the_server_from_starting(rig, monkeypatch, capsys):
    hardware = sys.modules["Hector9000.HectorHardware"]
    scale = Scale(rig)
    scale.fail = hardware.ScaleError("HX711 scale does not answer")
    monkeypatch.setattr(hardware, "HX711", lambda *pins: scale)
    hw = hardware.HectorHardware(config)
    assert "does not answer" in capsys.readouterr().out
    assert hw.valve_dose(3, 40) == {"ok": False, "result": "error", "ml": 0, "s": 0.0, "first_s": None}
    assert rig.dry and not rig.changes


# ------------------------------------------------------------------- abort --
def abort_in_thread(hw):
    """As in the server: the abort comes from another thread. Returns (thread, time of the abort)."""
    thread = threading.Thread(target=hw.abort, daemon=True)
    start = time.monotonic()
    thread.start()
    return thread, start


def assert_stopped(rig, start, thread=None):
    if thread:
        thread.join(2)
        assert not thread.is_alive(), "the abort hangs"
    assert rig.dry and rig.stopped_at() - start < LIMIT_S


def test_abort_in_the_middle_of_a_pour(rig, hw):
    pour = Pour(hw)
    wait_for(lambda: rig.open and rig.weight() > 20)
    thread, start = abort_in_thread(hw)
    assert_stopped(rig, start, thread)
    res = pour.end(1)
    assert res["result"] == "aborted" and res["ml"] >= 20 and rig.dry


def test_abort_while_the_scale_hangs(rig, hw):
    hang, pour = threading.Event(), Pour(hw)
    wait_for(lambda: rig.open)
    hw.hx.hang = hang
    hw.hx.reading.clear()
    hw.hx.reading.wait(2)
    thread, start = abort_in_thread(hw)
    assert_stopped(rig, start, thread)
    assert pour.is_alive()              # still inside the scale, but nothing flows
    hw.hx.fail = RuntimeError("scale does not answer")
    hang.set()
    assert pour.end()["result"] == "aborted" and rig.dry


def test_the_latch_holds_for_the_whole_drink(rig, hw):
    hw.abort()
    for index in (1, 2):
        start = time.monotonic()
        assert hw.valve_dose(index, 40)["result"] == "aborted"
        assert time.monotonic() - start < 0.05
    assert not any(on for _, _, on in rig.changes)
    hw.clear_abort()
    assert hw.valve_dose(3, 40)["ok"]


def test_abort_during_the_tare_opens_nothing(rig, hw):
    hang = hw.hx.hang = threading.Event()
    pour = Pour(hw)
    hw.hx.reading.wait(2)
    hw.abort()
    hang.set()
    res = pour.end()
    assert (res["result"], res["ml"]) == ("aborted", 0) and not any(on for _, _, on in rig.changes)


def test_abort_between_pump_start_and_valve_open(rig, hw):
    between, go_on = threading.Event(), threading.Event()

    def before_write(channel, opening):
        if opening:
            between.set()
            go_on.wait(2)

    rig.before_write = before_write
    pour = Pour(hw)
    assert between.wait(2) and rig.pump and not rig.open
    thread, start = abort_in_thread(hw)
    wait_for(lambda: not rig.pump)                  # off although the other thread has the lock
    assert time.monotonic() - start < LIMIT_S
    go_on.set()                                     # now the valve opens, the abort is waiting
    assert_stopped(rig, start, thread)
    assert pour.end()["result"] == "aborted" and rig.dry


def test_abort_while_the_pour_is_closing_and_just_after_it(rig, hw):
    closing, go_on = threading.Event(), threading.Event()

    def before_write(channel, opening):
        if not opening and not closing.is_set():
            closing.set()
            go_on.wait(2)

    rig.before_write = before_write
    pour = Pour(hw, amount=30)
    assert closing.wait(3)
    thread, start = abort_in_thread(hw)
    go_on.set()
    assert_stopped(rig, start, thread)
    assert pour.end()["result"] == "ok"             # it was complete; the latch stops the next one
    assert hw.valve_dose(4, 30)["result"] == "aborted" and rig.dry


def test_double_abort_and_abort_with_nothing_running(rig, hw):
    hw.abort()
    hw.abort()
    assert rig.dry and not rig.changes              # no servo moved
    hw.clear_abort()
    pour = Pour(hw)
    wait_for(lambda: rig.open)
    threads = [abort_in_thread(hw) for _ in range(5)]
    for thread, start in threads:
        assert_stopped(rig, start, thread)
    assert pour.end()["result"] == "aborted"


def test_an_i2c_error_does_not_keep_the_valve_open(rig, hw):
    errors = [OSError("Remote I/O error")] * 2

    def before_write(channel, opening):
        if not opening and errors:
            raise errors.pop()

    rig.before_write = before_write
    pour = Pour(hw)
    wait_for(lambda: rig.open)
    thread, start = abort_in_thread(hw)
    assert_stopped(rig, start, thread)
    assert pour.end()["result"] == "aborted"


def test_a_dead_i2c_bus_stops_the_pump_and_the_next_abort_tries_again(rig, hw):
    broken = [True]

    def before_write(channel, opening):
        if not opening and broken:
            raise OSError("Remote I/O error")

    rig.before_write = before_write
    hw.CLOSE_S = 0.1
    hw.pump_start()
    hw.valve_open(5)
    with pytest.raises(OSError):
        hw.abort()
    assert not rig.pump and rig.open == {5}
    broken.clear()
    hw.abort()                                      # the UI repeats it every 500 ms
    assert rig.dry


def fail_to_close(rig, seconds=None):
    """The I2C bus fails with every closing from the first one on, for some time or until down.clear()."""
    down, first = threading.Event(), []
    down.set()

    def before_write(channel, opening):
        if not opening and down.is_set():
            first.append(time.monotonic())
            if seconds is None or time.monotonic() < first[0] + seconds:
                raise OSError("Remote I/O error")

    rig.before_write = before_write
    return down


def test_a_disturbed_i2c_bus_delays_the_closing_but_does_not_prevent_it(rig, hw):
    fail_to_close(rig, 0.3)
    assert hw.valve_dose(3, 40)["result"] == "ok"
    assert rig.dry and hw.open_valves == []


def test_a_valve_that_did_not_close_never_pours_along(rig, hw):
    hw.CLOSE_S = 0.1
    down = fail_to_close(rig)
    with pytest.raises(OSError):
        hw.valve_dose(3, 40)
    assert not rig.pump and rig.open == {3}
    hw.clear_abort()
    rig.changes = []
    with pytest.raises(OSError):                    # still stuck: the pump stays off
        hw.valve_dose(5, 40)
    assert rig.changes == [] and rig.open == {3}
    down.clear()
    assert hw.valve_dose(5, 40)["ok"] and rig.dry
    assert [(what, on) for _, what, on in rig.changes] == [
        (3, False), ("pump", True), (5, True), ("pump", False), (5, False)]


def test_abort_closes_every_open_valve(rig, hw):
    for index in range(12):
        hw.valve_open(index)
    hw.abort()
    assert rig.dry and hw.open_valves == []


@pytest.mark.parametrize("broken", ["scale", "servos"])
def test_the_pump_of_a_crashed_process_is_stopped_before_anything_can_fail(rig, monkeypatch, broken):
    def boom(*args, **kw):
        raise OSError("Remote I/O error")

    hardware = sys.modules["Hector9000.HectorHardware"]
    if broken == "scale":
        monkeypatch.setattr(hardware, "HX711", boom)
    else:
        monkeypatch.setattr(sys.modules["Adafruit_PCA9685"], "PCA9685", boom)
    rig.pump = True
    with pytest.raises(OSError):
        hardware.HectorHardware(config)
    assert not rig.pump


def test_a_failed_tare_keeps_the_calibration(rig, monkeypatch):
    hx711 = sys.modules["Hector9000.conf.hx711"]
    hx = hx711.HX711.__new__(hx711.HX711)
    hx.set_reference_unit(2145)
    raw = [100000]

    def read_long():
        if raw[0] is None:
            raise hx711.ScaleError("HX711 scale does not answer")
        return raw[0]

    hx.read_long = read_long
    hx.tare()
    raw[0] = None
    with pytest.raises(hx711.ScaleError):
        hx.tare()
    raw[0] = 100000 + 50 * 2145
    assert hx.get_weight(5) == 50
    hx.tare()
    assert hx.get_weight(5) == 0


def test_abort_during_cleaning_and_ringing(rig, hw):
    hw.pump_start()
    hw.valve_open(7)
    bell = threading.Thread(target=hw.ping, args=(3,), daemon=True)
    bell.start()
    thread, start = abort_in_thread(hw)
    assert_stopped(rig, start, thread)
    bell.join(3)
    assert not bell.is_alive()


def test_abort_at_any_moment(rig, hw):
    rng = random.Random(9000)
    rig.ml_per_s = 1000.0
    done = threading.Event()

    def bell():                                     # keeps the I2C bus busy (really: 6 writes a second)
        while not done.wait(0.002):
            hw.finger(1)

    threading.Thread(target=bell, daemon=True).start()
    results = set()
    for _ in range(60):
        hw.clear_abort()
        hw.new_cup()
        rig.changes, rig.ml = [], 0.0
        pour = Pour(hw, amount=40)
        time.sleep(rng.uniform(0, 0.3))
        thread, start = abort_in_thread(hw)
        thread.join(2)
        end = time.monotonic()
        results.add(pour.end()["result"])
        assert rig.dry and end - start < LIMIT_S
        assert not [c for c in rig.changes if c[2] and c[0] > end], "opened after the abort"
    done.set()
    assert results == {"ok", "aborted"}


# ------------------------------------------------------------------ server --
class Client:
    def __init__(self):
        self.sent = []

    def publish(self, topic, payload=None, qos=0, retain=False):
        assert not retain
        self.sent.append((topic.replace("Hector9000/Hardware/", ""), payload, qos))

    def got(self, topic):
        return [json.loads(p) for t, p, _ in self.sent if t == topic]


class Msg:
    def __init__(self, topic, payload=b"", retain=False):
        self.topic, self.payload, self.retain = "Hector9000/" + topic, payload, retain


@pytest.fixture
def server(rig, monkeypatch):
    module = importlib.import_module("Hector9000.HectorServer")
    monkeypatch.setattr(module, "live", Client())
    module.abortable.set()
    module.glass.zero = -50.0       # with a cup on the scale
    return module


def test_the_server_aborts_from_the_other_thread_and_always_answers(rig, server):
    main = Client()

    def queue():        # the blocking client: one message after the other
        for payload in (b"3,1000,30,12", b"4,40,30,13"):
            server.on_message(main, None, Msg("Hardware/valve_dose", payload))

    thread = threading.Thread(target=queue, daemon=True)
    thread.start()
    wait_for(lambda: server.live.got("valve_dose/progress"))
    server.on_live_message(server.live, None, Msg("abort", b"x", retain=True))      # old: ignored
    time.sleep(0.05)
    assert not rig.dry
    start = time.monotonic()
    server.on_live_message(server.live, None, Msg("abort", b"x"))
    assert_stopped(rig, start)
    thread.join(3)
    first, queued = server.live.got("valve_dose/return")
    assert (first["seq"], first["valve"], first["target"], first["result"]) == (12, 4, 1000, "aborted")
    assert (queued["seq"], queued["result"], queued["ml"]) == (13, "aborted", 0)
    assert set(first) == {"seq", "ok", "valve", "ml", "target", "s", "first_s", "result"}
    progress = server.live.got("valve_dose/progress")[0]
    assert set(progress) == {"valve", "ml", "target", "s"} and isinstance(progress["ml"], int)
    assert 5 not in {what for _, what, _ in rig.changes}

    server.on_message(main, None, Msg("Hardware/drink_start", b"77"))
    assert main.sent == [("drink_start/return", b"77", 1)]
    server.on_message(main, None, Msg("Hardware/valve_dose", b"4,30,30,14"))
    assert server.live.got("valve_dose/return")[-1]["result"] == "ok"


def test_the_server_answers_nonsense_and_exceptions_too(rig, server, monkeypatch):
    for payload in (b"abc", b"1,2", b"1,2,3,4,5,6", b"", b"\xff"):
        server.on_message(Client(), None, Msg("Hardware/valve_dose", payload))
        assert server.live.got("valve_dose/return")[-1]["result"] == "error"

    def boom(**kw):
        raise OSError("boom")

    monkeypatch.setattr(server.hector, "valve_dose", boom)
    server.on_message(Client(), None, Msg("Hardware/valve_dose", b"1,2,3,4"))
    assert server.live.got("valve_dose/return")[-1] == {
        "ok": False, "result": "error", "ml": None, "s": 0.0, "first_s": None, "seq": 4, "valve": 2, "target": 2}


def test_no_abort_channel_no_liquid(rig, server):
    pour = Pour(server.hector)
    wait_for(lambda: rig.open)
    server.on_live_disconnect(None, None, 1)
    assert rig.dry and pour.end()["result"] == "aborted"
    main = Client()
    server.on_message(main, None, Msg("Hardware/drink_start", b"1"))        # at once, paho has not reconnected yet
    assert main.sent == [] and server.hector.valve_dose(1, 30)["result"] == "aborted"
    server.abortable.set()                                                  # subscribed again
    server.on_message(main, None, Msg("Hardware/drink_start", b"2"))
    assert main.sent and server.hector.valve_dose(1, 30)["ok"]


def test_the_abort_channel_is_lost_while_the_latch_is_cleared(rig, server, monkeypatch):
    clear = server.hector.clear_abort

    def lost_just_before_the_clear():
        server.on_live_disconnect(None, None, 1)
        clear()

    monkeypatch.setattr(server.hector, "clear_abort", lost_just_before_the_clear)
    main = Client()
    server.on_message(main, None, Msg("Hardware/drink_start", b"1"))
    assert main.sent == [] and server.hector.valve_dose(1, 30)["result"] == "aborted"


def test_the_server_answers_and_restarts_when_a_valve_does_not_close(rig, server):
    server.hector.CLOSE_S = 0.1
    fail_to_close(rig)
    with pytest.raises(SystemExit) as end:
        server.on_message(Client(), None, Msg("Hardware/valve_dose", b"3,40,30,1"))
    assert end.value.code                           # not 0: systemd restarts the service
    assert server.live.got("valve_dose/return")[0]["result"] == "error" and not rig.pump


@pytest.fixture
def fast(server, monkeypatch):
    """Cleaning 100 times faster."""
    monkeypatch.setattr(server.hector, "pause", lambda seconds: server.hector._aborted.wait(seconds / 100))
    return server


def test_cleaning_and_drying(rig, fast):
    fast.on_message(Client(), None, Msg("Hardware/cleanMe", b"4"))
    assert rig.dry and [what for _, what, on in rig.changes if on] == ["pump"] + [4] * 6
    rig.changes = []
    fast.on_message(Client(), None, Msg("Hardware/dryMe", b"4"))
    assert [(what, on) for _, what, on in rig.changes] == [(4, True), (4, False)]      # without the pump


@pytest.mark.parametrize("topic", ["cleanMe", "dryMe"])
def test_an_abort_ends_the_whole_cleaning_run(rig, fast, topic):
    def run():
        for pump in range(12):
            fast.on_message(Client(), None, Msg("Hardware/" + topic, b"%d" % pump))

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    wait_for(lambda: 1 in rig.open)
    start = time.monotonic()
    fast.on_live_message(fast.live, None, Msg("abort"))
    assert_stopped(rig, start)
    thread.join(2)
    assert not thread.is_alive() and rig.dry
    assert not [c for c in rig.changes if c[2] and (c[0] > start + 0.05 or c[1] == 2)]
    fast.on_message(Client(), None, Msg("Hardware/drink_start", b"1"))      # the next run works again
    rig.changes = []
    fast.on_message(Client(), None, Msg("Hardware/" + topic, b"5"))
    assert (5, True) in [(what, on) for _, what, on in rig.changes] and rig.dry


def test_an_error_while_cleaning_stops_the_pump_and_the_next_bottle_is_cleaned(rig, fast):
    def before_write(channel, opening):
        if channel == 4 and opening:
            raise OSError("Remote I/O error")

    rig.before_write = before_write
    fast.on_message(Client(), None, Msg("Hardware/cleanMe", b"4"))
    assert rig.dry
    fast.on_message(Client(), None, Msg("Hardware/cleanMe", b"5"))
    assert 5 in [what for _, what, on in rig.changes] and rig.dry


def test_an_abort_stops_the_opening_of_all_valves(rig, fast, monkeypatch):
    monkeypatch.setattr(fast.time, "sleep", lambda seconds: None)
    rig.before_write = lambda channel, opening: opening and channel == 3 and fast.hector._aborted.set()
    fast.do_all_valve_open()
    assert rig.open == {0, 1, 2, 3}
    fast.on_live_message(fast.live, None, Msg("abort"))
    assert rig.dry


@pytest.mark.parametrize("how", ["SIGTERM", "crash"])
@pytest.mark.parametrize("topic, payload", [("valve_dose", b"3,1000,30,1"), ("cleanMe", b"3"), ("pump_start", b"")])
def test_nothing_runs_on_when_the_process_ends(rig, server, monkeypatch, how, topic, payload):
    connected = []

    class Main(Client):
        def connect(self, host, port, keepalive):
            connected.append(keepalive)

        def loop_forever(self):
            if how == "SIGTERM":
                threading.Timer(0.2, os.kill, (os.getpid(), signal.SIGTERM)).start()
                server.on_message(self, None, Msg("Hardware/" + topic, payload))
                time.sleep(2)
            else:
                server.hector.pump_start()
                server.hector.valve_open(3)
                raise RuntimeError("boom")

    monkeypatch.setattr(server, "IdleClient", lambda client_id: Main())
    monkeypatch.setattr(server, "do_reset", lambda: None)
    monkeypatch.setattr(server, "start_live", lambda: None)
    old, start = signal.getsignal(signal.SIGTERM), time.monotonic()
    try:
        with pytest.raises(SystemExit if how == "SIGTERM" else RuntimeError):
            server.main()
    finally:
        signal.signal(signal.SIGTERM, old)
    assert rig.dry and rig.changes and time.monotonic() - start < 1
    assert connected[0] > 12 * (10 + 5 * 11 + 10 + 1)       # reads nothing while it cleans 12 bottles


def test_a_failing_abort_does_not_kill_the_thread(server, monkeypatch):
    monkeypatch.setattr(server.hector, "valve_close", lambda index: 1 / 0)
    server.hector.valve_open(1)
    server.on_live_message(server.live, None, Msg("abort"))


def test_the_server_reports_the_real_arm_position(rig, server):
    assert server.do_arm_isInOutPos() == "1"
    rig.arm_out = False
    assert server.do_arm_isInOutPos() == "0"


def test_the_log_does_not_grow_with_the_progress(server, capsys):
    server.on_message(Client(), None, Msg("Hardware/valve_dose/progress", b"{}"))
    assert capsys.readouterr().out == ""
    server.on_message(Client(), None, Msg("Hardware/ping", b"3"))       # hector-update filters these lines
    out = capsys.readouterr().out.splitlines()
    assert all(line.startswith(("Server: on_message: Hector9000/Hardware/ping,", "Server: ping ")) for line in out)


@pytest.mark.parametrize("value, simulated", [
    ("1", True), (None, False), ("", False), ("0", False), ("true", False), ("11", False)])
def test_only_hector_sim_1_selects_the_simulator(rig, monkeypatch, value, simulated):
    if value is not None:
        monkeypatch.setenv("HECTOR_SIM", value)
    module = importlib.import_module("Hector9000.HectorServer")
    assert (module.Hector.__name__ == "HectorSimulator") == simulated


# ------------------------------------------------------------------ remote --
class Broker:
    """Stands in for paho in HectorRemote: `server(topic, payload)` returns the messages it answers."""

    def __init__(self, server):
        self.server, self.sent = server, []

    def Client(self, client_id):
        return self

    def publish(self, topic, payload=None, qos=0, retain=False):
        self.sent.append((topic, payload))
        for answer in self.server(topic.split("Hector9000/")[1], payload) or ():
            threading.Thread(target=self.deliver, args=answer, daemon=True).start()

    def deliver(self, topic, payload, delay=0.0):
        time.sleep(delay)
        payload = payload if isinstance(payload, str) else json.dumps(payload)
        self.on_message(self, None, Msg(topic, payload.encode()))

    def connect(self, *args):
        pass

    loop_start = connect


def make_remote(monkeypatch, server):
    from Hector9000 import HectorRemote
    broker = Broker(server)
    monkeypatch.setattr(HectorRemote, "mqtt", broker)
    remote = HectorRemote.HectorRemote()
    remote.SILENCE_S = remote.ANSWER_S = remote.ABORT_WAIT_S = 0.3
    return remote, broker


def answer_start(topic, payload):
    if topic == "Hardware/drink_start":
        return [("Hardware/drink_start/return", payload)]


def test_an_abort_belongs_to_the_drink_that_was_ordered_before_it(monkeypatch):
    remote, broker = make_remote(monkeypatch, answer_start)
    broker.deliver("doseDrink", "1")
    assert remote.drink_start() and not remote.is_aborted()
    broker.deliver("abort", "1")
    assert remote.is_aborted()
    broker.deliver("doseDrink", "2")
    broker.deliver("abort", "1")                    # the UI still repeats the press for drink 1
    assert remote.drink_start() and not remote.is_aborted()

    remote.PRESS_GAP_S = 0.0                        # from here on every message is a new press
    broker.deliver("doseDrink", "3")
    broker.deliver("abort", "1")                    # pressed before the server had time for drink 3
    assert remote.drink_start() and remote.is_aborted()
    assert remote.valve_dose(1, 40)["result"] == "aborted"
    assert not [t for t, _ in broker.sent if t.endswith("valve_dose")]

    broker.on_message(broker, None, Msg("abort", b"1", retain=True))
    broker.deliver("doseDrink", "4")
    assert remote.drink_start() and not remote.is_aborted()


def test_an_abort_ends_the_wait_for_a_busy_server(monkeypatch):
    remote, broker = make_remote(monkeypatch, lambda topic, payload: None)
    remote.ANSWER_S = 5.0
    broker.deliver("doseDrink", "1")
    threading.Thread(target=broker.deliver, args=("abort", "1", 0.2), daemon=True).start()
    start = time.monotonic()
    assert remote.drink_start() and remote.is_aborted()
    assert remote.arm_isInOutPos() is None          # the server has not even begun: nothing to wait for
    assert time.monotonic() - start < 1


def test_the_abort_of_the_last_drink_does_not_end_the_wait_of_the_next(monkeypatch):
    """The controller may have the new order before HectorRemote has seen it."""
    remote, broker = make_remote(monkeypatch, lambda topic, payload: [
        ("doseDrink", "2"), ("Hardware/drink_start/return", payload, 0.1)] if topic == "Hardware/drink_start" else None)
    broker.deliver("doseDrink", "1")
    broker.deliver("abort", "1")
    assert remote.is_aborted()
    assert remote.drink_start() and not remote.is_aborted()


@pytest.mark.parametrize("topic", ["cleanMe", "dryMe", "openAllValves"])
def test_cleaning_is_not_stopped_by_the_abort_of_the_last_drink(monkeypatch, topic):
    remote, broker = make_remote(monkeypatch, answer_start)
    broker.deliver("doseDrink", "1")
    broker.deliver("abort", "1")
    broker.deliver(topic, "true")
    assert remote.drink_start() and not remote.is_aborted()


def test_the_remote_takes_only_the_answer_it_waits_for(monkeypatch):
    def server(topic, payload):
        if topic == "Hardware/valve_dose":
            seq = int(payload.split(",")[3])
            res = {"ok": True, "result": "ok", "ml": 41, "s": 1.0, "first_s": 0.5}
            return [("Hardware/valve_dose/return", dict(res, seq=seq - 1, ml=7)),
                    ("Hardware/valve_dose/progress", "nonsense", 0.02), ("Hardware/valve_dose/progress", {}, 0.03),
                    ("Hardware/valve_dose/progress", {"valve": 5, "ml": 20, "target": 40, "s": 0.5}, 0.05),
                    ("Hardware/valve_dose/return", dict(res, seq=seq), 0.1)]

    remote, _ = make_remote(monkeypatch, server)
    seen = []
    assert remote.valve_dose(4, 40, cback=lambda ml, s: seen.append(ml))["ml"] == 41 and seen == [20]


@pytest.mark.parametrize("old, result", [("1", "ok"), ("-1", "timeout")])
def test_the_remote_understands_an_old_server(monkeypatch, old, result):
    remote, _ = make_remote(monkeypatch, lambda topic, payload: [("Hardware/valve_dose/return", old)]
                            if topic == "Hardware/valve_dose" else None)
    assert remote.valve_dose(1, 40)["result"] == result


def test_a_silent_server_is_offline_and_told_to_stop(monkeypatch):
    remote, broker = make_remote(monkeypatch, lambda topic, payload: None)
    start = time.monotonic()
    assert remote.valve_dose(1, 40)["result"] == "offline"
    assert broker.sent[-1][0] == "Hector9000/abort"         # a stuck server must not pour later on
    assert remote.arm_isInOutPos() is None and remote.valve_dose(2, 40)["result"] == "offline"
    assert remote.drink_start() is False
    assert time.monotonic() - start < 1.5


def test_progress_keeps_a_long_pour_alive_and_the_abort_ends_the_wait(monkeypatch):
    def server(topic, payload):
        if topic == "Hardware/valve_dose":
            return [("Hardware/valve_dose/progress", {"valve": 2, "ml": i, "target": 40, "s": i / 10}, i / 10)
                    for i in range(1, 11)] + [("abort", "1", 0.75)]

    remote, _ = make_remote(monkeypatch, server)
    start = time.monotonic()
    res = remote.valve_dose(1, 40)                  # no return: the last progress is the amount
    assert res["result"] == "aborted" and res["ml"] >= 7
    assert 0.75 < time.monotonic() - start < 1.5


# --------------------------------------------------- maintenance: one valve --
def forward(server):
    """What the broker does: the order of the live client reaches the main client."""
    topic, payload, qos = [m for m in server.live.sent if m[0] == "pump_valve"][-1]
    assert qos == 1
    server.on_message(Client(), None, Msg("Hardware/" + topic, payload.encode()))


def pump_states(server):
    return [(d["valve"], d["state"], d.get("result")) for d in server.live.got("Hector9000/pumpValve/return")]


def test_one_valve_is_opened_and_pumped_until_the_stop(rig, server):
    server.on_live_message(server.live, None, Msg("pumpValve", b"4"))
    thread = threading.Thread(target=forward, args=(server,), daemon=True)
    thread.start()
    wait_for(lambda: rig.open)
    assert rig.pump and rig.open == {3}                 # position 4 = index 3
    assert server.live.got("Hector9000/pumpValve/return") == [{"valve": 4, "state": "on", "s": 30}]
    start = time.monotonic()
    server.on_live_message(server.live, None, Msg("abort", b"1"))
    assert_stopped(rig, start)
    thread.join(2)
    assert pump_states(server) == [(4, "on", None), (4, "off", "aborted")]
    assert {what for _, what, _ in rig.changes} == {"pump", 3}


def test_a_valve_closes_by_itself_and_the_next_one_works(rig, server, monkeypatch):
    monkeypatch.setattr(server, "PUMP_S", 0.05)
    for n in (b"1", b"12"):
        server.on_live_message(server.live, None, Msg("pumpValve", n))
        forward(server)
        assert rig.dry
    assert pump_states(server) == [(1, "on", None), (1, "off", "ok"), (12, "on", None), (12, "off", "ok")]


def watch_arm(rig, server, monkeypatch, reaches=True):
    """The arm starts inside. Every move notes whether liquid could flow meanwhile."""
    rig.arm_out, moves = False, []
    monkeypatch.setattr(server, "PUMP_DRIP_S", 0)

    def move(name, out):
        moves.append((name, rig.dry))
        rig.arm_out = out
    monkeypatch.setattr(server.hector, "arm_out", lambda: move("out", reaches))
    monkeypatch.setattr(server.hector, "arm_in", lambda: move("in", False))
    return moves


def test_the_arm_is_out_while_a_valve_is_pumped(rig, server, monkeypatch):
    monkeypatch.setattr(server, "PUMP_S", 0.05)
    moves, arm = watch_arm(rig, server, monkeypatch), []
    rig.before_write = lambda channel, opening: arm.append(rig.arm_out)
    server.on_live_message(server.live, None, Msg("pumpValve", b"4"))
    forward(server)
    assert arm == [True, True] and moves == [("out", True), ("in", True)]
    assert pump_states(server) == [(4, "on", None), (4, "off", "ok")]


def test_the_arm_goes_back_after_a_stop(rig, server, monkeypatch):
    moves = watch_arm(rig, server, monkeypatch)
    server.on_live_message(server.live, None, Msg("pumpValve", b"4"))
    thread = threading.Thread(target=forward, args=(server,), daemon=True)
    thread.start()
    wait_for(lambda: rig.open)
    server.on_live_message(server.live, None, Msg("abort", b"1"))
    thread.join(2)
    assert moves == [("out", True), ("in", True)] and pump_states(server)[-1] == (4, "off", "aborted")


def test_a_stop_while_the_arm_moves_pumps_nothing(rig, server, monkeypatch):
    moves = watch_arm(rig, server, monkeypatch)
    arm_out = server.hector.arm_out

    def stopped_on_the_way():
        server.on_live_message(server.live, None, Msg("abort", b"1"))
        arm_out()
    monkeypatch.setattr(server.hector, "arm_out", stopped_on_the_way)
    server.on_live_message(server.live, None, Msg("pumpValve", b"4"))
    forward(server)
    assert not any(on for _, _, on in rig.changes) and pump_states(server)[-1] == (4, "off", "aborted")
    assert moves == [("out", True), ("in", True)]


def test_nothing_is_pumped_when_the_arm_does_not_arrive(rig, server, monkeypatch):
    moves = watch_arm(rig, server, monkeypatch, reaches=False)
    server.on_live_message(server.live, None, Msg("pumpValve", b"4"))
    forward(server)
    assert not rig.changes and pump_states(server) == [(4, "off", "error")]
    assert moves == [("out", True), ("in", True)]


def test_the_arm_goes_back_after_an_error(rig, server, monkeypatch):
    moves = watch_arm(rig, server, monkeypatch)

    def broken(index, pump=True):
        raise OSError("i2c")
    monkeypatch.setattr(server.hector, "pour_start", broken)
    server.on_live_message(server.live, None, Msg("pumpValve", b"4"))
    forward(server)
    assert moves == [("out", True), ("in", True)] and pump_states(server)[-1] == (4, "off", "error")


def test_an_order_that_had_to_wait_does_not_start_by_surprise(rig, server, monkeypatch):
    monkeypatch.setattr(server, "PUMP_LATE_S", 0.02)
    server.on_live_message(server.live, None, Msg("pumpValve", b"4"))
    time.sleep(0.03)
    forward(server)
    assert not rig.changes and pump_states(server) == [(4, "off", "busy")]


def test_a_stop_before_the_valve_opens_counts(rig, server):
    server.on_live_message(server.live, None, Msg("pumpValve", b"4"))
    server.on_live_message(server.live, None, Msg("abort", b"1"))
    forward(server)
    assert not any(on for _, _, on in rig.changes) and pump_states(server)[-1] == (4, "off", "aborted")


def test_nonsense_and_old_orders_pump_nothing(rig, server):
    for payload in (b"0", b"13", b"-1", b"", b"4,5", b"abc", b"\xff", b"4\n"):
        server.on_live_message(server.live, None, Msg("pumpValve", payload))
    server.on_live_message(server.live, None, Msg("pumpValve", b"4", retain=True))
    assert server.live.sent == [] and not rig.changes


def test_a_broken_valve_is_reported(rig, server):
    def broken(channel, opening):
        raise OSError("i2c")
    server.on_live_message(server.live, None, Msg("pumpValve", b"4"))
    rig.before_write = broken
    with pytest.raises(SystemExit):         # it stays open: systemd starts the server again, that closes all
        forward(server)
    assert not rig.pump and pump_states(server)[-1] == (4, "off", "error")


def test_a_dead_scale_does_not_end_the_server(rig, server):
    server.hector.hx.fail = RuntimeError("scale does not answer")
    main = Client()
    server.on_message(main, None, Msg("Hardware/scale_tare", b"true"))
    server.on_message(main, None, Msg("Hardware/scale_readout", b"true"))
    assert main.sent == [("scale_readout/return", "nan", 0)]


# ----------------------------------------------------------- empty glass --
def test_the_weight_without_tare(hw):
    values = []
    hw.hx.read_average = lambda times: values.pop(0) * hw.hx.REFERENCE_UNIT
    hw.hx.REFERENCE_UNIT = 2145
    values += [812.0, 813.0]
    assert hw.scale_steady() == 812.5
    values += [812.0, 830.0]
    assert hw.scale_steady() is None


def test_the_weight_in_the_cup_is_told_after_the_check(server, monkeypatch):
    weights = [1010.0]
    monkeypatch.setattr(server.hector, "scale_steady", lambda: weights.pop(0))
    monkeypatch.setattr(server, "glass", server.GlassWatch())
    main = Client()
    server.on_message(main, None, Msg("Hardware/glass_over", b"true"))
    assert main.sent[-1][:2] == ("glass_over/return", "nan")
    server.glass.zero = 812.1           # the empty platform, seen while the machine was idle
    server.on_message(main, None, Msg("Hardware/glass_check", b"true"))
    server.on_message(main, None, Msg("Hardware/glass_over", b"true"))
    assert main.sent[-2][:2] == ("glass_check/return", "ok") and main.sent[-1][:2] == ("glass_over/return", 197.9)


def test_a_dead_scale_never_asks_for_a_glass_and_writes_no_log(server, monkeypatch, capsys):
    def dead():
        raise RuntimeError("HX711 scale does not answer")
    monkeypatch.setattr(server.hector, "scale_steady", dead, raising=False)
    monkeypatch.setattr(server, "next_look", 0.0)
    capsys.readouterr()
    server.watch_glass()
    assert capsys.readouterr().out == "" and server.next_look > time.monotonic() + 30
    main = Client()
    server.on_message(main, None, Msg("Hardware/glass_check", b"true"))
    assert main.sent[-1][:2] == ("glass_check/return", "unknown")


def test_the_scale_is_left_alone_while_something_happens(server, monkeypatch):
    looks = []
    monkeypatch.setattr(server.hector, "scale_steady", lambda: looks.append(1) or 0.0, raising=False)
    server.on_message(Client(), None, Msg("Hardware/light_off", b"true"))
    server.watch_glass()
    assert looks == []
    monkeypatch.setattr(server, "next_look", 0.0)
    server.watch_glass()
    server.watch_glass()
    assert looks == [1]


@pytest.mark.parametrize("retract, rest", [(0, 280), (1, 430)])
def test_bell_strikes_with_a_run_up(rig, hw, monkeypatch, retract, rest):
    moves = []
    monkeypatch.setattr(hw, "_set_pwm", lambda channel, on, off: moves.append((channel, off)))
    monkeypatch.setattr(sys.modules["Hector9000.HectorHardware"], "sleep", lambda s: moves.append(s))
    hw.ping(3, retract)
    bell, back = (12, 458), (12, 360)
    assert moves == [bell, .3, back, .2, bell, .2, back, .2, bell, .2, (12, rest)]


def test_a_stroke_hits_in_time_and_leaves_room_for_the_next(rig, hw, monkeypatch):
    moves = []
    monkeypatch.setattr(hw, "_set_pwm", lambda channel, on, off: moves.append(off))
    monkeypatch.setattr(sys.modules["Hector9000.HectorHardware"], "sleep", lambda s: moves.append(round(s, 2)))
    hw.strike(.35, 5)
    hw.strike(5, .21)
    hw.strike(.21, 0)
    assert moves == [.05, 458, .3, 360, 4.8, 458, .2, 407, .11, 458, .1, 280]


def test_the_bell_follows_the_film_but_never_during_work(server, monkeypatch, capsys):
    made = []
    monkeypatch.setattr(server.hector, "strike", lambda wait, following: made.append((round(wait, 1), following)), raising=False)
    monkeypatch.setattr(server.hector, "finger_rest", lambda: made.append("rest"), raising=False)
    monkeypatch.setattr(server, "STROKE_REST_S", 0.01)
    monkeypatch.setattr(server, "next_look", 0.0)

    def order(payload, **kw):
        server.on_live_message(server.live, None, Msg("bell_stroke", payload, **kw))

    before = server.last_abort
    order(b'{"in":300,"next":210}')
    assert server.stroke_tick(False) is True and made == [(.3, .21)] and server.next_look > time.monotonic()
    assert server.stroke_tick(True) is False and made[1:] == ["rest"]           # the film was skipped
    assert capsys.readouterr().out == ""
    order(b'{"in":300,"next":0}', retain=True)
    for bad in (b"", b"[]", b"3", b'{"in":-5,"next":0}', b'{"in":9000,"next":0}', b'{"in":NaN,"next":0}', b'{"in":1}'):
        order(bad)
    assert server.strokes.empty() and server.last_abort == before               # nothing of it is an abort
    made.clear()
    order(b'{"in":0,"next":300}')
    server.working.set()
    try:
        assert server.stroke_tick(False) is False and made == []
    finally:
        server.working.clear()
    order(b'{"in":0,"next":300}')
    time.sleep(server.STROKE_LATE_S + .05)
    assert server.stroke_tick(False) is False and made == []                    # too late
