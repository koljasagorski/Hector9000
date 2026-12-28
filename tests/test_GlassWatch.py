"""Is there an empty glass? Days at the bar, told as weights on the scale (grams, any zero)."""
import pytest

from Hector9000.utils.GlassWatch import GlassWatch

EMPTY = 812.0       # the platform alone, somewhere


class Bar:
    def __init__(self):
        self.watch, self.now = GlassWatch(), 0.0

    def stands(self, grams, looks=3):
        for i in range(looks):
            self.now += 2
            self.watch.see(EMPTY + grams + 0.3 * (-1) ** i, self.now)

    def order(self, grams):
        return self.watch.check(EMPTY + grams)

    def pour(self, *ml):
        for part in ml:
            self.watch.poured(part)


@pytest.fixture
def bar():
    """After the first drink of the day: Hector knows the empty platform."""
    b = Bar()
    b.stands(6)
    assert b.order(6) == "unknown"
    b.pour(40, 120)
    b.stands(165)
    b.stands(0)
    return b


def test_what_is_in_the_cup_before_the_drink(bar):
    """Ice, or the rest of something: the weight above the empty platform."""
    assert GlassWatch().over() is None
    assert bar.order(0) == "none" and bar.watch.over() == 0
    assert bar.order(190) == "ok" and bar.watch.over() == pytest.approx(190, abs=1)
    bar.watch.check(None)
    assert bar.watch.over() is None         # somebody is touching it


@pytest.mark.parametrize("cup", [5, 12, 45, 400])
def test_no_glass_and_every_glass(bar, cup):
    assert bar.order(0) == "none" and bar.order(3) == "none"
    assert bar.order(cup) == "ok"


def test_nothing_is_claimed_without_proof():
    b = Bar()
    b.stands(0, looks=500)
    assert b.order(0) == "unknown"          # nobody has put anything on it yet: like before
    b = Bar()
    b.stands(30, looks=500)                 # a glass stands there since the start
    assert b.order(30) == "unknown"


def test_the_last_drink_is_still_there(bar):
    assert bar.order(12) == "ok"
    bar.pour(40, 120)
    assert bar.order(170) == "full"         # at once
    bar.stands(170)
    assert bar.order(170) == "full" and bar.order(171) == "full"
    bar.stands(0)
    assert bar.order(0) == "none"
    assert bar.order(170) == "ok"           # a heavy glass, or a full one from elsewhere: nobody can know


def test_an_empty_glass_after_a_drink_that_nobody_saw_leaving(bar):
    assert bar.order(12) == "ok"
    bar.pour(160)
    assert bar.order(12) == "ok"            # changed within the 5 s before the first look
    bar.pour(160)
    bar.stands(172)
    bar.stands(300, looks=1)
    assert bar.order(300) == "ok"


def test_a_quick_change_is_not_taken_for_the_empty_platform():
    b = Bar()
    assert b.order(12) == "unknown"
    b.pour(160)
    b.stands(172)
    b.stands(12.5)                          # same kind of glass, the empty platform was never seen
    assert b.order(12.5) == "unknown"


def test_slow_drift_is_no_glass_and_no_loss(bar):
    for i in range(400):
        bar.stands(-0.05 * i)
    assert bar.order(-20) == "none" and bar.order(-14) == "ok"


def test_drift_since_the_start_teaches_nothing():
    b = Bar()
    for i in range(400):
        b.stands(30 - 0.05 * i)             # a glass, while the electronics warm up
    assert b.order(10) == "unknown"


def test_after_half_an_hour_without_the_empty_platform_it_is_forgotten(bar):
    bar.stands(12, looks=1000)
    assert bar.order(0) == "unknown" and bar.order(12) == "unknown"
    bar.stands(12)
    bar.stands(7)                           # syrup on the platform: this is the new "empty"
    assert bar.order(7) == "none" and bar.order(12) == "ok"


def test_go_anyway_makes_it_learn_again(bar):
    assert bar.order(3) == "none"
    bar.watch.anyway()
    assert bar.order(3) == "unknown"        # no second false alarm
    bar.pour(160)
    bar.stands(163)
    bar.stands(-5)
    assert bar.order(-5) == "none" and bar.order(3) == "ok"


def test_go_anyway_with_the_last_drink_keeps_the_empty_platform(bar):
    bar.order(12)
    bar.pour(100)
    assert bar.order(112) == "full"
    bar.watch.anyway()
    assert bar.order(112) == "ok" and bar.order(0) == "none"


def test_hands_on_the_glass(bar):
    assert bar.watch.check(None) == "unsteady"
    zero = bar.watch.zero
    for grams in (-300, 200, -80, 500):     # pressing and lifting: never the same twice
        bar.watch.see(EMPTY + grams, bar.now)
        bar.watch.see(None, bar.now)
    assert bar.watch.zero == zero and bar.order(12) == "ok"


def test_a_long_evening(bar):
    """200 drinks, 5 g cups to 400 g glasses, drift, every tenth order without a glass."""
    drift = 0
    for i in range(200):
        drift += (-1) ** (i // 40) * 0.2
        cup = (5, 9, 45, 180, 400)[i % 5]
        if i % 10 == 9:
            assert bar.order(drift) == "none", i
        bar.stands(cup + drift)
        assert bar.order(cup + drift) == "ok", i
        bar.pour(40, 60, 105)
        bar.stands(cup + 209 + drift)
        assert bar.order(cup + 209 + drift) == "full", i
        bar.stands(drift)
