#!/usr/bin/env python3
# -*- coding: utf8 -*-
##
#   GlassWatch.py     Is there an empty glass on the scale?
#
#   Every dose tares the scale with the glass on it, so a readout says nothing about the glass. This
#   class gets the weight without any tare. Nobody has to calibrate it: it looks at the scale while the
#   machine is idle, and when something is taken away, what is left is the empty platform.
#
#   A false alarm keeps people from their drink, a missed glass is what happened before. So it says
#   "none" or "full" only when it has seen the proof, and "unknown" (the drink starts) in every other case.
#
#   What it cannot see: whether a glass brought by somebody has something in it already. It only
#   recognizes the last drink when that was not taken away.
#


class GlassWatch:

    THIN_G = 4          # the lightest cup; less than that above the empty platform is no glass
    STILL_G = 1.5       # two looks in a row differ by less: nobody is touching it
    DRINK_G = 50        # less in the glass is no "last drink"
    SAME_G = 15         # the last drink is still the same (a straw, a sip)
    FORGET_S = 1800     # the empty platform was not seen for so long: temperature and drops have changed it

    def __init__(self):
        self.zero = None        # weight of the empty platform, None = not known (any more)
        self.zero_at = 0.0      # when it was seen last
        self.level = None       # what was on the scale last while nobody touched it
        self._last = None       # the look before
        self.glass = None       # weight when the last drink started: that was with a glass
        self.poured_g = 0       # what went into it since
        self.drink = None       # weight of the finished drink, None = it was taken away
        self._new = False       # poured, but not looked at since
        self.answer = None

    # ------------------------------------------------------ while the machine is idle --
    def see(self, w, now):
        """w: grams without tare, None = moving."""
        if w is None:
            self._last = None
            return
        self._see_drink(w)
        still = self._last is not None and abs(w - self._last) < self.STILL_G
        self._last = w
        if not still:
            return
        taken = self.level is not None and w <= self.level - self.THIN_G
        self.level = w
        if self.zero is not None and now - self.zero_at > self.FORGET_S:
            self.zero = None
        if self.zero is not None:
            empty = w < self.zero + self.THIN_G
        else:       # below the glass of the last drink: another empty glass is no empty platform
            empty = taken and (self.glass is None or w <= self.glass - self.THIN_G)
        if empty:
            self.zero, self.zero_at = w, now        # follows the slow drift

    def _see_drink(self, w):
        if self._new:
            self._new = False
            expected = None if self.glass is None else self.glass + self.poured_g
            if (expected is not None and self.poured_g >= self.DRINK_G
                    and abs(w - expected) <= self.SAME_G + 0.15 * self.poured_g):
                self.drink = w
        elif self.drink is not None and abs(w - self.drink) > self.SAME_G:
            self.drink = None

    # ------------------------------------------------------------------- for a drink --
    def poured(self, ml):
        self.poured_g += max(0, ml or 0)
        self.drink, self._new = None, True

    def check(self, w):
        """none, full (the last drink), ok, unsteady (ask again) or unknown."""
        if w is None:
            self._last = None
            self.answer = "unsteady"
            return self.answer
        self._see_drink(w)
        if self.zero is not None and w < self.zero + self.THIN_G:
            self.answer = "none"
        elif self.drink is not None:
            self.answer = "full"
        else:
            self.answer = "ok" if self.zero is not None else "unknown"
            self._start(w)
        self._last = w
        return self.answer

    def anyway(self):
        """People say that it is fine. If we saw no glass we were wrong: learn the empty platform again."""
        if self.answer == "none":
            self.zero = None
        if self._last is not None:
            self._start(self._last)

    def _start(self, w):
        self.level = self.glass = w
        self.poured_g, self.drink, self._new = 0, None, False

    def over(self):
        """Grams on the platform at the last check(): the cup with its ice, or with what somebody left in
        it. None = not known. Too low when a cup was taken for the empty platform, never too high."""
        if self.zero is None or self._last is None:
            return None
        return max(0.0, self._last - self.zero)
