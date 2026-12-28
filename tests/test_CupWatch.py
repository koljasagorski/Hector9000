"""Was the cup moved? Whole drinks as the scale sees them: a weight every 0.6 s, grams with any zero."""
import random
from statistics import median

import pytest

from Hector9000.utils.CupWatch import CupWatch

DT = 0.6


class Drink:
    """Pours one ingredient after the other; add: what somebody does to the platform (grams)."""

    def __init__(self, step=20, cup=45.0, noise=None):
        self.watch, self.step, self.noise = CupWatch(), step, noise or (lambda: 0.0)
        self.now, self.w = 0.0, 812.0 + cup

    def look(self, start=False):
        w = self.w + self.noise()
        return self.watch.start(w, self.now, self.step) if start else self.watch.see(w, self.now, self.step)

    def pour(self, ml, flow, after=0.0, dt=DT):
        """True: stopped"""
        if self.look(start=True):
            return True
        for _ in range(int(ml / flow / dt) + 2):
            self.now += dt
            self.w += flow * dt
            if self.look():
                return True
        self.w += after
        self.now += 2
        return False


def raw(rng):
    """Median of 5 readings with noise. On the real machine 1 of 100 is off by up to 1 kg; here every tenth
    weight has two of them. (Three in one weight do stop the drink: about once in 100000 weights.)"""
    def weight():
        bad = 2 if rng.random() < 0.1 else 0
        return median([rng.uniform(-1000, 1000) for _ in range(bad)] + [rng.gauss(0, 1) for _ in range(5 - bad)])
    return weight


@pytest.mark.parametrize("step", [10, 20, 40])
@pytest.mark.parametrize("flow", [3, 12, 30, 40])
def test_five_hundred_drinks_without_a_false_alarm(step, flow):
    rng = random.Random(step * 100 + flow)
    for i in range(500):
        drink = Drink(step, noise=raw(rng))
        for ml in (40, 120, 60):
            assert not drink.pour(ml, flow, after=rng.uniform(0, 15)), i


def test_a_slow_reading_is_no_jump():
    drink = Drink()
    assert not drink.pour(200, 40, dt=2.0)


@pytest.mark.parametrize("change", [-57, -25, 60, 700])
def test_every_big_change_is_seen_at_once(change):
    for step in (10, 20):
        drink = Drink(step)
        assert not drink.pour(20, 12)
        drink.w += change + (60 if change > 0 and change < 100 else 0)
        assert drink.look(start=True)
        drink = Drink(step)
        assert not drink.pour(20, 12) and not drink.look()
        drink.w += change
        assert drink.look()


def test_lifting_it_slowly_is_seen_too():
    drink = Drink()
    assert not drink.pour(60, 12) and not drink.look()
    seen = []
    for _ in range(4):
        drink.now += DT
        drink.w -= 8
        seen.append(drink.look())
    assert seen == [False, False, True, True]


def test_after_forget_anything_may_stand_there():
    drink = Drink()
    assert not drink.pour(60, 12)
    drink.w = 0
    assert drink.look(start=True)
    drink.watch.forget()
    assert not drink.pour(60, 12)
