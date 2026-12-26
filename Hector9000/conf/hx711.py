# flake8: noqa
import RPi.GPIO as GPIO
import time
import numpy  # sudo apt-get python-numpy


class ScaleError(Exception):
    pass


class HX711:
    # a conversion takes 0.1 s, 0.4 s after a reset; longer means that the chip or a cable is dead
    TIMEOUT = 1.0

    def __init__(self, dout, pd_sck, gain=128):
        self.PD_SCK = pd_sck
        self.DOUT = dout

        if 1:
            GPIO.setmode(GPIO.BOARD)
            GPIO.setup(self.PD_SCK, GPIO.OUT)
            GPIO.setup(self.DOUT, GPIO.IN)
        else:
            GPIO.setmode(GPIO.BCM)
            GPIO.setup(self.PD_SCK, GPIO.OUT)
            GPIO.setup(self.DOUT, GPIO.IN)

        self.GAIN = 0
        # The value returned by the hx711 that corresponds to your reference
        # unit AFTER dividing by the SCALE.
        self.REFERENCE_UNIT = 1

        self.OFFSET = 1
        self.lastVal = (0)

        self.LSByte = [2, -1, -1]
        self.MSByte = [0, 3, 1]

        self.MSBit = [0, 8, 1]
        self.LSBit = [7, -1, -1]

        self.byte_format = 'LSB'
        self.bit_format = 'MSB'

        self.byte_range_values = self.LSByte
        self.bit_range_values = self.MSBit

        self.set_gain(gain)

        time.sleep(1)

    def is_ready(self):
        return GPIO.input(self.DOUT) == 0

    def set_gain(self, gain):
        if gain is 128:
            self.GAIN = 1
        elif gain is 64:
            self.GAIN = 3
        elif gain is 32:
            self.GAIN = 2

        GPIO.output(self.PD_SCK, False)
        try:
            self.read()
        except ScaleError:
            pass    # the first real reading reports it

    def createBoolList(self, size=8):
        ret = []
        for i in range(size):
            ret.append(False)
        return ret

    def read(self):
        deadline = time.monotonic() + self.TIMEOUT
        while not self.is_ready():
            if time.monotonic() > deadline:
                raise ScaleError("HX711 scale does not answer")
            # Sleeping (not spinning) hands the GIL to the other threads here, where it does no harm.
            # If one took it while PD_SCK is high (> 60 us), the chip would power down in mid-read.
            time.sleep(0.001)

        dataBits = [
            self.createBoolList(),
            self.createBoolList(),
            self.createBoolList()]
        dataBytes = [0x0] * 4

        for j in range(
                self.byte_range_values[0],
                self.byte_range_values[1],
                self.byte_range_values[2]):
            for i in range(
                    self.bit_range_values[0],
                    self.bit_range_values[1],
                    self.bit_range_values[2]):
                GPIO.output(self.PD_SCK, True)
                dataBits[j][i] = GPIO.input(self.DOUT)
                GPIO.output(self.PD_SCK, False)
            dataBytes[j] = numpy.packbits(numpy.uint8(dataBits[j]))

        # set channel and gain factor for next reading
        for i in range(self.GAIN):
            GPIO.output(self.PD_SCK, True)
            GPIO.output(self.PD_SCK, False)

        # A living HX711 pulls DOUT high right after the last pulse. Without power, or with a loose cable,
        # DOUT stays low: that looks like an endless row of perfect zeros, and the pump would never stop.
        if not any(map(any, dataBits)) and not GPIO.input(self.DOUT):
            raise ScaleError("HX711 scale does not answer (DOUT is always low: power or cable?)")

        dataBytes[2] ^= 0x80

        return dataBytes

    def get_binary_string(self):
        binary_format = "{0:b}"
        np_arr8 = self.read_np_arr8()
        binary_string = ""
        for i in range(4):
            # binary_segment = binary_format.format(np_arr8[i])
            binary_segment = format(np_arr8[i], '#010b')
            binary_string += binary_segment + " "
        return binary_string

    def get_np_arr8_string(self):
        np_arr8 = self.read_np_arr8()
        np_arr8_string = "["
        comma = ", "
        for i in range(4):
            if i is 3:
                comma = ""
            np_arr8_string += str(np_arr8[i]) + comma
        np_arr8_string += "]"

        return np_arr8_string

    def read_np_arr8(self):
        dataBytes = self.read()
        # read() returns three one-element arrays and an int (0). numpy >= 1.24 refuses such a
        # ragged list ("inhomogeneous shape"), so flatten each item to one byte explicitly.
        np_arr8 = numpy.array([int(numpy.ravel(b)[0]) for b in dataBytes], dtype=numpy.uint8)

        return np_arr8

    def read_long(self):
        np_arr8 = self.read_np_arr8()
        self.lastVal = int(np_arr8.view('uint32')[0])

        return (self.lastVal)

    def read_average(self, times=3):
        # The median, not the mean: about 1 of 100 readings on the real machine is off by up to 1 kg (a bit
        # read wrong, or the clock pulse was too long). A mean carries that into the tare and the dose.
        return float(numpy.median([self.read_long() for _ in range(times)]))

    def get_value(self, times=3):
        return self.read_average(times) - self.OFFSET

    def get_weight(self, times=3):
        value = self.get_value(times)
        value = value / self.REFERENCE_UNIT
        return value

    def tare(self, times=15):
        # raw values, REFERENCE_UNIT plays no part here
        value = self.read_average(times)
        self.set_offset(value)
        return value

    def set_reading_format(self, byte_format="LSB", bit_format="MSB"):

        self.byte_format = byte_format
        self.bit_format = bit_format

        if byte_format == "LSB":
            self.byte_range_values = self.LSByte
        elif byte_format == "MSB":
            self.byte_range_values = self.MSByte

        if bit_format == "LSB":
            self.bit_range_values = self.LSBit
        elif bit_format == "MSB":
            self.bit_range_values = self.MSBit

    def set_offset(self, offset):
        self.OFFSET = offset

    def set_reference_unit(self, reference_unit):
        self.REFERENCE_UNIT = reference_unit

    # HX711 datasheet states that setting the PDA_CLOCK pin on high for >60 microseconds would power off the chip.
    # I used 100 microseconds, just in case.
    # I've found it is good practice to reset the hx711 if it wasn't used for
    # more than a few seconds.
    def power_down(self):
        GPIO.output(self.PD_SCK, False)
        GPIO.output(self.PD_SCK, True)
        time.sleep(0.0001)

    def power_up(self):
        GPIO.output(self.PD_SCK, False)
        time.sleep(0.0001)

    def reset(self):
        self.power_down()
        self.power_up()
