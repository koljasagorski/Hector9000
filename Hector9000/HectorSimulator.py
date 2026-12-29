#!/usr/bin/env python3
# -*- coding: utf8 -*-
##
#   HectorSimulator.py       API class for simulating the Hector9000 hardware (same as old HectorHardware with
#   DevEnvironment = True)
#


# imports
from __future__ import division

from time import monotonic, sleep, time
import os
import sys
import threading

from Hector9000.utils import HectorAPI as api

from Hector9000.conf import HectorConfig


# settings

# Uncomment to enable debug output:
import logging

# initialization
logging.basicConfig(level=logging.DEBUG)


def debugOut(name, value):
    print("=> %s: %d" % (name, value))


def speed_from_env():
    """HECTOR_SIM_SPEED=5: arm and dosing run five times faster (for tests)."""
    try:
        speed = float(os.environ.get("HECTOR_SIM_SPEED", 1))
    except ValueError:
        return 1.0
    return speed if 0 < speed <= 1000 else 1.0


class HectorSimulator(api.HectorAPI):

    def __init__(self, cfg=HectorConfig.config):

        print("HectorSimulator")

        self.config = cfg
        self.speed = speed_from_env()
        self._aborted = threading.Event()   # latch as in HectorHardware
        self.open_valves = []               # there: valves that do not close

        # setup servos (PCA9685)
        self.valveChannels = cfg["pca9685"]["valvechannels"]
        self.numValves = len(self.valveChannels)
        self.valvePositions = cfg["pca9685"]["valvepositions"]
        self.fingerChannel = cfg["pca9685"]["fingerchannel"]
        self.fingerPositions = cfg["pca9685"]["fingerpositions"]
        self.lightPin = cfg["pca9685"]["lightpin"]
        self.lightChannel = cfg["pca9685"]["lightpwmchannel"]
        self.lightPositions = cfg["pca9685"]["lightpositions"]

        # setup arm stepper (A4988)
        self.armEnable = cfg["a4988"]["ENABLE"]
        self.armReset = cfg["a4988"]["RESET"]
        self.armSleep = cfg["a4988"]["SLEEP"]
        self.armStep = cfg["a4988"]["STEP"]
        self.armDir = cfg["a4988"]["DIR"]
        self.armNumSteps = cfg["a4988"]["numSteps"]
        self.simulatedArmPos = self.armNumSteps / 2  # 50%
        # print("arm step %d, dir %d" % (self.armStep, self.armDir))
        self.arm = cfg["arm"]["SENSE"]

        # setup air pump (GPIO)
        self.pump = cfg["pump"]["MOTOR"]

        # setup weight
        self.weight = 0
        self.openedValveAt = 0

    def getConfig(self):
        return self.config

    def light_on(self):
        print("turn on light")
        return 1

    def light_off(self):
        print("turn off light")
        return 0

    def arm_out(self, cback=debugOut):
        armMaxSteps = int(self.armNumSteps * 1.1)
        print("move arm out")
        for i in range(armMaxSteps):
            self.simulatedArmPos += 1
            if self.arm_isInOutPos():
                print("arm is in OUT position")
                if cback:
                    cback("arm_out", 100)
                return
            sleep(.002 / self.speed)
            if cback:
                cback("arm_out", i * 100 / self.armNumSteps)
        print("arm is in OUT position (with timeout)")

    def arm_in(self, cback=debugOut):
        self.arm_out(cback)
        print("move arm in")
        for i in range(self.armNumSteps, 0, -1):
            self.simulatedArmPos -= 1
            sleep(.002 / self.speed)
            if cback and (i % 10 == 0):
                cback("arm_in", i * 100 / self.armNumSteps)
        print("arm is in IN position")

    def arm_isInOutPos(self):
        pos = (self.simulatedArmPos >= self.armNumSteps)
        # print("arm_isInOutPos: %d" % pos)
        pos = (pos != 0)
        # if pos:
        #    print("arm_isInOutPos = True")
        # else:
        #    print("arm_isInOutPos = False")
        return pos

    def scale_readout(self):
        if self.openedValveAt == 0:
            return self.weight

        return (self.weight + (time() - self.openedValveAt)) * 5

    def scale_steady(self):
        # tests: HECTOR_SIM_GLASS=<file> with the grams on the platform ("moving": none)
        try:
            with open(os.environ.get("HECTOR_SIM_GLASS") or "") as f:
                text = f.read().strip()
        except OSError:
            return None
        return None if text == "moving" else float(text or 0)

    def scale_raw(self):
        g = self.scale_steady()
        return None if g is None else 100000 + g * 1200     # as if hx711.ref were wrong

    def scale_tare(self):
        self.weight = 0
        print("scale tare")
        return self.weight

    def pump_start(self):
        print("start pump")
        return 1

    def pump_stop(self):
        print("stop pump")
        return 0

    def valve_open(self, index, openValve=1):
        if 0 > index >= len(self.valveChannels) - 1:
            return 0

        if openValve == 0:
            print("close valve no. %d" % index)
            self.weight = self.scale_readout()
        else:
            print("open valve no. %d" % index)
            self.openedValveAt = time()

        ch = self.valveChannels[index]
        pos = self.valvePositions[index][1 - openValve]

        print("ch %d, pos %d" % (ch, pos))
        return 1

    def valve_close(self, index):
        return self.valve_open(index, 0)

    def close_valves(self):
        pass

    def pour_start(self, index, pump=True):
        if self._aborted.is_set():
            return False
        if pump:
            self.pump_start()
        self.valve_open(index)
        return True

    def pour_stop(self):
        self.pump_stop()

    def pause(self, seconds):
        self._aborted.wait(seconds / self.speed)

    def abort(self):
        self._aborted.set()
        self.pour_stop()

    def clear_abort(self):
        self._aborted.clear()

    def new_cup(self):
        pass

    glass = None

    def valve_dose(self, index, amount, timeout=30, cback=None, jump=0):
        """See HectorAPI. 10 ml per second."""
        print("dose channel %d, amount %d" % (index, amount))
        if self._aborted.is_set():
            return api.dose_result("aborted", 0)
        if not self.arm_isInOutPos():
            return api.dose_result("arm", 0)
        t0 = t_progress = monotonic()
        w = self.scale_steady()
        if self.glass and w is not None and self.glass.gone(w, start=True):
            return api.dose_result("jump", 0)
        first_s, ml = None, 0
        # tests: HECTOR_SIM_EMPTY=<file>. As long as it exists, every bottle ends after 5 ml.
        if os.path.exists(os.environ.get("HECTOR_SIM_EMPTY") or "") and amount > 5:
            if self._aborted.wait(.5 / self.speed):
                return api.dose_result("aborted", 0, monotonic() - t0)
            if cback:
                cback(5, monotonic() - t0)
            return api.dose_result("timeout", 5, monotonic() - t0, 0.1)
        # tests: HECTOR_SIM_JUMP=<file>. As long as it exists, somebody takes the cup after 5 ml.
        takes = jump and amount > 5 and os.path.exists(os.environ.get("HECTOR_SIM_JUMP") or "")
        for ml in range(1, amount + 1):
            if takes and ml > 5:
                return api.dose_result("jump", 5, monotonic() - t0, first_s)
            if self._aborted.wait(.1 / self.speed):
                return api.dose_result("aborted", ml - 1, monotonic() - t0, first_s)
            now = monotonic()
            if ml == api.FIRST_G:
                first_s = now - t0
            if cback and now - t_progress >= .5:
                t_progress = now
                cback(ml, now - t0)
        if cback:
            cback(ml, monotonic() - t0)
        return api.dose_result("ok", ml, monotonic() - t0, first_s)

    def finger(self, pos=0):
        print("finger")

    def ping(self, num, retract=True, cback=None):
        print("PING! " * num)

    def strike(self, wait, following):
        sleep(max(0, wait))
        print("DING!")

    def finger_rest(self):
        pass

    def cleanAndExit(self):
        print("Cleaning...")
        print("Bye!")
        sys.exit()

    # Helper function to make setting a servo pulse width simpler.
    def set_servo_pulse(self, channel, pulse):
        pulse_length = 1000000  # 1,000,000 us per second
        pulse_length //= 60  # 60 Hz
        print('{0} µs per period'.format(pulse_length))
        pulse_length //= 4096  # 12 bits of resolution
        print('{0} µs per bit'.format(pulse_length))
        pulse *= 1000
        pulse //= pulse_length


# end class HectorHardware

#
# ## main (for testing only)
# if __name__ == "__main__":
# 	hector = HectorSimulator(config)
# 	hector.finger(0)
# 	hector.arm_in()
# 	for i in range(hector.numValves):
# 		print("close valve %d = channel %d" % (i, hector.valveChannels[i]))
# 		hector.valve_close(hector.valveChannels[i])
# 	input("Bitte Glas auf die Markierung stellen")
# 	# hector.ping(1)
# 	hector.arm_out()
# 	hector.valve_dose(1, 100)
# 	hector.valve_dose(3, 20)
# 	hector.finger(1)
# 	hector.valve_dose(11, 100)
# 	hector.arm_in()
# 	hector.ping(3)
# 	hector.finger(0)
# 	hector.cleanAndExit()
# 	print("done.")
