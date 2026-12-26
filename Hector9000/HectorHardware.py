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

    def __init__(self, cfg):

        log("initialization HectorHardware")

        self.config = cfg
        # abort() comes from another thread than everything else. The lock guards the PCA9685 (I2C)
        # and the pair "pump on, valve open"; it is never held while sleeping or reading the scale,
        # so that an abort gets it within milliseconds.
        self._lock = threading.RLock()
        self._aborted = threading.Event()   # latch: nothing is poured until clear_abort()
        self._open_valve = None
        GPIO.setmode(GPIO.BOARD)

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

        # setup air pump (GPIO)
        self.pump = cfg["pump"]["MOTOR"]
        # pump off; will be turned on with GPIO.OUT (?!?)
        GPIO.setup(self.pump, GPIO.IN)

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
            if open:
                self._open_valve = index    # before the write: it may fail half way
            self.pca.set_pwm(ch, 0, pos)
            if not open and self._open_valve == index:
                self._open_valve = None

    def valve_close(self, index):
        log("close valve")
        self.valve_open(index, open=0)

    def _pour_start(self, index, pump=True):
        """Pump on and valve open, unless an abort came first. One step for abort()."""
        with self._lock:
            if self._aborted.is_set():
                return False
            if pump:
                self.pump_start()
            self.valve_open(index)
            return True

    def _pour_stop(self, index=None):
        """Pump off, then close valve `index` (default: the one that is open). Twice does no harm."""
        self.pump_stop()            # GPIO only: needs neither the lock nor the I2C bus
        with self._lock:
            self.pump_stop()        # again: _pour_start may just have switched it on
            if index is None:
                index = self._open_valve
            if index is None:
                return
            for attempt in range(3):    # the bottle is under pressure, one I2C glitch must not keep it open
                try:
                    self.valve_close(index)
                    return
                except OSError as e:
                    error("closing valve %d failed: %s" % (index, e))
            raise OSError("valve %d does not close" % index)

    def abort(self):
        """Stop the liquid now and pour nothing until clear_abort(). For any thread, at any time."""
        self._aborted.set()
        self._pour_stop()

    def clear_abort(self):
        self._aborted.clear()

    def flush(self, index, steps, pump=True):
        """See HectorAPI. Whatever happens, the pump is off and the valve closed afterwards."""
        if not 0 <= index < len(self.valveChannels):
            error("there is no valve %d" % index)
            return False
        try:
            for opened, seconds in steps:
                if opened:
                    if not self._pour_start(index, pump):
                        return False
                else:
                    self.valve_close(index)
                if self._aborted.wait(seconds):
                    return False
            return True
        finally:
            self._pour_stop(index)

    def valve_dose(self, index, amount, timeout=30, cback=None):
        """See HectorAPI. Whatever happens, the pump is off and the valve closed afterwards."""
        log("dose channel %d, amount %d" % (index, amount))
        if self._aborted.is_set():
            return api.dose_result("aborted", 0)
        if not 0 <= index < len(self.valveChannels):
            error("there is no valve %d" % index)
            return api.dose_result("error", 0)
        if not self.arm_isInOutPos():
            return api.dose_result("arm", 0)
        result, ml, first_s, t0 = "error", 0, None, None
        try:
            self.scale_tare()
            t0 = monotonic()
            if self._pour_start(index):
                ml = None       # unknown until the first readout
                sr: float = self.scale_readout()
                # below -10 g the glass was lighter or gone when the scale was tared: count from there
                zero = sr if sr < -10 else 0
                last_over = False
                last: float = sr
                t_last = t0
                while not self._aborted.is_set():
                    sr = self.scale_readout()
                    if zero == 0 and sr < -10:
                        warning("weight abnormality: scale balanced")
                        zero = sr
                    ml = sr - zero
                    now = monotonic()
                    if first_s is None and ml >= api.FIRST_G:
                        first_s = now - t0
                    if cback:
                        cback(ml, now - t0)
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
                    self._aborted.wait(0.1)
                else:       # aborted, the valve is closed already: what has arrived in the glass?
                    ml = self.scale_readout() - zero
        except Exception as e:
            error("dosing valve %d failed: %s: %s" % (index, type(e).__name__, e))
        finally:
            self._pour_stop(index)
        if result == "error" and self._aborted.is_set():
            result = "aborted"
        log("completed reset after dosing")
        return api.dose_result(result, ml, monotonic() - t0 if t0 else 0.0, first_s)

    def _set_pwm(self, channel, on, off):
        with self._lock:
            self.pca.set_pwm(channel, on, off)

    def finger(self, pos=0):
        self._set_pwm(self.fingerChannel, 0, self.fingerPositions[pos])

    def ping(self, num, retract=True, cback=None):
        log("ping")
        self._set_pwm(self.fingerChannel, 0, self.fingerPositions[1])
        for i in range(num):
            self._set_pwm(self.fingerChannel, 0, self.fingerPositions[1])
            sleep(.15)
            self._set_pwm(self.fingerChannel, 0, self.fingerPositions[2])
            sleep(.15)
        if retract:
            self._set_pwm(self.fingerChannel, 0, self.fingerPositions[1])
        else:
            self._set_pwm(self.fingerChannel, 0, self.fingerPositions[0])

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
