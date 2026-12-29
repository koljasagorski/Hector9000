#!/usr/bin/env python3
# -*- coding: utf8 -*-
##
#   HectorHardware.py       API class for Hector9000 hardware
#


# imports
from __future__ import division

from time import monotonic, sleep
import sys
import threading

from Hector9000.utils import HectorAPI as api
from Hector9000.conf import HectorConfig
from Hector9000.utils.CupWatch import CupWatch

# hardware modules
import Adafruit_PCA9685
import RPi.GPIO as GPIO
from Hector9000.conf.hx711 import HX711, ScaleError

# settings

# Uncomment to enable debug output:
import logging

# initialization
logging.basicConfig(level=logging.CRITICAL)

VERBOSE_LEVEL = 0


def log(message):
    if VERBOSE_LEVEL == 0:
        logging.log(VERBOSE_LEVEL, "" + str(message))


def error(message):
    if VERBOSE_LEVEL < 3:
        print("Hardware ERROR: " + str(message))


def warning(message):
    if VERBOSE_LEVEL < 2:
        print("Hardware WARNING: " + str(message))


class HectorHardware(api.HectorAPI):

    # closing a valve: how long to go on when the I2C bus is disturbed, pause before the next try
    CLOSE_S, CLOSE_PAUSE_S = 1.0, 0.03
    # The scale is slow (0.5 s for one weight) and the hose runs on: the pump has to stop before the amount is
    # reached. So long after the end the scale looks once more; what was too much is the "lead" of the next time.
    SETTLE_S = 0.3
    LEAD_G = (-5, 25)           # limits of the lead: one odd weight must not spoil the next drinks
    ODD_G = 40                  # further from the amount than this: that was the cup, not the hose
    # The cup holds 400 ml to the brim and must never run over, whatever the recipe, a pause or "go on" did
    # before. Result "full": the drink ends there. What stood in the cup before the drink (ice, a rest) is not
    # known here, that is asked before the drink.
    FULL_G = 330                # most that one drink adds to what stood there at its first ingredient
    # The same without the scale, in case it shows too little: a pump that runs much longer than it did for
    # such an amount the last time stops ("timeout": people look), and no drink has the valves open longer.
    SLOW = 2.0
    SLOW_S = 5
    DRINK_S = 150

    def __init__(self, cfg):

        log("initialization HectorHardware")

        self.config = cfg
        # abort() comes from another thread than everything else. The lock guards the PCA9685 (I2C)
        # and the pair "pump on, valve open"; it is never held while sleeping or reading the scale,
        # so that an abort gets it within milliseconds.
        self._lock = threading.RLock()
        self._aborted = threading.Event()   # latch: nothing is poured until clear_abort()
        self.open_valves = []               # every valve that is not known to be closed
        self.cup = CupWatch()
        self.lead = {}                      # valve: grams that still arrive after the stop, learned
        self.flow = {}                      # valve: grams per second the last time
        self.fill_base = None               # weight (without tare) of the cup as it was before this drink
        self.filled = 0.0                   # grams of this drink that were weighed
        self.open_s = 0.0                   # so long the valves were open for this drink
        self.glass = None                   # GlassWatch of the server: without a cup nothing is poured
        GPIO.setmode(GPIO.BOARD)

        # setup air pump (GPIO)
        self.pump = cfg["pump"]["MOTOR"]
        # pump off; will be turned on with GPIO.OUT (?!?)
        # First of all: a pin outlives the process, and everything below may fail.
        GPIO.setup(self.pump, GPIO.IN)

        # setup scale (HX711)
        hx2 = cfg["hx711"]["CLK"]
        hx1 = cfg["hx711"]["DAT"]
        hxref = cfg["hx711"]["ref"]
        self.hx = HX711(hx1, hx2)
        self.hx.set_reading_format("LSB", "MSB")
        self.hx.set_reference_unit(hxref)
        self.hx.reset()
        try:
            self.hx.tare()
        except ScaleError as e:
            # arm, valves and light still work; every dose will fail with "error" until it is repaired
            error(e)

        # setup servos (PCA9685)
        self.valveChannels = self.config["pca9685"]["valvechannels"]
        self.numValves = len(self.valveChannels)
        self.valvePositions = cfg["pca9685"]["valvepositions"]
        self.fingerChannel = cfg["pca9685"]["fingerchannel"]
        self.fingerPositions = cfg["pca9685"]["fingerpositions"]
        self.fingerWindup = cfg["pca9685"]["fingerwindup"]
        self.fingerAt = self.fingerPositions[0]     # where strike() left it
        self.lightPin = cfg["pca9685"]["lightpin"]
        self.lightChannel = cfg["pca9685"]["lightpwmchannel"]
        self.lightPositions = cfg["pca9685"]["lightpositions"]
        pcafreq = cfg["pca9685"]["freq"]
        # busnum is explicit: the old Adafruit_GPIO guesses the Pi from /proc/cpuinfo ("Hardware:"),
        # which current kernels no longer print (RuntimeError: Could not determine default I2C bus)
        self.pca = Adafruit_PCA9685.PCA9685(busnum=1)
        self.pca.set_pwm_freq(pcafreq)

        # setup arm stepper (A4988)
        self.armEnable = cfg["a4988"]["ENABLE"]
        self.armReset = cfg["a4988"]["RESET"]
        self.armSleep = cfg["a4988"]["SLEEP"]
        self.armStep = cfg["a4988"]["STEP"]
        self.armDir = cfg["a4988"]["DIR"]
        self.armNumSteps = cfg["a4988"]["numSteps"]
        self.arm = cfg["arm"]["SENSE"]
        GPIO.setup(self.armEnable, GPIO.OUT)
        GPIO.output(self.armEnable, True)
        GPIO.setup(self.armReset, GPIO.OUT)
        GPIO.output(self.armReset, True)
        GPIO.setup(self.armSleep, GPIO.OUT)
        GPIO.output(self.armSleep, True)
        GPIO.setup(self.armStep, GPIO.OUT)
        GPIO.setup(self.armDir, GPIO.OUT)
        GPIO.setup(self.arm, GPIO.IN)
        GPIO.setup(self.lightPin, GPIO.OUT)

    def getConfig(self):
        return self.config

    def light_on(self):
        log("turn on light")
        GPIO.output(self.lightPin, True)

    def light_off(self):
        log("turn off light")
        GPIO.output(self.lightPin, False)

    def arm_out(self, cback=None):
        armMaxSteps = int(self.armNumSteps * 1.1)
        GPIO.output(self.armEnable, False)
        log("move arm out")
        GPIO.output(self.armDir, True)
        for i in range(armMaxSteps):
            if self.arm_isInOutPos():
                GPIO.output(self.armEnable, True)
                log("arm is in OUT position")
                if cback:
                    cback("arm_out", 100)
                return
            GPIO.output(self.armStep, False)
            sleep(.001)
            GPIO.output(self.armStep, True)
            sleep(.001)
            if cback:
                cback("arm_out", i * 100 / self.armNumSteps)
        GPIO.output(self.armEnable, True)
        log("arm is in OUT position (with timeout)")

    def arm_in(self, cback=None):
        self.arm_out(cback)
        GPIO.output(self.armEnable, False)
        log("move arm in")
        GPIO.output(self.armDir, False)
        for i in range(self.armNumSteps, 0, -1):
            GPIO.output(self.armStep, False)
            sleep(.001)
            GPIO.output(self.armStep, True)
            sleep(.001)
            if cback and (i % 10 == 0):
                cback("arm_in", i * 100 / self.armNumSteps)
        GPIO.output(self.armEnable, True)
        log("arm is in IN position")

    def arm_isInOutPos(self):
        pos = GPIO.input(self.arm)
        pos = (pos != 0)
        if pos:
            log("arm_isInOutPos = True")
        else:
            log("arm_isInOutPos = False")
        return pos

    def scale_readout(self) -> object:
        """

        :rtype: object
        """
        weight = self.hx.get_weight(5)
        return weight

    STEADY_G = 2

    def scale_steady(self):
        """Grams without any tare (only differences mean something), None while something moves."""
        a, b = (self.hx.read_average(3) / self.hx.REFERENCE_UNIT for _ in range(2))
        return (a + b) / 2 if abs(a - b) <= self.STEADY_G else None

    def scale_raw(self):
        """What the chip counts, for the calibration. None while something moves."""
        a, b = (self.hx.read_average(5) for _ in range(2))
        return (a + b) / 2 if abs(a - b) <= self.STEADY_G * abs(self.hx.REFERENCE_UNIT) else None

    def set_scale_ref(self, ref):
        """ref: counts per gram. Every weight known so far is worthless now."""
        self.hx.set_reference_unit(ref)
        self.cup.forget()
        self.lead.clear()
        self.flow.clear()

    def scale_tare(self):
        log("scale tare")
        self.hx.tare()

    def pump_start(self):
        log("start pump")
        GPIO.setup(self.pump, GPIO.OUT)

    def pump_stop(self):
        log("stop pump")
        GPIO.setup(self.pump, GPIO.IN)

    def valve_open(self, index, open=1):
        if open == 0:
            log("close valve")
        else:
            log("open valve")
        if not 0 <= index < len(self.valveChannels):
            return
        if open == 0:
            log("close valve no. %d" % index)
        else:
            log("open valve no. %d" % index)
        ch = self.valveChannels[index]
        pos = self.valvePositions[index][1 - open]
        log("ch %d, pos %d" % (ch, pos))
        with self._lock:
            if open and index not in self.open_valves:
                self.open_valves.append(index)      # before the write: it may fail half way
            self.pca.set_pwm(ch, 0, pos)
            if not open and index in self.open_valves:
                self.open_valves.remove(index)

    def valve_close(self, index):
        log("close valve")
        self.valve_open(index, open=0)

    def close_valves(self):
        """Closes every valve that may be open, the last opened one first (the bottles are under pressure).
        OSError: one stays open. It is not forgotten, the next call tries again."""
        with self._lock:
            todo = self.open_valves[::-1]
        give_up = monotonic() + self.CLOSE_S
        while todo:
            index = todo.pop(0)
            try:
                if index in self.open_valves:
                    self.valve_close(index)
            except OSError as e:
                if monotonic() > give_up:
                    raise OSError("valve %d does not close: %s" % (index, e))
                todo.append(index)
            if todo:
                sleep(self.CLOSE_PAUSE_S)

    def pour_start(self, index, pump=True):
        """Pump on and valve open, unless an abort came first (False). One step for abort().
        Call close_valves() before: the pump feeds every open valve."""
        with self._lock:
            if self._aborted.is_set():
                return False
            if pump:
                self.pump_start()
            self.valve_open(index)
            return True

    def pour_stop(self):
        """Pump off, then all valves closed. Twice does no harm."""
        self.pump_stop()            # GPIO only: needs neither the lock nor the I2C bus
        with self._lock:
            self.pump_stop()        # again: pour_start may just have switched it on
        self.close_valves()

    def abort(self):
        """Stop the liquid now and pour nothing until clear_abort(). For any thread, at any time."""
        self._aborted.set()
        self.pour_stop()

    def pause(self, seconds):
        """Sleeps, but not longer than until an abort."""
        self._aborted.wait(seconds)

    def clear_abort(self):
        self._aborted.clear()

    def new_cup(self):
        self.cup.forget()
        self.fill_base, self.filled, self.open_s = None, 0.0, 0.0

    def _room(self, w):
        """Grams that still fit into the cup. w: grams without tare, just before an ingredient. Counts what
        is in the cup, also what nobody weighed (the hose ran on, a pause). After a jump people have said
        that the cup is right: then only what was weighed is known."""
        if self.fill_base is None:
            self.fill_base = w - self.filled
        return self.FULL_G - max(self.filled, w - self.fill_base)

    @staticmethod
    def _known(learned, index, default):
        """A bottle that was not used yet gets what the others have in common."""
        others = learned.values()
        return learned.get(index, sum(others) / len(others) if others else default)

    def _lead(self, index, amount):
        return min(self._known(self.lead, index, 0), amount / 2)

    def _learn(self, index, amount, ml):
        lead = self._lead(index, amount) + (ml - amount) * (0.5 if index in self.lead else 1)
        self.lead[index] = min(max(lead, self.LEAD_G[0]), self.LEAD_G[1])

    UNSEEN_S = 1.5

    def _cup_moved(self, w, jump):
        """w: grams without tare"""
        return (bool(self.glass) and self.glass.gone(w)) or (bool(jump) and self.cup.see(w, monotonic(), jump))

    def valve_dose(self, index, amount, timeout=30, cback=None, jump=0):
        """See HectorAPI. Whatever happens, the pump is off and the valve closed afterwards."""
        log("dose channel %d, amount %d" % (index, amount))
        if self._aborted.is_set():
            return api.dose_result("aborted", 0)
        if not 0 <= index < len(self.valveChannels):
            error("there is no valve %d" % index)
            return api.dose_result("error", 0)
        if not self.arm_isInOutPos():
            return api.dose_result("arm", 0)
        result, ml, first_s, t0, full = "error", 0, None, None, False
        try:
            self.close_valves()
            self.scale_tare()
            t0 = monotonic()
            glass = self.glass
            tare_g = self.hx.OFFSET / self.hx.REFERENCE_UNIT if jump or glass else 0
            moved = bool(jump) and self.cup.start(tare_g, t0, jump)
            if glass and glass.gone(tare_g, start=True):    # also with the cup stop switched off
                warning("no cup")
                moved = True
            if not moved:
                room = self._room(self.hx.OFFSET / self.hx.REFERENCE_UNIT)
                full = room < amount
                amount = max(0, min(amount, room))
            flow = self._known(self.flow, index, 0)
            slow_s = amount * self.SLOW / flow + self.SLOW_S if flow > 0 else float("inf")
            if not moved and amount >= api.FIRST_G and self.pour_start(index):
                ml = None       # unknown until the first readout
                sr: float = self.scale_readout()
                moved = self._cup_moved(tare_g + sr, jump)
                # below -10 g the glass was lighter or gone when the scale was tared: count from there
                zero = sr if sr < -10 else 0
                last_over = False
                last: float = sr
                t_last = t0
                goal = amount - self._lead(index, amount)
                before = max(0, sr - zero), (t0 + monotonic()) / 2      # the last weight and when that was
                while not moved and not self._aborted.is_set():
                    t_read = monotonic()
                    sr = self.scale_readout()
                    if self._cup_moved(tare_g + sr, jump):
                        moved = True
                        if sr > 0 and (ml or 0) < api.FIRST_G and monotonic() - t0 > self.UNSEEN_S:
                            # A cup came while the pump was running and nothing was weighed: what ran out may
                            # be in it already. Better too little of this ingredient than twice as much.
                            ml = amount
                        break
                    if zero == 0 and sr < -10:
                        warning("weight abnormality: scale balanced")
                        zero = sr
                    ml = sr - zero
                    now = monotonic()
                    if first_s is None and ml >= api.FIRST_G:
                        first_s = now - t0
                    if cback:
                        cback(ml, now - t0)
                    # the weight is as old as the middle of the readout; until the next one is there it is too late
                    t_ml = (t_read + now) / 2
                    if ml >= api.FIRST_G:
                        flow = (ml - before[0]) / max(0.01, t_ml - before[1])
                        if before[0] >= api.FIRST_G:
                            if 0 < flow <= CupWatch.FLOW_G_S:
                                self.flow[index] = flow
                        else:           # it has just begun: a small amount is over before the second weight
                            flow = self._known(self.flow, index, flow)
                        if 0 < flow <= CupWatch.FLOW_G_S:       # else a wrong reading or the cup: wait for the next
                            left_s = t_ml + (goal - ml) / flow - monotonic()
                            if left_s < now - t_read + 0.1:
                                self._aborted.wait(max(0, left_s))
                                if not self._aborted.is_set():
                                    log("dosing complete")
                                    result, ml = "ok", amount
                                break
                    before = ml, t_ml
                    if ml > amount:
                        if last_over:
                            log("dosing complete")
                            result = "ok"
                            break
                        last_over = True
                    else:
                        last_over = False
                    log("Read scale: %d" % sr)
                    if (sr - last) > 5:
                        log("reset timeout")
                        t_last = now
                        last = sr
                    if (now - t_last) > timeout:
                        error("timeout reached")
                        result = "timeout"
                        break
                    if now - t0 > slow_s:
                        error("valve %d is open much longer than the last time: is the scale all right?" % index)
                        result = "timeout"
                        break
                    if self.open_s + now - t0 > self.DRINK_S:
                        error("the valves were open for %d s for one drink" % self.DRINK_S)
                        result, full = "ok", True
                        break
                    self._aborted.wait(0.1)
                if result == "ok":
                    self.pour_stop()
                    self._aborted.wait(self.SETTLE_S)
                    sr = self.scale_readout()
                    if abs(sr - zero - amount) <= self.ODD_G:
                        ml = sr - zero
                        self._learn(index, amount, ml)
                        if jump:        # so that the next ingredient does not take the rest for a jump
                            self.cup.see(tare_g + sr, monotonic(), jump)
                if self._aborted.is_set() and not moved and result == "error":
                    ml = self.scale_readout() - zero    # the valve is closed already: what has arrived in the glass?
            if moved:       # ml: what was there before the jump, the weight now says nothing about it
                result, ml = "jump", ml or 0
                self.cup.forget()
                self.fill_base = None
            elif full and result in ("ok", "error") and not self._aborted.is_set():
                result = "full"
        except Exception as e:
            error("dosing valve %d failed: %s: %s" % (index, type(e).__name__, e))
        finally:
            self.pour_stop()
        if result in ("error", "jump") and self._aborted.is_set():
            result = "aborted"
        log("completed reset after dosing")
        if t0:
            self.open_s += monotonic() - t0
        self.filled += max(0, ml or 0)
        return api.dose_result(result, ml, monotonic() - t0 if t0 else 0.0, first_s)

    def _set_pwm(self, channel, on, off):
        with self._lock:
            self.pca.set_pwm(channel, on, off)

    def finger(self, pos=0):
        self._set_pwm(self.fingerChannel, 0, self.fingerPositions[pos])

    def ping(self, num, retract=True, cback=None):
        # The servo always runs at full speed, there is no ramp. The run-up makes the blow hard: in one go
        # from the rest position, then from "fingerwindup". The waits are the travel times: shorter, and the
        # finger turns round before it reaches the bell.
        log("ping")
        above, bell = self.fingerPositions[1:3]
        for i in range(num):
            if i:
                self._set_pwm(self.fingerChannel, 0, self.fingerWindup)
                sleep(.2)
            self._set_pwm(self.fingerChannel, 0, bell)
            sleep(.2 if i else .3)
        if retract:
            self._set_pwm(self.fingerChannel, 0, above)
        else:
            self._set_pwm(self.fingerChannel, 0, self.fingerPositions[0])

    FINGER_STEPS_S = 490        # so fast the servo is taken to be: "fingerwindup" to the bell in 0.2 s, as in ping()

    def strike(self, wait, following):
        """One stroke that hits the bell in `wait` seconds. following: seconds from there to the next one, 0 = last.
        The run-up is as long as that time allows, so quick strokes are softer, but none is left out."""
        bell = self.fingerPositions[2]
        travel = min(.3, abs(bell - self.fingerAt) / self.FINGER_STEPS_S)
        sleep(max(0, wait - travel))
        self._set_pwm(self.fingerChannel, 0, bell)
        sleep(travel)
        back = min(bell - self.fingerWindup, int(following / 2 * self.FINGER_STEPS_S))
        self.fingerAt = bell - back if following else self.fingerPositions[0]
        self._set_pwm(self.fingerChannel, 0, self.fingerAt)

    def finger_rest(self):
        self.fingerAt = self.fingerPositions[0]
        self.finger(0)

    def cleanAndExit(self):
        log("Cleaning...")
        GPIO.cleanup()
        log("Bye!")
        sys.exit()

    # Helper function to make setting a servo pulse width simpler.
    def set_servo_pulse(self, channel, pulse):
        pulse_length = 1000000  # 1,000,000 us per second
        pulse_length //= 60  # 60 Hz
        log('{0} µs per period'.format(pulse_length))
        pulse_length //= 4096  # 12 bits of resolution
        log('{0} µs per bit'.format(pulse_length))
        pulse *= 1000
        pulse //= pulse_length
        self._set_pwm(channel, 0, pulse)


# end class HectorHardware
