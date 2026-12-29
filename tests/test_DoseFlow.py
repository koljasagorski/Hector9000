"""Drinks from the order to the end: the real HectorServer (simulated hardware) and the real
HectorController as processes, this test plays the UI. Needs an MQTT broker on localhost:1883."""
import json
import os
import signal
import subprocess
import sys
import threading
import time

import paho.mqtt.client as mqtt
import pytest

from Hector9000.conf import drinks

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SERVER = [sys.executable, os.path.join(ROOT, "Hector9000", "HectorServer.py")]
# as HectorController.py, but it notices a dead server sooner and knows a drink with 11 ingredients
CONTROLLER = [sys.executable, "-c", """
from Hector9000 import HectorController, HectorRemote
from Hector9000.conf import drinks
HectorRemote.HectorRemote.SILENCE_S = 2.0
drinks.available_drinks.append(
    {"name": "Long", "recipe": [("ingr", code, 3) for code in (2 * [c for c in drinks.available_ingredients if c])[:11]]})
HectorController.main()"""]
# cleaning takes 76 s per bottle: everything 60 times faster, also the keepalive of the blocking client
FAST_SERVER = [sys.executable, "-c", """
import time
import paho.mqtt.client as mqtt
sleep, connect = time.sleep, mqtt.Client.connect
time.sleep = lambda s: sleep(s / 60)
mqtt.Client.connect = lambda self, host, port, keepalive: connect(
    self, host, port, keepalive // 60 if self._client_id == b"HectorServer" else keepalive)
from Hector9000 import HectorServer
HectorServer.main()"""]
LONG = len(drinks.available_drinks) + 1
NUMBER, DRINK = next((i, d) for i, d in enumerate(drinks.available_drinks, 1)
                     if [s[0] for s in d["recipe"]] == ["ingr"] * 3 and d["recipe"][0][2] >= 40)
ML = [s[2] for s in DRINK["recipe"]]


class UI:
    """Knows every message in the order in which it came."""

    def __init__(self):
        self.seen, self.changed = [], threading.Condition()
        self.client = mqtt.Client()
        self.client.on_message = self._on_message
        self.client.connect("localhost")
        self.client.subscribe("Hector9000/#", qos=1)
        self.client.loop_start()

    def _on_message(self, client, userdata, msg):
        with self.changed:
            self.seen.append((msg.topic[len("Hector9000/"):], msg.payload.decode(), time.monotonic()))
            self.changed.notify_all()

    def send(self, topic, payload="1"):
        self.client.publish("Hector9000/" + topic, payload, qos=1)

    def all(self, topic):
        with self.changed:
            return [p for t, p, _ in self.seen if t == topic]

    def steps(self, *phases):
        steps = [json.loads(p) for p in self.all("event/step")]
        return [s for s in steps if s["phase"] in phases] if phases else steps

    def wait(self, condition, seconds, what):
        with self.changed:
            assert self.changed.wait_for(condition, seconds), "%s missing, got %s" % (what, self.seen[-12:])

    def order(self, number=NUMBER):
        with self.changed:
            self.seen.clear()
        self.send("doseDrink", str(number))

    def done(self, seconds=12):
        self.wait(lambda: self.all("event/dose_done"), seconds, "dose_done")
        return json.loads(self.all("event/dose_done")[0])

    def abort_like_the_ui(self):
        """Every 500 ms until "aborted" or "end". Returns the time of the first message."""
        start = time.monotonic()
        while not self.steps("aborted", "end"):
            assert time.monotonic() - start < 10
            self.send("abort")
            with self.changed:
                self.changed.wait_for(lambda: self.steps("aborted", "end"), 0.5)
        return start


@pytest.fixture(scope="module")
def hector(tmp_path_factory):
    cwd = tmp_path_factory.mktemp("hector")         # h9k.db is created in the working directory
    env = dict(os.environ, PYTHONPATH=ROOT, PYTHONUNBUFFERED="1", HECTOR_SIM="1", HECTOR_SIM_SPEED="10",
               HECTOR_SIM_EMPTY=str(cwd / "empty"), HECTOR_SIM_GLASS=str(cwd / "glass"),
               HECTOR_SIM_JUMP=str(cwd / "jump"))
    logs = {name: open(str(cwd / name), "w+") for name in ("server.log", "controller.log")}
    ui = UI()
    procs = [subprocess.Popen(cmd, cwd=str(cwd), env=env, stdout=log, stderr=subprocess.STDOUT)
             for cmd, log in zip((SERVER, CONTROLLER), logs.values())]
    ui.server, ui.controller = procs
    ui.cwd, ui.env = str(cwd), env
    ui.log = lambda name: open(str(cwd / name)).read()
    try:
        end = time.monotonic() + 25                 # the server closes all valves first
        while not (ui.all("Hardware/arm_position/return") and ui.all("get_drinks/return")):
            assert time.monotonic() < end and not any(p.poll() for p in procs), ui.log("server.log")[-2000:]
            ui.send("Hardware/arm_position")
            ui.send("get_drinks")
            time.sleep(0.2)
        yield ui
    finally:
        for p in procs:
            p.kill()
            p.wait()
        ui.client.loop_stop()
        for log in logs.values():
            log.close()


def test_a_normal_drink_live(hector):
    hector.send("abort")                # nothing is running: harmless, also for the next drink
    time.sleep(0.2)
    hector.order()
    done = hector.done()
    assert done["status"] == "ok" and done["failed"] == [] and hector.all("event/error") == []
    steps = hector.steps()
    assert [s["phase"] for s in steps] == ["arm_out"] + ["pour", "poured"] * 3 + ["arm_in", "end"]
    assert steps[-1]["status"] == "ok" and all(s["steps"] == 3 for s in steps)
    poured = hector.steps("poured")
    assert [(s["result"], s["ml"], s["poured_ml"]) for s in poured] == [("ok", ml, ml) for ml in ML]
    assert all(0 <= s["first_s"] <= s["duration_s"] for s in poured)
    assert hector.all("doseDrink/return") == [str(NUMBER)]
    percent = hector.all("doseDrink/progress")
    assert percent[0] == "0" and percent[-2:] == ["100.0", "end"] and percent.count("end") == 1
    assert [float(p) for p in percent[:-1]] == sorted(float(p) for p in percent[:-1])
    # the messages came while it happened, not all together at the end
    at = {(json.loads(p)["phase"], json.loads(p)["step"]): t for topic, p, t in hector.seen if topic == "event/step"}
    for n, ml in enumerate(ML, 1):
        assert at["poured", n] - at["pour", n] > 0.8 * ml / 100
    longest = ML.index(max(ML)) + 1
    assert [t for topic, _, t in hector.seen if topic == "Hardware/valve_dose/progress"
            and at["pour", longest] < t < at["poured", longest] - 0.3]
    hector.wait(lambda: hector.all("Hardware/ping"), 2, "the bell")
    assert hector.all("LEDStrip/drinkfinish")


def test_an_empty_bottle_waits_for_people(hector):
    """The real server and controller: pause, a stale tap, a new bottle, then an abort in the pause."""
    empty = os.path.join(hector.cwd, "empty")
    open(empty, "w").close()
    try:
        hector.send("dose_resume", "go")            # nobody waits: must not answer the next pause
        time.sleep(0.5)
        hector.order()
        hector.wait(lambda: hector.steps("refill"), 12, "refill")
        time.sleep(1)
        assert len(hector.steps("pour")) == 1 and not hector.steps("arm_in")
        assert json.loads(hector.all("event/bottles")[-1])["drinks"][str(NUMBER)]
        os.remove(empty)
        hector.send("dose_resume", "go")
        assert hector.done(20)["status"] == "ok"
        first = [s for s in hector.steps("poured") if s["step"] == 1]
        assert [s["result"] for s in first] == ["timeout", "ok"] and sum(s["poured_ml"] for s in first) == ML[0]
        assert json.loads(hector.all("event/bottles")[-1]) == {"empty": [], "locked": [], "drinks": {}}
        assert len(hector.all("event/refilled")) == 1

        open(empty, "w").close()
        hector.order()
        hector.wait(lambda: hector.steps("refill"), 12, "refill")
        hector.abort_like_the_ui()
        assert hector.done()["status"] == "aborted" and len(hector.steps("pour")) == 1
        os.remove(empty)
        hector.order()                              # the next drink clears the bottle
        assert hector.done()["status"] == "ok"
        assert json.loads(hector.all("event/bottles")[-1])["empty"] == []
        hector.wait(lambda: hector.all("Hardware/ping"), 2, "the bell")      # after "end": not into the next test
    finally:
        if os.path.exists(empty):
            os.remove(empty)


def test_a_moved_cup_waits_for_people(hector):
    """The real server and controller: stop, nothing without "go", then only the rest."""
    jump = os.path.join(hector.cwd, "jump")
    open(jump, "w").close()
    try:
        hector.order()
        hector.wait(lambda: hector.steps("cup"), 12, "cup")
        time.sleep(1.5)
        assert len(hector.steps("pour")) == 1 and not hector.steps("arm_in")
        os.remove(jump)
        hector.send("dose_resume", "go")
        assert hector.done(20)["status"] == "ok" and hector.all("event/error") == []
        first = [s for s in hector.steps("poured") if s["step"] == 1]
        assert [s["result"] for s in first] == ["jump", "ok"] and sum(s["poured_ml"] for s in first) == ML[0]
        hector.wait(lambda: hector.all("Hardware/ping"), 2, "the bell")
        open(jump, "w").close()
        hector.order()
        hector.wait(lambda: hector.steps("cup"), 12, "cup")
        hector.abort_like_the_ui()
        assert hector.done()["status"] == "aborted" and len(hector.steps("pour")) == 1
        os.remove(jump)
        hector.send("set_cup_stop", "0")
        open(jump, "w").close()
        time.sleep(1.1)
        hector.order()
        assert hector.done(20)["status"] == "ok" and not hector.steps("cup")
        hector.wait(lambda: hector.all("Hardware/ping"), 2, "the bell")
    finally:
        hector.send("set_cup_stop", "20")
        if os.path.exists(jump):
            os.remove(jump)


def test_no_drink_without_a_glass(hector):
    """The real server learns the empty platform by itself, while the display keeps quiet."""
    path = os.path.join(hector.cwd, "glass")

    def stands(grams, seconds=0):
        with open(path + ".new", "w") as f:
            f.write(str(grams))
        os.replace(path + ".new", path)
        time.sleep(seconds)

    try:
        stands(0, 11)                               # it looks only when nothing has happened for 5 s
        stands(20)
        hector.order()
        assert hector.done()["status"] == "ok" and not hector.steps("glass")
        hector.wait(lambda: hector.all("Hardware/ping"), 2, "the bell")
        stands(20 + sum(ML), 1)
        before = hector.log("server.log")
        time.sleep(9)                               # it looks only when nothing has happened for 5 s
        stands(0, 5)
        assert hector.log("server.log") == before   # hector-update takes any line for work
        hector.order()
        hector.wait(lambda: hector.steps("glass"), 5, "the question for a glass")
        time.sleep(2)
        assert not hector.steps("pour") and not hector.all("Hardware/arm_out")
        assert {s["glass"] for s in hector.steps("glass")} == {"none"}
        stands(20)
        assert hector.done(20)["status"] == "ok"

        stands(20 + sum(ML))                        # nobody took the drink away
        time.sleep(1.1)
        hector.order()
        hector.wait(lambda: hector.steps("glass"), 5, "the last drink")
        assert hector.steps("glass")[0]["glass"] == "full"
        hector.abort_like_the_ui()
        assert hector.done()["status"] == "aborted" and not hector.steps("pour")

        stands(0)
        time.sleep(1.1)
        hector.order()
        hector.wait(lambda: hector.steps("glass"), 5, "the question for a glass")
        for _ in range(3):
            hector.send("dose_resume", "go")        # nobody can say that a missing glass is fine
            time.sleep(1.2)
        assert not hector.steps("pour")
        stands(20)
        assert hector.done(20)["status"] == "ok"
        hector.wait(lambda: hector.all("Hardware/ping"), 2, "the bell")
    finally:
        if os.path.exists(path):
            os.remove(path)


def test_abort_in_the_middle_of_an_ingredient_then_the_next_drink_works(hector):
    longest = ML.index(max(ML)) + 1
    hector.order()
    hector.wait(lambda: len(hector.steps("pour")) == longest, 10, "the longest ingredient")
    hector.wait(lambda: json.loads(hector.all("Hardware/valve_dose/progress")[-1])["target"] == max(ML), 5, "progress")
    pressed = hector.abort_like_the_ui()
    returned = [t for topic, p, t in hector.seen if topic == "Hardware/valve_dose/return" and "aborted" in p]
    assert len(returned) == 1 and returned[0] - pressed < 0.3
    done = hector.done()
    assert done["status"] == "aborted" and hector.all("event/error") == []
    steps = hector.steps()
    assert [s["phase"] for s in steps[-4:]] == ["poured", "aborted", "arm_in", "end"]
    assert steps[-1]["status"] == "aborted" and len(hector.steps("pour")) == longest
    assert steps[-4]["result"] == "aborted" and 0 < steps[-4]["poured_ml"] < max(ML)
    assert hector.all("doseDrink/progress")[-1] == "end"
    assert hector.all("Hardware/arm_in") and hector.all("Hardware/light_off")
    assert not hector.all("Hardware/ping") and not hector.all("LEDStrip/drinkfinish")

    hector.order()
    hector.send("abort")                # sent before the UI saw the "end": belongs to the last drink ...
    time.sleep(0.4)
    hector.send("abort")
    assert hector.done()["status"] == "ok"


def test_abort_between_two_ingredients(hector):
    time.sleep(1.1)
    hector.order()
    hector.wait(lambda: hector.steps("poured"), 10, "the first ingredient")
    hector.send("abort")                # only once
    assert hector.done()["status"] == "aborted"
    poured = hector.steps("poured")
    # the abort arrived before the second one or in its first moments
    assert poured[0]["result"] == "ok" and [s["result"] for s in poured[1:]] in ([], ["aborted"])
    assert [s["phase"] for s in hector.steps()[-3:]] == ["aborted", "arm_in", "end"]


def test_abort_in_the_moment_of_the_order_is_not_lost(hector):
    time.sleep(1.1)                     # a new press, not a repeat of the last one
    hector.order()
    hector.send("abort")                # only once, before the drink has started
    assert hector.done()["status"] == "aborted"
    assert hector.steps("pour") == [] and not hector.all("Hardware/valve_dose")


def test_the_live_status_does_not_stall_in_a_long_drink(hector):
    """The controller reads no confirmations meanwhile; paho holds back everything from the 21st on."""
    time.sleep(1.1)
    hector.order(LONG)
    assert hector.done()["status"] == "ok" and len(hector.steps("poured")) == 11
    at = [t for topic, _, t in hector.seen if topic == "event/step"]
    assert at[-2] - at[-3] > 0.9        # the last drops: one second between the last "poured" and "arm_in"


def test_positions_and_bell(hector):
    hector.seen.clear()
    hector.send("get_positions")
    hector.send("ring", "manual")
    hector.wait(lambda: hector.all("get_positions/return") and hector.all("Hardware/ping"), 3, "answer")
    positions = json.loads(hector.all("get_positions/return")[0])["positions"]
    connected = [(n, c) for n, c in enumerate(drinks.available_ingredients, 1) if c]
    assert [(p["position"], p["code"]) for p in positions] == connected and len(connected) == 10
    assert [(p["name"], p["alcohol"]) for p in positions] == [
        tuple(drinks.ingredients[c]) for _, c in connected]


def test_rings_that_pile_up_become_one(hector):
    time.sleep(1.1)             # the bell of the test before
    before = hector.log("server.log").count("ping 3 times")
    hector.seen.clear()
    for _ in range(5):
        hector.send("ring", "manual")
    hector.send("Hardware/arm_position")        # answered behind all of them
    hector.wait(lambda: len(hector.all("Hardware/ping")) == 5 and hector.all("Hardware/arm_position/return"), 8, "answer")
    hector.wait(lambda: hector.log("server.log").count("skipped a ping") >= 4, 8, "the skipped ones")
    assert hector.log("server.log").count("ping 3 times") == before + 1


def test_the_logs_do_not_grow_with_the_progress(hector):
    for name in ("server.log", "controller.log"):
        assert "progress" not in hector.log(name) and "Traceback" not in hector.log(name), name


def test_a_server_that_dies_does_not_hang_the_controller(hector):       # no server afterwards
    hector.order()
    hector.wait(lambda: hector.all("Hardware/valve_dose/progress"), 10, "progress")
    hector.server.send_signal(signal.SIGKILL)
    killed = time.monotonic()
    assert hector.done(6)["status"] == "failed" and time.monotonic() - killed < 4
    assert [s["phase"] for s in hector.steps()[-3:]] == ["poured", "arm_in", "end"]
    assert hector.steps("poured")[-1]["result"] == "offline"
    hector.wait(lambda: hector.all("event/service"), 5, "out of order")     # nobody can pour any more
    service = json.loads(hector.all("event/service")[-1])
    assert service["state"] == "locked" and "antwortet nicht" in service["fault"]["reason"]
    errors = [json.loads(p) for p in hector.all("event/error")]
    assert len(errors) == 1 and "antwortet nicht" in errors[0]["message"] and errors[0]["level"] == "critical"
    hector.order()
    hector.wait(lambda: hector.steps("end"), 5, "refused")
    assert hector.steps()[0]["status"] == "aborted" and not hector.all("event/dose_done")
    hector.send("set_service", "open")
    hector.wait(lambda: hector.all("event/service"), 3, "open again")
    assert json.loads(hector.all("event/service")[-1]).get("fault") is None
    hector.send("get_drinks")
    hector.wait(lambda: hector.all("get_drinks/return"), 3, "the controller")


def test_cleaning_loses_no_bottle_and_an_abort_ends_it(hector):         # after the test above: its own server
    with open(os.path.join(hector.cwd, "fast.log"), "w+") as log:
        server = subprocess.Popen(FAST_SERVER, cwd=hector.cwd, env=dict(hector.env, HECTOR_SIM_SPEED="60"),
                                  stdout=log, stderr=subprocess.STDOUT)
        try:
            hector.seen.clear()
            end = time.monotonic() + 15
            while not hector.all("Hardware/arm_position/return"):
                assert time.monotonic() < end and server.poll() is None, hector.log("fast.log")[-2000:]
                hector.send("Hardware/arm_position")
                time.sleep(0.2)
            hector.send("cleanMe")
            end = time.monotonic() + 12
            while "cleaning pump 4" not in hector.log("fast.log"):      # with keepalive 60 it ended after pump 1
                assert time.monotonic() < end, hector.log("fast.log")[-2000:]
                time.sleep(0.05)
            hector.send("abort")
            hector.order()                  # its drink_start clears the abort, but only behind the other bottles
            assert hector.done()["status"] == "ok"
            lines = hector.log("fast.log").splitlines()
            assert lines.count("Server: Connected to Server") == 1
            assert lines.count("Server: skipped after an abort") == 7
            rest = lines[lines.index("cleaning pump 5"):]
            assert "start pump" not in rest and "open valve no. 5" not in rest
        finally:
            server.terminate()
            assert server.wait(5) == 0
