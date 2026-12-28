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
    assert b.order(0) == "none"
    b.stands(6)
    assert b.order(6) == "ok"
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


def lift(b, *grams):
    return [b.order(g) for g in grams]


def test_a_cup_that_stands_there_since_the_start_must_be_lifted_once():
    for looks in (0, 500):
        b = Bar()
        b.stands(30, looks=looks)
        assert lift(b, 30, 30, 0, 0, 30) == ["none", "none", "none", "none", "ok"]
        assert b.order(0) == "none"


def test_one_strange_weight_teaches_nothing(bar):
    assert lift(bar, 12, -300, 0) == ["ok", "none", "none"]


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


def test_a_quick_change_to_a_lighter_cup_asks_and_then_goes_on(bar):
    assert bar.order(45) == "ok"
    bar.pour(160)
    bar.stands(205)
    bar.stands(12)                          # between two looks: taken for the empty platform
    assert lift(bar, 12, 0, 0, 12) == ["none", "none", "none", "ok"]


def test_syrup_on_the_platform_is_no_cup(bar):
    assert bar.order(45) == "ok"
    bar.pour(160)
    bar.stands(205)
    bar.stands(15)                          # the cup is gone, a puddle stays
    assert bar.order(15) == "none" and bar.order(60) == "ok"


def test_slow_drift_is_no_glass_and_no_loss(bar):
    for i in range(400):
        bar.stands(-0.05 * i)
    assert bar.order(-20) == "none" and bar.order(-14) == "ok"


def test_pouring_needs_a_cup(bar):
    watch = bar.watch
    assert watch.gone(EMPTY) and watch.gone(EMPTY, start=True) and not watch.gone(EMPTY + 5)
    fresh = GlassWatch()
    assert not fresh.gone(EMPTY)            # nothing known in the middle of an ingredient ...
    assert fresh.gone(EMPTY + 40, start=True)       # ... but none is started
    assert fresh.gone(EMPTY, start=True) and not fresh.gone(EMPTY + 40, start=True)


def test_after_half_an_hour_with_a_cup_it_must_be_lifted(bar):
    bar.stands(12, looks=1000)
    assert lift(bar, 12, 0, 0, 12) == ["none", "none", "none", "ok"]


def test_go_anyway_does_not_help_without_a_glass(bar):
    assert bar.order(3) == "none"
    bar.watch.anyway()
    assert bar.order(3) == "none" and bar.watch.gone(EMPTY, start=True)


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
