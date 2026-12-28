#!/usr/bin/env python3
# -*- coding: utf8 -*-
##
#   HectorAPI.py       API interface class for Hector9000 hardware
#
#

import abc


def debugOut(name, value):
    print("=> %s: %d" % (name, value))


def dose_result(result, ml=None, s=0.0, first_s=None):
    """What valve_dose returns.

    result: ok, timeout (nothing came for `timeout` seconds), aborted, arm (not in OUT position),
    error (scale or valve), offline (HectorRemote only: the server does not answer), jump (the weight
    jumped: somebody took, moved or touched the cup, or there is none; ml is what had arrived before).
    full: the cup is full, or the valves were open too long for one drink; nothing more may go into it.
    ml: measured by the scale, None = unknown. s: seconds the valve was open.
    first_s: seconds until the first FIRST_G grams arrived, None = nothing came.
    """
    return {"ok": result == "ok", "result": result,
            "ml": None if ml is None else max(0, int(round(ml))),
            "s": round(s, 1), "first_s": None if first_s is None else round(first_s, 1)}


FIRST_G = 3


class HectorAPI(object, metaclass=abc.ABCMeta):

    @abc.abstractmethod
    def __init__(self, cfg):
        pass

    @abc.abstractmethod
    def light_on(self):
        pass

    @abc.abstractmethod
    def light_off(self):
        pass

    @abc.abstractmethod
    def arm_out(self, cback = debugOut):
        pass

    @abc.abstractmethod
    def arm_in(self, cback = debugOut):
        pass

    @abc.abstractmethod
    def arm_isInOutPos(self):
        return False

    @abc.abstractmethod
    def scale_readout(self):
        return 0

    def scale_raw(self):
        return None

    def set_scale_ref(self, ref):
        pass

    @abc.abstractmethod
    def scale_tare(self):
        pass

    @abc.abstractmethod
    def pump_start(self):
        pass

    @abc.abstractmethod
    def pump_stop(self):
        pass

    @abc.abstractmethod
    def valve_open(self, index: int, open: int = 1):
        pass

    @abc.abstractmethod
    def valve_close(self, index: int):
        pass

    @abc.abstractmethod
    def valve_dose(
            self,
            index: int,
            amount,
            timeout: int = 30,
            cback = None,
            jump: int = 0):
        """Returns a dose_result(). cback(ml, seconds) is called about twice a second meanwhile.
        jump: stop when the weight jumps by so many grams, 0 = never (utils/CupWatch.py)."""
        return dose_result("error")

    @abc.abstractmethod
    def finger(self, pos: int = 0):
        pass

    @abc.abstractmethod
    def ping(self, num: int, retract: bool = True, cback = None):
        pass

    @abc.abstractmethod
    def cleanAndExit(self):
        pass
