import json
import threading
import time

from Hector9000.utils import HectorAPI as api
from Hector9000.conf import mqttTopics
from Hector9000.utils.LEDStripAPI import LEDStripAPI
import paho.mqtt.client as mqtt


class HectorRemote(api.HectorAPI, LEDStripAPI):
    """The hardware for the controller, which is single threaded and sits in one call for a whole
    drink. The MQTT client here has its own thread; the calls below wait for it on a condition.

    Which drink does an abort belong to? The broker hands orders (doseDrink), aborts and the server's
    answer to drink_start to this client in one order, so on_message can tell:
      - Pressed after the order: it counts, even if the drink has not started yet (nothing gets lost
        while the server is still busy with the arm or the bell of the drink before).
      - The UI repeats the message every 500 ms, so messages at most PRESS_GAP_S apart are one press.
        A press older than the order belongs to the drink before and is forgotten at the start.
      - Once the drink has started every abort counts, even a late repeat: rather a drink too few
        than liquid that does not stop. So the controller starts a drink no sooner than one second
        after the "end" of the last one; the UI has seen that "end" by then and stopped repeating.
    """

    PRESS_GAP_S = 1.0
    ANSWER_S = 15.0     # drink_start, arm: the server may still finish the arm and bell of the last drink
    SILENCE_S = 8.0     # dosing: tare and first readout take 2 s, then progress comes twice a second
    ABORT_WAIT_S = 3.0  # after an abort: the server finishes one readout (0.5 s) or the tare (1.5 s)

    def on_message(self, client, userdata, msg):
        topic = msg.topic.replace(self.MainTopic, "")
        payload = msg.payload.decode("utf-8", "replace")
        if not topic.endswith("/progress"):     # twice a second: not into the log (SD card)
            print("REMOTE: on_message: " + msg.topic + ", " + payload)
        if msg.retain:
            return
        try:
            with self._changed:
                self._handle(topic, payload, time.monotonic())
                self._changed.notify_all()
        except Exception as e:      # must not end the thread
            print("REMOTE WARNING: ignored %s: %r" % (msg.topic, e))

    def _handle(self, topic, payload, now):
        if topic in self.OrderTopics:
            self._ordered = now
        elif topic == self.AbortTopic:
            if now - self._last_abort > self.PRESS_GAP_S:
                self._pressed = now
            self._last_abort = now
            self._aborted = True
        elif topic == self.ResumeTopic:
            self._resume = payload
        elif topic == "drink_start/return":
            if payload == self._drink:
                self._started = payload
                self._aborted = self._pressed > self._ordered
        elif topic == "valve_dose/progress":
            data = json.loads(payload)
            self._progress = (data["valve"], data["ml"], data["s"])
        elif topic == "valve_dose/return":
            data = json.loads(payload)
            if not isinstance(data, dict):      # 1 / -1 of an old server
                self._dose = api.dose_result("ok" if data == 1 else "timeout")
            elif data.get("seq") == self._seq:
                self._dose = data
        elif topic in ("scale_readout/return", "scale_raw/return", "glass_over/return", "arm_position/return"):
            self._answers[topic] = float(payload)
        elif topic == "glass_check/return":
            self._answers[topic] = payload
        else:
            print("REMOTE WARNING: Unknown topic in HectorRemote")

    def on_connect(self, client, userdata, flags, rc):
        # all with QoS 1: the broker keeps the order only among messages of the same QoS
        self.client.subscribe([(topic, 1) for topic in (
            *self.OrderTopics, self.AbortTopic, self.ResumeTopic,
            self.MainTopic + "drink_start/return",
            self.MainTopic + "valve_dose/progress", self.MainTopic + "valve_dose/return",
            self.MainTopic + "scale_readout/return", self.MainTopic + "scale_raw/return", self.MainTopic + "glass_check/return",
            self.MainTopic + "glass_over/return", self.MainTopic + "arm_position/return")])

    def __init__(self):
        self.client = mqtt.Client(client_id="HectorRemote")
        self.LEDTopic = "Hector9000/LEDStrip/"
        self.client.on_message = self.on_message
        self.client.on_connect = self.on_connect
        self.MainTopic = "Hector9000/Hardware/"
        self.OrderTopics = ["Hector9000/" + topic for topic in (    # whatever begins with drink_start()
            mqttTopics.APITopics.doseDrink, mqttTopics.APITopics.cleanMe,
            mqttTopics.APITopics.dryMe, mqttTopics.APITopics.openAllValves)]
        self.AbortTopic = "Hector9000/" + mqttTopics.APITopics.abort
        self.ResumeTopic = "Hector9000/" + mqttTopics.APITopics.dose_resume
        self.mqttip = "localhost"
        self.mqttport = 1883
        self._changed = threading.Condition()   # guards everything below
        self._ordered = self._pressed = self._last_abort = float("-inf")
        self._aborted = False
        self._drink = self._started = None
        self._seq = int(time.time())    # not the same numbers again after a restart
        self._dose = self._progress = self._resume = None
        self._answers = {}
        self._offline = False                   # the server fell silent; drink_start tries again
        self.client.connect(self.mqttip, self.mqttport, 60)
        self.client.loop_start()

    def pub_with_subtopic(self, topic, message="true", qos=0):
        self.client.publish(self.MainTopic + topic, message, qos=qos)

    def _ask(self, topic):
        """The answer comes when the server has done everything sent before; None = no answer."""
        with self._changed:
            self._answers.pop(topic + "/return", None)
            if self._offline:
                return None
            self.pub_with_subtopic(topic)
            self._offline = not self._changed.wait_for(
                lambda: topic + "/return" in self._answers, self.ANSWER_S)
            return self._answers.get(topic + "/return")

    def drink_start(self):
        """A new drink (or cleaning): clears the abort of the last one. False = the server does not
        answer. An abort ends the wait, see is_aborted()."""
        # Only one from now on: the order itself may reach on_message a moment later than the caller,
        # until then _pressed > _ordered can still be the abort of the last drink.
        start = time.monotonic()
        with self._changed:
            self._drink = str(time.time_ns())
            self.pub_with_subtopic(mqttTopics.HardwareTopics.drink_start, self._drink, qos=1)
            self._changed.wait_for(
                lambda: self._started == self._drink or (self._pressed > self._ordered and self._last_abort >= start),
                self.ANSWER_S)
            self._offline = self._started != self._drink
            return not self._offline or self._pressed > self._ordered

    def is_aborted(self):
        with self._changed:
            return self._aborted

    def wait_refill(self, seconds, first=False):
        """The answer of the people while the drink waits (bottle, glass, cup): "go", "skip", "aborted", None = none yet.
        first: forget what was pressed before (a second tap on the button of the last pause)."""
        with self._changed:
            if first:
                self._resume = None
            self._changed.wait_for(lambda: self._aborted or self._resume in ("go", "skip"), seconds)
            answer, self._resume = self._resume, None
            return "aborted" if self._aborted else answer if answer in ("go", "skip") else None

    def glass_check(self):
        """See GlassWatch.check(). None = the server does not answer."""
        return self._ask(mqttTopics.HardwareTopics.glass_check)

    def glass_anyway(self):
        self.pub_with_subtopic(mqttTopics.HardwareTopics.glass_anyway)

    def glass_over(self):
        """Grams on the platform at the last glass_check(). None: not known, or the server does not answer."""
        over = self._ask(mqttTopics.HardwareTopics.glass_over)
        return over if over is not None and over == over else None

    def light_on(self):
        self.pub_with_subtopic(mqttTopics.HardwareTopics.light_on)

    def light_off(self):
        self.pub_with_subtopic(mqttTopics.HardwareTopics.light_off)

    def arm_out(self, cback=None):
        self.pub_with_subtopic(mqttTopics.HardwareTopics.arm_out)

    def arm_in(self, cback=None):
        self.pub_with_subtopic(mqttTopics.HardwareTopics.arm_in)

    def arm_isInOutPos(self):
        pos = self._ask(mqttTopics.HardwareTopics.arm_position)
        return None if pos is None else bool(pos)

    def scale_readout(self):
        return self._ask(mqttTopics.HardwareTopics.scale_readout)

    def scale_raw(self):
        """nan: moving or dead, None: the server does not answer."""
        return self._ask(mqttTopics.HardwareTopics.scale_raw)

    def set_scale_ref(self, ref):
        # retained: a server that starts later gets it as well
        self.client.publish(self.MainTopic + mqttTopics.HardwareTopics.scale_ref, "%.2f" % ref, qos=1, retain=True)

    def scale_tare(self):
        self.pub_with_subtopic(mqttTopics.HardwareTopics.scale_tare)

    def pump_start(self):
        self.pub_with_subtopic(mqttTopics.HardwareTopics.pump_start)

    def pump_stop(self):
        self.pub_with_subtopic(mqttTopics.HardwareTopics.pump_stop)

    def valve_open(self, index, open=1):
        self.pub_with_subtopic(mqttTopics.HardwareTopics.valve_open)

    def valve_close(self, index):
        self.pub_with_subtopic(mqttTopics.HardwareTopics.valve_close)

    def valve_dose(self, index, amount, timeout=30, cback=None, jump=0):
        """See HectorAPI. Never waits forever: "offline" when the server falls silent."""
        with self._changed:
            if self._aborted or self._offline:
                return api.dose_result("aborted" if self._aborted else "offline", 0)
            self._seq += 1
            self._dose = self._progress = None
            self.pub_with_subtopic(mqttTopics.HardwareTopics.valve_dose,
                                   "%d,%d,%d,%d,%d" % (index, amount, timeout, self._seq, jump))
        ml, seconds, aborting = None, 0.0, False
        give_up = time.monotonic() + self.SILENCE_S
        while True:
            with self._changed:
                self._changed.wait_for(lambda: self._dose or self._progress or self._aborted != aborting,
                                       max(0.0, give_up - time.monotonic()))
                dose, progress, self._progress = self._dose, self._progress, None
                if self._aborted and not aborting:
                    aborting, give_up = True, time.monotonic() + self.ABORT_WAIT_S
            if dose:
                return dose
            if progress and progress[0] == index + 1:
                ml, seconds = progress[1:]
                if not aborting:
                    give_up = time.monotonic() + self.SILENCE_S
                    if cback:
                        cback(ml, seconds)
            if time.monotonic() >= give_up:
                break
        if aborting:
            return api.dose_result("aborted", ml, seconds)
        # Perhaps it is only stuck: then neither this dose nor a queued one may run on unattended.
        self._offline = True
        self.client.publish(self.AbortTopic, "offline", qos=1)
        return api.dose_result("offline", ml, seconds)

    def finger(self, pos=0):
        self.pub_with_subtopic(mqttTopics.HardwareTopics.finger)

    def ping(self, num, retract=True, cback=None):
        self.pub_with_subtopic(mqttTopics.HardwareTopics.ping, "3")

    def cleanAndExit(self):
        self.pub_with_subtopic(mqttTopics.HardwareTopics.clean_and_exit)

    def clean(self, valve):
        self.pub_with_subtopic(mqttTopics.HardwareTopics.cleanMe, valve)

    def dry(self, valve):
        self.pub_with_subtopic(mqttTopics.HardwareTopics.dryMe, valve)

    def all_valve_open(self):
        self.pub_with_subtopic(mqttTopics.HardwareTopics.all_valve_open)

    def all_valve_close(self):
        self.pub_with_subtopic(mqttTopics.HardwareTopics.all_valve_close)

    def ledstripmessage(self, topic, color, type):
        message = str(color[0]) + "," + str(color[1]) + \
            "," + str(color[2]) + "," + str(type)
        self.client.publish(self.LEDTopic + topic, message)

    def standart(self, color=(80, 80, 30), type=0):
        self.ledstripmessage("standart", color, type)

    def dosedrink(self, color=(20, 20, 255), type=0):
        self.ledstripmessage("dosedrink", color, type)

    def drinkfinish(
            self,
            color: object = (
                80,
                80,
                30),
            type: object = 0) -> object:
        self.client.publish(self.LEDTopic + "drinkfinish", "true")

    def standby(self, color=(80, 80, 30), type=0):
        self.ledstripmessage("standby", color, type)
