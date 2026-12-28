#!/usr/bin/env python3
# -*- coding: utf8 -*-
##
#   CupWatch.py     Was the cup taken away, moved or touched while a drink is poured?
#
#   Liquid makes the weight rise slowly and never makes it fall. Everything else is somebody at the cup:
#   the weight drops, or it rises faster than any pump can pour. Gets grams without any tare, so that it
#   also sees what happens between two ingredients, where the scale is tared with whatever stands there.
#
#   A wrong reading of the scale is no reason to stop: every weight that comes in here is already the
#   median of 5 readings (HX711.read_average). Not tried on the real machine yet: how much the platform
#   shakes there. The grams can be changed in the settings of the display (Hector9000/set_cup_stop).
#


class CupWatch:

    FLOW_G_S = 40       # no bottle pours faster than this
    BELOW_G = 10        # so far below the weight at the start of an ingredient: a light, still empty cup is gone

    def __init__(self):
        self.level = None       # the last weight at which everything was fine, None = not known
        self.at = 0.0           # when that was
        self.high = None        # the highest weight of this ingredient
        self.first = None       # the weight at its start

    def forget(self):
        """A new drink, or people have put the cup right: whatever stands there now is fine."""
        self.level = None

    def start(self, w, now, step):
        """The scale was just tared for the next ingredient. True: not the cup of the last one any more.
        What still ran out of the hose may be as much as the pump gives in a second."""
        moved = self.level is not None and not -step <= w - self.level <= step + self.FLOW_G_S
        self.first = self.high = self.level = w
        self.at = now
        return moved

    def see(self, w, now, step):
        """True: a jump, up or down. step: grams that are too much at once."""
        if (w < self.high - step or w < self.first - max(self.BELOW_G, step / 2)
                or w > self.level + step + self.FLOW_G_S * (now - self.at)):
            return True
        self.level, self.at, self.high = w, now, max(self.high, w)
        return False
