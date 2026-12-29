import json
import time

import pytest

from Hector9000 import HectorController as HC
from Hector9000.conf import drinks
from Hector9000.utils import Events
from Hector9000.utils.HectorAPI import dose_result


class FakeClient:
    def __init__(self):
        self.sent = []
        self._flip = False

    def publish(self, topic, payload=None, qos=0, retain=False):
        self.sent.append((topic, payload, retain))

    def want_write(self):
        # the controller spins on this (`while not want_write()` / `while want_write()`),
        # so it must flip instead of answering the same every time
        self._flip = not self._flip
        return self._flip

    def loop_write(self):
        pass

    def events(self, topic):
        return [json.loads(p) for t, p, _ in self.sent if t == topic]


class FakeHector:
    def __init__(self, results=(), fail_on=None, server=True, abort_after=None, answers=()):
        self.results = list(results)
        self.fail_on = fail_on
        self.server = server
        self.abort_after = abort_after    # the button is pressed after so many ingredients
        self.dosed = []
        self.amounts = []
        self.answers = list(answers)      # of the people, when a bottle is empty
        self.waits = []
        self.calls = []

    def drink_start(self):
        self.calls.append("drink_start")
        return self.server

    def is_aborted(self):
        return self.abort_after is not None and len(self.dosed) >= self.abort_after

    def valve_dose(self, index, amount, cback, jump):
        self.jump = jump
        if self.fail_on == "dose":
            raise RuntimeError("scale exploded")
        self.dosed.append(index)
        self.amounts.append(amount)
        cback(amount / 2, 1.0)
        result = self.results.pop(0) if self.results else "ok"
        return dose_result(result, amount if result == "ok" else 7, 2.0, 0.8)

    def wait_refill(self, seconds, first=False):
        self.waits.append(first)
        return self.answers.pop(0) if self.answers else None

    def __getattr__(self, name):          # light_on, arm_out, ping, ...
        def call(*a, **k):
            self.calls.append(name)
            if self.fail_on == name:
                raise RuntimeError(name + " failed")
        return call


class FakeDB:
    def get_Setting(self, name):
        return "400"

    def save_Setting(self, name, value):
        pass


class Msg:
    def __init__(self, topic, payload):
        self.topic = topic
        self.payload = payload
        self.retain = False


@pytest.fixture
def controller(monkeypatch):
    monkeypatch.setattr(time, "sleep", lambda s: None)
    c = HC.HectorController.__new__(HC.HectorController)
    c.client = FakeClient()
    c.db = FakeDB()
    c.TopicPrefix = "Hector9000/"
    c.LED = False
    c.hector = FakeHector()
    return c


def test_successful_dose_publishes_start_and_done(controller):
    controller.on_message(None, None, Msg("Hector9000/doseDrink", b"1"))
    start = controller.client.events(Events.TOPIC_DOSE)
    done = controller.client.events(Events.TOPIC_DOSE_DONE)
    assert len(start) == 1 and len(done) == 1
    assert start[0]["drink_id"] == 1 and start[0]["drink"] == "Kyjiw Mule"
    ing = start[0]["ingredients"][0]
    assert ing["code"] == "vodka" and ing["ml"] == 46 and ing["alcohol"] is True
    assert done[0]["status"] == "ok" and done[0]["failed"] == []
    assert controller.client.events(Events.TOPIC_ERROR) == []


def test_failed_ingredient_is_partial_and_reports_an_error(controller):
    controller.hector = FakeHector(results=["timeout"])
    controller.on_message(None, None, Msg("Hector9000/doseDrink", DRINK))
    done = controller.client.events(Events.TOPIC_DOSE_DONE)[0]
    assert done["status"] == "partial" and done["failed"] == CODES[:1]
    errors = controller.client.events(Events.TOPIC_ERROR)
    assert len(errors) == 1 and errors[0]["source"] == "dosing"
    assert "Flasche" in errors[0]["message"]
    assert "ping" in controller.hector.calls


def test_a_drink_without_any_ingredient_failed_and_is_not_celebrated(controller):
    controller.LED = True
    controller.hector = FakeHector(results=["timeout", "arm", "timeout"])
    controller.on_message(None, None, Msg("Hector9000/doseDrink", DRINK))
    done = controller.client.events(Events.TOPIC_DOSE_DONE)[0]
    assert done["status"] == "failed" and done["failed"] == CODES
    assert not {"ping", "drinkfinish"} & set(controller.hector.calls)


# --------------------------------------------------------------- live status --
NUMBER, DRINK_DEF = next((i, d) for i, d in enumerate(drinks.available_drinks, 1)
                         if [s[0] for s in d["recipe"]] == ["ingr"] * 3)
DRINK = str(NUMBER).encode()
CODES = [s[1] for s in DRINK_DEF["recipe"]]


def order(controller, hector):
    controller.hector = hector
    controller.on_message(None, None, Msg("Hector9000/doseDrink", DRINK))
    return controller.client.events(Events.TOPIC_STEP)


def ended(controller, status):
    """Whatever happened: arm in, light off, "end" for the old UI, one dose_done."""
    sent = [t for t, _, _ in controller.client.sent]
    assert [p for t, p, _ in controller.client.sent if t == "Hector9000/doseDrink/progress"][-1] == "end"
    # only "out of order" and what went wrong may come after it
    assert not set(sent[sent.index(Events.TOPIC_DOSE_DONE) + 1:]) - {Events.TOPIC_SERVICE, Events.TOPIC_ERROR}
    assert sent.count(Events.TOPIC_DOSE_DONE) == 1
    assert controller.client.events(Events.TOPIC_DOSE_DONE)[0]["status"] == status
    assert controller.hector.calls.count("arm_in") == controller.hector.calls.count("light_off") == 1
    return controller.client.events(Events.TOPIC_STEP)[-1]["status"] == status


def test_the_steps_of_a_drink(controller):
    steps = order(controller, FakeHector())
    assert [(s["phase"], s["step"]) for s in steps] == [
        ("arm_out", 0), ("pour", 1), ("poured", 1), ("pour", 2), ("poured", 2), ("pour", 3), ("poured", 3),
        ("arm_in", 0), ("end", 0)]
    assert all(s["steps"] == 3 and s["drink_id"] == NUMBER and s["drink"] == DRINK_DEF["name"] and s["ts"]
               for s in steps)
    pour, poured = steps[1:3]
    code = CODES[0]
    assert (pour["code"], pour["name"]) == (code, drinks.ingredients[code][0])
    assert pour["valve"] == drinks.available_ingredients.index(code) + 1 == controller.hector.dosed[0] + 1
    assert pour["ml"] == DRINK_DEF["recipe"][0][2] and "poured_ml" not in pour and "code" not in steps[0]
    assert (poured["poured_ml"], poured["duration_s"], poured["first_s"], poured["result"]) == (
        pour["ml"], 2.0, 0.8, "ok")
    assert ended(controller, "ok") and controller.hector.calls[-1] == "ping"
    progress = [p for t, p, _ in controller.client.sent if t == "Hector9000/doseDrink/progress"]
    assert progress == [0, 16.7, 33.3, 50.0, 66.7, 83.3, 100.0, "end"]


@pytest.mark.parametrize("hector, phases", [
    (FakeHector(results=["ok", "aborted"]), ["pour", "poured"] * 2),       # in the middle of an ingredient
    (FakeHector(abort_after=1), ["pour", "poured"]),                       # between two
    (FakeHector(abort_after=0), []),                                       # before the first
    (FakeHector(abort_after=3), ["pour", "poured"] * 3),                   # during the last drops
])
def test_an_abort_ends_the_drink_without_party_and_bell(controller, hector, phases):
    controller.LED = True
    steps = order(controller, hector)
    assert [s["phase"] for s in steps] == ["arm_out"] + phases + ["aborted", "arm_in", "end"]
    assert ended(controller, "aborted") and controller.client.events(Events.TOPIC_ERROR) == []
    assert not {"ping", "drinkfinish"} & set(hector.calls)


@pytest.mark.parametrize("result, text", [("offline", "antwortet nicht"), ("error", "Waage")])
def test_a_broken_server_or_scale_ends_the_drink(controller, result, text):
    steps = order(controller, FakeHector(results=["ok", result]))
    assert [s["phase"] for s in steps][-4:] == ["pour", "poured", "arm_in", "end"]
    assert steps[-3]["result"] == result and steps[-3]["poured_ml"] == 7
    assert ended(controller, "failed") and len(controller.hector.dosed) == 2
    errors = controller.client.events(Events.TOPIC_ERROR)
    assert len(errors) == 1 and text in errors[0]["message"]


def test_no_server_no_pour(controller):
    steps = order(controller, FakeHector(server=False))
    assert [s["phase"] for s in steps] == ["arm_out", "arm_in", "end"]
    assert ended(controller, "failed") and controller.hector.dosed == []
    assert "antwortet nicht" in controller.client.events(Events.TOPIC_ERROR)[0]["message"]


@pytest.mark.parametrize("topic, job, times", [("cleanMe", "clean", 12), ("dryMe", "dry", 12),
                                               ("openAllValves", "all_valve_open", 1)])
def test_cleaning_begins_like_a_drink_and_only_when_the_server_is_ready(controller, topic, job, times):
    def calls(hector):
        controller.hector = hector
        controller.on_message(None, None, Msg("Hector9000/" + topic, b"true"))
        return hector.calls

    assert calls(FakeHector()) == ["drink_start"] + [job] * times
    assert calls(FakeHector(abort_after=0)) == ["drink_start"]
    assert controller.client.events(Events.TOPIC_ERROR) == []
    assert calls(FakeHector(server=False)) == ["drink_start"]
    assert "beschäftigt" in controller.client.events(Events.TOPIC_ERROR)[0]["message"]


def test_the_next_drink_waits_until_a_late_abort_of_the_last_one_is_through(controller, monkeypatch):
    slept = []
    monkeypatch.setattr(time, "sleep", slept.append)
    order(controller, FakeHector())
    order(controller, FakeHector())
    assert slept[0] == 0 and 0.9 < slept[2] <= 1.0


def test_a_retained_order_and_an_abort_do_not_start_anything(controller):
    controller.hector = None
    msg = Msg("Hector9000/doseDrink", DRINK)
    msg.retain = True
    controller.on_message(None, None, msg)
    controller.on_message(None, None, Msg("Hector9000/abort", b"1"))
    assert controller.client.sent == []


def test_progress_and_abort_stay_out_of_the_log(controller, capsys):
    for topic in ("doseDrink/progress", "Hardware/valve_dose/progress", "abort"):
        controller.on_message(None, None, Msg("Hector9000/" + topic, b"1"))
    assert capsys.readouterr().out == ""


def test_positions_are_what_dosing_uses(controller, monkeypatch):
    monkeypatch.setattr(drinks, "available_ingredients", ["gin", "new", "", "oj"])
    monkeypatch.setattr(drinks, "ingredients", {"gin": ("Gin", True), "oj": ("Süßer Saft", False)})
    controller.on_message(None, None, Msg("Hector9000/get_positions", b""))
    (topic, payload, retain), = controller.client.sent
    assert topic == "Hector9000/get_positions/return" and not retain and "Süßer" in payload
    assert json.loads(payload) == {"positions": [
        {"position": 1, "code": "gin", "name": "Gin", "alcohol": True},
        {"position": 2, "code": "new", "name": "new", "alcohol": False},
        {"position": 4, "code": "oj", "name": "Süßer Saft", "alcohol": False}], "choices": []}


def test_step_event_checks_the_phase():
    with pytest.raises(ValueError):
        Events.step_event("dance", 1, "x", 1)
    assert json.loads(Events.dose_finished(1, "aborted", 1.0))["status"] == "aborted"


def test_exception_during_dose_is_reported_once(controller):
    controller.hector = FakeHector(fail_on="arm_out")
    controller.on_message(None, None, Msg("Hector9000/doseDrink", b"1"))
    assert controller.client.events(Events.TOPIC_DOSE_DONE)[0]["status"] == "failed"
    errors = controller.client.events(Events.TOPIC_ERROR)
    assert len(errors) == 1 and errors[0]["source"] == "controller"


def test_own_events_and_status_topics_are_ignored(controller):
    for topic in (Events.TOPIC_DOSE, Events.TOPIC_ERROR, Events.TOPIC_DOOM,
                  Events.TOPIC_STATUS + "controller"):
        controller.on_message(None, None, Msg(topic, b"{}"))
    assert controller.client.sent == []


def test_event_builders_clip_text_and_validate_status():
    long = "x" * 5000
    err = json.loads(Events.error_event("src", long, level="nonsense"))
    assert len(err["message"]) <= Events.MAX_TEXT and err["level"] == "error"
    with pytest.raises(ValueError):
        Events.dose_finished(1, "weird", 1.0)
    assert Events.parse(b"[1,2]") is None
    assert Events.parse("{" + '"a":' * 100000) is None
    assert Events.parse('{"a": 1}') == {"a": 1}


# ------------------------------------------------------------------ set clock --
class Runner:
    def __init__(self):
        self.calls = []

    def __call__(self, argv):
        self.calls.append(argv)


def test_set_time_topic_sets_the_clock_and_answers_ok(controller):
    from Hector9000.utils import HectorSystem
    runner = Runner()
    controller.system = HectorSystem.HectorSystem(runner=runner, log=lambda m: None)
    controller.on_message(None, None, Msg("Hector9000/system/setTime", b"1790000000"))
    assert runner.calls == [["sudo", "-n", "date", "-u", "-s", "@1790000000"]]
    assert ("Hector9000/system/setTime/return", "ok", False) in controller.client.sent
    assert controller.client.events(Events.TOPIC_ERROR) == []


def test_set_time_with_a_bad_payload_runs_nothing_and_reports_a_warning(controller):
    from Hector9000.utils import HectorSystem
    runner = Runner()
    controller.system = HectorSystem.HectorSystem(runner=runner, log=lambda m: None)
    controller.on_message(None, None, Msg("Hector9000/system/setTime", b"1790000000; reboot"))
    assert runner.calls == []
    assert ("Hector9000/system/setTime/return", "error", False) in controller.client.sent
    err = controller.client.events(Events.TOPIC_ERROR)
    assert len(err) == 1 and err[0]["source"] == "system" and err[0]["level"] == "warning"


def test_update_from_the_display_starts_it_and_answers(controller):
    from Hector9000.utils import HectorSystem
    runner = Runner()
    controller.system = HectorSystem.HectorSystem(runner=runner, log=lambda m: None)
    controller.on_message(None, None, Msg("Hector9000/system/update", b"--retry; reboot"))
    assert runner.calls == [HectorSystem.DEFAULT_COMMANDS[HectorSystem.UPDATE]]      # nothing of the payload
    assert ("Hector9000/system/update/return", "ok", False) in controller.client.sent
    controller.on_message(None, None, Msg("Hector9000/system/update/state", b'{"state": "checking", "at": 1}'))
    assert len(runner.calls) == 1


def test_retained_set_time_is_ignored_silently(controller):
    from Hector9000.utils import HectorSystem
    runner = Runner()
    controller.system = HectorSystem.HectorSystem(runner=runner, log=lambda m: None)
    msg = Msg("Hector9000/system/setTime", b"1790000000")
    msg.retain = True
    controller.on_message(None, None, msg)
    assert runner.calls == [] and controller.client.events(Events.TOPIC_ERROR) == []


def bottles(controller):
    return controller.client.events(Events.TOPIC_BOTTLES)


def test_a_bottle_that_gives_nothing_is_empty_until_it_is_changed(controller):
    order(controller, FakeHector(results=["ok", "timeout"]))
    code = CODES[1]
    said = bottles(controller)
    assert len(said) == 1 and said[0]["empty"] == [code]
    assert said[0]["drinks"][str(NUMBER)] == [drinks.ingredients[code][0]]
    without = [i for i, d in enumerate(drinks.available_drinks, 1) if code not in [s[1] for s in d["recipe"]]]
    assert without and not {str(i) for i in without} & set(said[0]["drinks"])
    assert [retain for t, _, retain in controller.client.sent if t == Events.TOPIC_BOTTLES] == [True]

    controller.on_message(None, None, Msg("Hector9000/bottle_refilled", b"nonsense"))
    assert len(bottles(controller)) == 1 and controller.empty == {code}
    controller.on_message(None, None, Msg("Hector9000/bottle_refilled", code.encode()))
    assert bottles(controller)[-1] == {"empty": [], "locked": [], "drinks": {}}
    assert controller.client.events(Events.TOPIC_REFILLED)[0]["code"] == code


def test_the_team_can_say_that_a_bottle_is_empty(controller):
    code = CODES[0]
    controller.on_message(None, None, Msg("Hector9000/bottle_empty", b"nonsense"))
    assert controller.empty == frozenset() and not bottles(controller)
    controller.on_message(None, None, Msg("Hector9000/bottle_empty", code.encode()))
    assert controller.empty == {code}
    assert bottles(controller)[-1]["drinks"][str(NUMBER)] == [drinks.ingredients[code][0]]
    controller.on_message(None, None, Msg("Hector9000/bottle_refilled", code.encode()))
    assert bottles(controller)[-1] == {"empty": [], "locked": [], "drinks": {}}


def test_a_locked_bottle_is_not_used_and_not_empty(own):
    def lock(code, locked, retain=False):
        msg = Msg("Hector9000/bottle_lock", json.dumps({"code": code, "locked": locked}).encode())
        msg.retain = retain
        own.on_message(None, None, msg)
    code = CODES[0]
    for bad in (("nonsense", True), (code, 1), ("", True), (["x"], True), (code, True, True)):
        lock(*bad)
    own.on_message(None, None, Msg("Hector9000/bottle_lock", b"rum"))
    assert own.locked == frozenset() and not bottles(own)
    lock(code, True)
    said = bottles(own)[-1]
    assert said["locked"] == [code] and said["empty"] == []
    assert said["drinks"][str(NUMBER)] == [drinks.ingredients[code][0]]
    assert own._load_empty("locked") == {code} and own._load_empty() == frozenset()     # after a restart
    own.on_message(None, None, Msg("Hector9000/doseDrink", DRINK))
    assert own.hector.dosed == [] and own.client.events(Events.TOPIC_STEP)[-1]["status"] == "aborted"
    own.on_message(None, None, Msg("Hector9000/bottle_refilled", code.encode()))
    assert own.locked == {code}
    lock(code, False)
    assert bottles(own)[-1] == {"empty": [], "locked": [], "drinks": {}}
    own.on_message(None, None, Msg("Hector9000/doseDrink", DRINK))
    assert own.hector.dosed


def test_an_ingredient_that_comes_again_is_not_empty(controller):
    controller.empty = frozenset(CODES[:1])
    order(controller, FakeHector())
    assert controller.empty == frozenset() and bottles(controller)[-1]["empty"] == []


def test_an_abort_says_nothing_about_the_bottle(controller):
    order(controller, FakeHector(results=["aborted"]))
    assert bottles(controller) == []


def test_empty_bottles_survive_a_restart(tmp_path, monkeypatch):
    from Hector9000.conf.database import Database
    monkeypatch.chdir(tmp_path)
    c = HC.HectorController.__new__(HC.HectorController)
    c.db, c.client = Database(), FakeClient()
    assert c._load_empty() == frozenset()
    c._set_empty("gin", True)
    c.db = Database()
    assert c._load_empty() == {"gin"}


def phases_of(steps):
    return [s["phase"] for s in steps]


def test_a_changed_bottle_completes_the_drink(controller):
    hector = FakeHector(results=["timeout"], answers=[None, "go"])
    steps = order(controller, hector)
    assert phases_of(steps)[:7] == ["arm_out", "pour", "poured", "refill", "refill", "pour", "poured"]
    ml = DRINK_DEF["recipe"][0][2]
    assert hector.amounts[:2] == [ml, ml - 7] and hector.dosed[0] == hector.dosed[1]    # only the rest
    assert steps[3]["had"] == 7 and steps[3]["ml"] == ml and (steps[5]["ml"], steps[5]["had"]) == (ml - 7, 7)
    assert hector.waits == [True, False]
    assert ended(controller, "ok") and controller.empty == frozenset()
    assert controller.client.events(Events.TOPIC_REFILLED)[0]["code"] == CODES[0]
    assert len(controller.client.events(Events.TOPIC_ERROR)) == 1


def test_the_new_bottle_may_be_empty_too(controller):
    hector = FakeHector(results=["timeout", "timeout"], answers=["go", "go"])
    order(controller, hector)
    ml = DRINK_DEF["recipe"][0][2]
    assert hector.amounts[:3] == [ml, ml - 7, ml - 14] and ended(controller, "ok")


@pytest.mark.parametrize("answers", [["skip"], []])     # [] = nobody comes
def test_without_a_new_bottle_the_drink_goes_on(controller, answers):
    hector = FakeHector(results=["timeout"], answers=answers)
    order(controller, hector)
    assert len(hector.waits) == (1 if answers else 15)
    assert len(hector.dosed) == 3 and ended(controller, "partial") and controller.empty == {CODES[0]}
    assert controller.client.events(Events.TOPIC_REFILLED) == []


def test_an_abort_while_the_bottle_is_changed(controller):
    hector = FakeHector(results=["timeout"], answers=["aborted"])
    steps = order(controller, hector)
    assert phases_of(steps)[-4:] == ["refill", "aborted", "arm_in", "end"] and len(hector.dosed) == 1
    assert ended(controller, "aborted")


# ------------------------------------------------------------ the cup was moved --
def test_a_moved_cup_stops_and_only_the_rest_comes_after_go(controller):
    hector = FakeHector(results=["jump", "jump"], answers=[None, "skip", "go", "go"])
    steps = order(controller, hector)
    ml = DRINK_DEF["recipe"][0][2]
    assert phases_of(steps)[:11] == ["arm_out", "pour", "poured"] + ["cup"] * 3 + ["pour", "poured", "cup", "pour", "poured"]
    assert hector.amounts[:3] == [ml, ml - 7, ml - 14] and len(set(hector.dosed[:3])) == 1
    assert (steps[3]["had"], steps[3]["ml"], steps[8]["had"]) == (7, ml, 14) and hector.jump == 20
    assert ended(controller, "ok") and controller.empty == frozenset()
    assert controller.client.events(Events.TOPIC_ERROR) == []
    assert "arm_in" not in hector.calls[:hector.calls.index("arm_out")]


@pytest.mark.parametrize("answers", [["aborted"], []])      # [] = nobody there
def test_nothing_is_poured_without_go(controller, answers):
    hector = FakeHector(results=["ok", "jump"], answers=answers)
    steps = order(controller, hector)
    assert len(hector.dosed) == 2 and len(hector.waits) == (1 if answers else 37)      # 150 s, every 4 s
    assert phases_of(steps)[-4:] == ["cup", "aborted", "arm_in", "end"] and ended(controller, "aborted")


def test_the_bell_rings_until_somebody_answers(controller):
    hector = FakeHector(results=["jump"], answers=[None] * 6 + ["go"])
    steps = order(controller, hector)
    assert steps[-1]["status"] == "ok" and phases_of(steps).count("cup") == 7
    assert hector.calls.count("ping") == 7 + 1              # and once for the finished drink
    silent = FakeHector(results=["timeout"], answers=[None] * 6 + ["go"])
    order(controller, silent)
    assert silent.calls.count("ping") == 1                  # an empty bottle rings nobody
    controller.REFILL_S = 8                                 # nobody comes: it ends, and so does the bell
    gone = FakeHector(results=["jump"])
    assert order(controller, gone)[-1]["status"] == "aborted" and gone.calls.count("ping") == 2


def test_a_cup_moved_with_the_last_drops_needs_no_more_of_it(controller, monkeypatch):
    hector = FakeHector(answers=["go"])
    pour = hector.valve_dose

    def valve_dose(index, amount, cback, jump):
        res = pour(index, amount, cback, jump)
        return dose_result("jump", amount - 2, 2.0, 0.8) if len(hector.dosed) == 1 else res

    hector.valve_dose = valve_dose
    order(controller, hector)
    assert len(hector.dosed) == 3 == len(set(hector.dosed)) and ended(controller, "ok")


def test_a_moved_cup_and_an_empty_bottle_in_one_ingredient(controller):
    hector = FakeHector(results=["timeout", "jump"], answers=["go", "go"])
    steps = order(controller, hector)
    ml = DRINK_DEF["recipe"][0][2]
    assert hector.amounts[:3] == [ml, ml - 7, ml - 14] and ended(controller, "ok")
    assert [p for p in phases_of(steps) if p in ("refill", "cup")] == ["refill", "cup"]
    assert controller.empty == frozenset()


def test_a_full_cup_ends_the_drink_without_a_question(controller):
    hector = controller.hector = FakeHector(results=["ok", "full"])
    steps = order(controller, hector)
    assert len(hector.amounts) == 2 and hector.waits == [] and "refill" not in phases_of(steps) and "cup" not in phases_of(steps)
    assert steps[-1]["status"] == "partial"


def test_the_scale_is_calibrated_with_a_known_weight(controller):
    saved, raws, refs = {}, [], []
    controller.db.save_Setting = saved.__setitem__
    controller.db.load_Setting = lambda name, default: saved.get(name, default)
    controller.hector.scale_raw = lambda: raws.pop(0)
    controller.hector.set_scale_ref = refs.append

    def send(payload, retain=False):
        msg = Msg("Hector9000/scale_calibrate", payload)
        msg.retain = retain
        controller.client.sent.clear()
        controller.on_message(None, None, msg)
        return next((json.loads(p) for topic, p, *_ in controller.client.sent if topic.endswith("/return")), None)

    nan = float("nan")
    assert send(b"200") == {"step": "failed", "reason": "order"}
    assert send(b"empty", retain=True) is None
    raws[:] = [nan, 50000.0]
    assert send(b"empty") == {"step": "empty"}
    raws[:] = [nan] * 4
    assert send(b"200") == {"step": "failed", "reason": "moving"}
    raws[:] = [None]
    assert send(b"200") == {"step": "failed", "reason": "offline"}
    for nonsense in (b"0", b"99", b"2001", b"-200", b"what", b""):
        assert send(nonsense)["reason"] == "weight"
    raws[:] = [50100.0]                                 # nothing was put there
    assert send(b"200") == {"step": "failed", "reason": "weight", "shown": 0} and refs == [] and saved == {}
    raws[:] = [50000.0 + 200 * 1100]
    assert send(b"200") == {"step": "done", "grams": 200, "shown": 103, "ref": 1100}
    assert refs == [1100.0] and saved == {"scale_ref": "1100.00"} and controller._load_scale_ref() == 1100.0
    for broken in ("nonsense", "0", "1e9", "nan"):
        saved["scale_ref"] = broken
        assert controller._load_scale_ref() is None


def test_the_jump_can_be_set_and_is_kept(controller):
    saved = {}
    controller.db.save_Setting = saved.__setitem__
    controller.db.load_Setting = lambda name, default: saved.get(name, default)
    assert controller._load_cup_stop() == 20
    for grams in (40, 0):
        controller.on_message(None, None, Msg("Hector9000/set_cup_stop", b"%d" % grams))
        assert controller.client.sent[-1] == (Events.TOPIC_GLASS, '{"check":true,"jump":%d,"calibrated":false}' % grams, True)
        assert controller._load_cup_stop() == grams
    for nonsense in (b"7", b"", b"what", b"-20"):
        controller.on_message(None, None, Msg("Hector9000/set_cup_stop", nonsense))
        assert controller.cup_stop == 0
    order(controller, FakeHector())
    assert controller.hector.jump == 0
    saved["cup_stop"] = "nonsense"
    del controller.cup_stop
    assert controller._load_cup_stop() == 20


def alcohol(controller, payload, retain=False):
    msg = Msg("Hector9000/set_alcohol", payload if isinstance(payload, bytes) else json.dumps(payload).encode())
    msg.retain = retain
    controller.on_message(None, None, msg)
    return controller.client.events("Hector9000/set_alcohol/return")[-1]


def poured(name):
    drink = next(d for d in drinks.available_drinks if d["name"] == name)
    return {step[1]: step[2] for step in drink["recipe"] if step[0] == "ingr"}


def test_the_alcohol_of_a_drink_can_be_changed_and_survives_a_restart(tmp_path, monkeypatch):
    from Hector9000.conf.database import Database
    monkeypatch.chdir(tmp_path)
    c = HC.HectorController.__new__(HC.HectorController)
    c.TopicPrefix, c.db, c.client, c.alcohol = "Hector9000/", Database(), FakeClient(), {}
    drink = next(d for d in drinks.available_drinks if drinks.alcoholic(d))
    name, before = drink["name"], poured(drink["name"])
    code = next(k for k in before if drinks.ingredients[k][1])
    soft = next(k for k in before if not drinks.ingredients[k][1])
    try:
        assert alcohol(c, {"name": name, "ml": {code: 15}}) == {"name": name, "ok": True, "ml": {code: 15}}
        assert poured(name)[code] == 15 and sum(poured(name).values()) == sum(before.values())
        listed = next(d for d in json.loads(c.available_drinks_as_JSON())["drinks"] if d["name"] == name)
        entry = next(i for i in listed["ingredients"] if i["code"] == code)
        assert entry["ml"] == 15 and entry["recipe_ml"] == before[code]

        for bad in ({"name": name, "ml": {code: 0}}, {"name": name, "ml": {code: 101}}, {"name": name, "ml": {code: "20"}},
                    {"name": name, "ml": {code: True}}, {"name": name, "ml": {soft: 20}}, {"name": name, "ml": {}},
                    {"name": "Nonsense", "ml": {code: 20}}, {"name": [], "ml": {code: 20}}, {"name": name}, [], b"\xff"):
            assert alcohol(c, bad)["ok"] is False, bad
        assert alcohol(c, {"name": name, "ml": {code: 20}}, retain=True)["ok"] is False
        assert poured(name)[code] == 15

        drinks.set_alcohol({})
        again = HC.HectorController.__new__(HC.HectorController)
        again.db = Database()
        drinks.set_alcohol(again._load_alcohol())
        assert poured(name)[code] == 15

        assert alcohol(c, {"name": name, "ml": {code: before[code]}})["ok"] and c.alcohol == {}   # as in the recipe
        assert poured(name) == before
    finally:
        drinks.set_alcohol({})


def test_the_alcohol_of_a_renamed_drink_is_kept(tmp_path, monkeypatch):
    from Hector9000.conf.database import Database
    monkeypatch.chdir(tmp_path)
    c = HC.HectorController.__new__(HC.HectorController)
    c.TopicPrefix, c.db, c.client = "Hector9000/", Database(), FakeClient()
    c.db.save_Setting("alcohol_ml", json.dumps({"Kiew Mule": {"vodka": 35}, "Screwdriver": {"vodka": 25}}))
    c.alcohol = c._load_alcohol()
    assert c.alcohol == {"Kyjiw Mule": {"vodka": 35}, "Screwdriver": {"vodka": 25}}
    try:
        drinks.set_alcohol(c.alcohol)
        assert poured("Kyjiw Mule")["vodka"] == 35
        assert alcohol(c, {"name": "Kyjiw Mule", "ml": {"vodka": 30}})["ok"]
        assert json.loads(c.db.load_Setting("alcohol_ml", "{}"))["Kyjiw Mule"] == {"vodka": 30}
        c.db.save_Setting("alcohol_ml", '{"Kyjiw Mule": {"vodka": 30}, "Kiew Mule": {"vodka": 35}}')
        assert c._load_alcohol() == {"Kyjiw Mule": {"vodka": 30}}        # the new name counts
    finally:
        drinks.set_alcohol({})


def test_a_400_ml_cup_gets_every_amount_as_written():
    c = HC.HectorController.__new__(HC.HectorController)
    c.db = FakeDB()
    assert [c._scaled_amount(("ingr", "oj", ml)) for ml in range(1, 301)] == list(range(1, 301))


def test_broken_amounts_in_the_database_change_nothing():
    before = [d["recipe"] for d in drinks.available_drinks]
    drinks.set_alcohol({drinks.available_drinks[1]["name"]: 7, "gone": {"gin": 20}, drinks.available_drinks[2]["name"]: {"gin": 9999}})
    assert [d["recipe"] for d in drinks.available_drinks] == before


# ------------------------------------------------ drinks made on the display --
@pytest.fixture
def own(tmp_path, monkeypatch):
    from Hector9000.conf.database import Database
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(time, "sleep", lambda s: None)
    c = HC.HectorController.__new__(HC.HectorController)
    c.TopicPrefix, c.db, c.client, c.LED, c.hector = "Hector9000/", Database(), FakeClient(), False, FakeHector()
    yield c
    drinks.set_own([])


def send(c, topic, payload, retain=False):
    msg = Msg("Hector9000/" + topic, payload if isinstance(payload, bytes) else json.dumps(payload).encode())
    msg.retain = retain
    c.on_message(None, None, msg)
    return c.client.events("Hector9000/%s/return" % topic)[-1]


def mix(**ml):
    return [{"code": code, "ml": amount} for code, amount in ml.items()]


def listed(c):
    return {d["id"]: d for d in json.loads(c.available_drinks_as_JSON())["drinks"]}


def test_an_own_drink_is_on_the_menu_and_can_be_ordered(own):
    before = listed(own)
    assert send(own, "save_own_drink", {"name": "  Mate  Spezial ", "ingredients": mix(rum=40, mate=150)}) == \
        {"ok": True, "id": 1001, "reason": None}
    menu = listed(own)
    assert {i: d for i, d in menu.items() if i != 1001} == before     # nobody else changed the number
    assert own.client.events("Hector9000/get_drinks/return")[-1]["drinks"] == list(menu.values())
    drink = menu[1001]
    assert (drink["name"], drink["alcohol"], drink["own"]) == ("Mate Spezial", True, True) and drink["color"]
    assert [(i["code"], i["ml"], i["alcohol"]) for i in drink["ingredients"]] == [("rum", 40, True), ("mate", 150, False)]
    asked = Msg("Hector9000/get_ingredientsForDrink", b"1001")
    own.on_message(None, None, asked)
    assert own.client.events("Hector9000/get_ingredientsForDrink/return")[-1]["name"] == "Mate Spezial"

    own.on_message(None, None, Msg("Hector9000/doseDrink", b"1001"))
    assert own.hector.amounts == [40, 150]
    assert own.hector.dosed == [drinks.available_ingredients.index(c) for c in ("rum", "mate")]
    assert own.client.events(Events.TOPIC_DOSE)[0]["alcohol"] is True
    assert own.client.events(Events.TOPIC_DOSE_DONE)[0]["status"] == "ok"

    assert send(own, "save_own_drink", {"name": "Safter", "ingredients": mix(oj=100, lemon=10)})["id"] == 1002
    assert listed(own)[1002]["alcohol"] is False


@pytest.fixture
def swap(own):
    before = list(drinks.available_ingredients)
    own.alcohol, own.empty = {"Kyjiw Mule": {"vodka": 50}}, frozenset(["lemon", "mate"])

    def connect(position, code, retain=False):
        msg = Msg("Hector9000/set_position", json.dumps({"position": position, "code": code}).encode())
        msg.retain = retain
        own.on_message(None, None, msg)
        return own.client.events("Hector9000/set_position/return")[-1]["ok"]
    yield connect
    drinks.set_positions(before)
    drinks.set_alcohol({})


def test_another_bottle_changes_the_menu_at_once(own, swap):
    before = listed(own)
    lemon = drinks.available_ingredients.index("lemon") + 1
    assert swap(lemon, "pine")
    assert own.db.get_Servo(lemon) == "pine" == drinks.available_ingredients[lemon - 1]
    menu = own.client.events("Hector9000/get_drinks/return")[-1]["drinks"]
    assert {d["id"]: d["name"] for d in menu} == {i: d["name"] for i, d in before.items()}
    assert not any(i["code"] == "lemon" for d in menu for i in d["ingredients"])
    mule = next(d for d in menu if d["name"] == "Kyjiw Mule")
    assert [i["code"] for i in mule["ingredients"]] == ["vodka", "pine", "gga"]
    assert mule["ingredients"][0]["ml"] == 50 and sum(i["ml"] for i in mule["ingredients"]) == 182
    assert own.empty == {"mate"} and bottles(own)[-1]["empty"] == ["mate"]
    answer = own.client.events("Hector9000/get_positions/return")[-1]
    assert {"position": lemon, "code": "pine", "name": "Pineapple Juice", "alcohol": False} in answer["positions"]
    assert "lemon" in [c["code"] for c in answer["choices"]] and "pine" not in [c["code"] for c in answer["choices"]]
    own.on_message(None, None, Msg("Hector9000/doseDrink", str(mule["id"]).encode()))
    assert own.hector.dosed[1] == lemon - 1

    assert swap(lemon, "lemon") and swap(lemon, "lemon")
    after = listed(own)
    assert {i: d["ingredients"] for i, d in after.items() if d["name"] != "Kyjiw Mule"} == \
        {i: d["ingredients"] for i, d in before.items() if d["name"] != "Kyjiw Mule"}


def test_drinks_keep_their_number_when_others_leave_the_menu(own, swap):
    before = {i: d["name"] for i, d in listed(own).items()}
    assert swap(drinks.available_ingredients.index("vodka") + 1, "")
    after = {i: d["name"] for i, d in listed(own).items()}
    assert len(after) < len(before) and after.items() <= before.items()
    assert all(drinks.by_number(i)["name"] == name for i, name in after.items())


def test_a_wrong_position_changes_nothing(own, swap):
    before = list(drinks.available_ingredients)
    for position, code in ((0, "pine"), (13, "pine"), (True, "pine"), ("7", "pine"), (7, "nope"), (7, None), (7, "oj")):
        assert swap(position, code) is False
    assert swap(7, "pine", retain=True) is False
    own.on_message(None, None, Msg("Hector9000/set_position", b"pine"))
    assert own.client.events("Hector9000/set_position/return")[-1] == {"position": None, "ok": False}
    assert drinks.available_ingredients == before == own.db.get_Servos_asList()


def test_an_empty_bottle_counts_for_own_drinks_too(own):
    own.empty = frozenset(["rum"])
    send(own, "save_own_drink", {"name": "Eigener", "ingredients": mix(rum=40, mate=150)})
    assert bottles(own)[-1]["drinks"]["1001"] == ["Rum"]


def test_own_drinks_are_changed_deleted_and_survive_a_restart(own):
    from Hector9000.conf.database import Database
    send(own, "save_own_drink", {"name": "Eins", "ingredients": mix(rum=40, mate=150)})
    send(own, "save_own_drink", {"name": "Zwei", "ingredients": mix(gin=40, tonic=150)})
    assert send(own, "save_own_drink", {"id": 1001, "name": "eins", "ingredients": mix(mate=100)})["ok"]
    assert send(own, "save_own_drink", {"id": 1001, "name": "ZWEI", "ingredients": mix(mate=100)})["reason"] == "taken"
    assert send(own, "delete_own_drink", {"id": 1002})["ok"] and send(own, "delete_own_drink", {"id": 1002})["ok"]
    assert send(own, "save_own_drink", {"id": 1002, "name": "Zwei", "ingredients": mix(mate=100)})["reason"] == "gone"

    own.on_message(None, None, Msg("Hector9000/doseDrink", b"1002"))      # a display with an old list
    assert own.hector.dosed == [] and own.client.events(Events.TOPIC_DOSE_DONE)[-1]["status"] == "failed"

    drinks.set_own([])
    own.db = Database()
    drinks.set_own(own._load_own()["drinks"])
    assert [d for d in listed(own) if d > 1000] == [1001] and listed(own)[1001]["name"] == "eins"
    assert send(own, "save_own_drink", {"name": "Drei", "ingredients": mix(mate=100)})["id"] == 1003    # not 1002 again


def test_an_order_that_comes_twice_makes_one_drink(own):
    order = {"name": "Doppelt", "ingredients": mix(rum=40, mate=150)}
    assert send(own, "save_own_drink", order) == send(own, "save_own_drink", order)
    assert len(drinks.own_drinks) == 1
    assert send(own, "save_own_drink", dict(order, ingredients=mix(mate=150)))["reason"] == "taken"


@pytest.mark.parametrize("name", ["", "   ", "x" * 25, "a\nb\x00", None, 7, []])
def test_a_name_must_be_one(own, name):
    assert send(own, "save_own_drink", {"name": name, "ingredients": mix(mate=100)})["reason"] == "invalid"


@pytest.mark.parametrize("items", [
    [], None, {}, [7], mix(mate=0), mix(mate=-5), mix(mate="50"), mix(mate=True), mix(mate=5.5), mix(mate=301),
    mix(mate=200, oj=101), mix(rum=60, gin=45), mix(nonsense=20), mix(coke=100), [{"code": [], "ml": 5}], [{"code": "", "ml": 5}],
    mix(mate=50) + mix(mate=50), mix(gren=5, lemon=5, tonic=5, mate=5, gga=5, oj=5, rum=5)])
def test_only_what_the_machine_can_mix_is_kept(own, items):
    assert send(own, "save_own_drink", {"name": "Unfug", "ingredients": items}) == {"ok": False, "id": None, "reason": "invalid"}
    assert drinks.own_drinks == []


def test_nonsense_retained_and_built_in_names_are_refused(own):
    good = {"name": "Gut", "ingredients": mix(mate=100)}
    for topic in ("save_own_drink", "delete_own_drink"):
        for bad in (b"\xff", b"[]", b"", b"7", {}):
            assert send(own, topic, bad)["ok"] is False
    assert send(own, "save_own_drink", good, retain=True)["ok"] is False
    assert send(own, "save_own_drink", dict(good, name="tschunk"))["reason"] == "taken"
    assert send(own, "save_own_drink", dict(good, id=[]))["ok"] is False
    assert drinks.own_drinks == []


def test_there_is_an_end_to_own_drinks(own):
    for n in range(drinks.OWN_MAX):
        assert send(own, "save_own_drink", {"name": "Nr %d" % n, "ingredients": mix(mate=100)})["ok"]
    assert send(own, "save_own_drink", {"name": "Zu viel", "ingredients": mix(mate=100)})["reason"] == "full"


def test_a_drink_without_its_bottle_leaves_the_menu_but_not_the_editor(own, monkeypatch):
    send(own, "save_own_drink", {"name": "Eins", "ingredients": mix(rum=40, mate=150)})
    monkeypatch.setattr(drinks, "available_ingredients", ["mate", "", "oj"])
    assert 1001 not in listed(own)
    own.on_message(None, None, Msg("Hector9000/get_own_drinks", b"true"))
    answer = own.client.events("Hector9000/get_own_drinks/return")[-1]
    assert [(d["id"], d["available"]) for d in answer["drinks"]] == [(1001, False)]
    assert [i["code"] for i in answer["ingredients"]] == ["mate", "oj"] and answer["limits"]["max_ml"] == 300


def test_a_failing_database_changes_nothing(own, monkeypatch):
    def broken(*a):
        raise OSError("disk full")
    monkeypatch.setattr(own.db, "save_Setting", broken)
    assert send(own, "save_own_drink", {"name": "Eins", "ingredients": mix(mate=150)})["reason"] == "storage"
    assert drinks.own_drinks == []


def test_broken_own_drinks_in_the_database_break_nothing(own):
    for text in ("nonsense", "[]", '{"drinks": 7}', '{"drinks": [7, {"id": 1001}, {"id": 3, "name": "x"}], "next": "x"}'):
        own.db.save_Setting("own_drinks", text)
        drinks.set_own(own._load_own()["drinks"])
        assert drinks.own_drinks == []


# ---------------------------------------------------------------- empty glass --
class GlassHector(FakeHector):
    """Tells one state after the other, the last one for ever."""

    def __init__(self, *states, **k):
        super().__init__(**k)
        self.states = list(states)

    def glass_check(self):
        self.calls.append("glass_check")
        return self.states.pop(0) if len(self.states) > 1 else self.states[0]


@pytest.mark.parametrize("state", ["ok", "unknown", "unsteady", None])
def test_only_a_clear_no_stops_a_drink(controller, state):
    steps = order(controller, GlassHector(state))
    assert steps[-1]["status"] == "ok" and "glass" not in [s["phase"] for s in steps]
    assert controller.hector.waits == []


def test_the_drink_waits_for_a_glass_and_starts_by_itself(controller):
    hector = GlassHector("full", "none", "unsteady", "ok", "none", "ok", "ok")
    steps = order(controller, hector)
    assert [s["phase"] for s in steps[:5]] == ["arm_out", "glass", "glass", "arm_out", "pour"]
    assert [s["glass"] for s in steps[1:3]] == ["full", "none"] and steps[-1]["status"] == "ok"
    assert hector.states == ["ok"] and "glass_anyway" not in hector.calls
    assert hector.calls.index("arm_out") > max(i for i, c in enumerate(hector.calls) if c == "glass_check")


def test_go_does_nothing_without_a_glass(controller):
    controller.GLASS_S = 0.05
    hector = GlassHector("none", answers=["go"] * 100000)
    assert order(controller, hector)[-1]["status"] == "aborted"
    assert hector.dosed == [] and "glass_anyway" not in hector.calls


def test_go_anyway_with_the_last_drink(controller):
    hector = GlassHector("full", answers=[None, "go"])
    steps = order(controller, hector)
    assert steps[-1]["status"] == "ok" and "glass_anyway" in hector.calls and hector.waits == [True, False]


def test_abort_while_it_waits_for_a_glass(controller):
    hector = GlassHector("none", answers=["aborted"])
    steps = order(controller, hector)
    assert [s["phase"] for s in steps] == ["arm_out", "glass", "aborted", "arm_in", "end"]
    assert steps[-1]["status"] == "aborted" and hector.dosed == []


def test_nobody_brings_a_glass(controller):
    controller.GLASS_S = 0.05
    steps = order(controller, GlassHector("none"))
    assert steps[-1]["status"] == "aborted" and controller.hector.dosed == []
    assert controller.client.events(Events.TOPIC_ERROR) == []


# ------------------------------------------------- ice, or a cup that is half full --
class IceHector(GlassHector):
    """A cup is there. Tells the grams on the platform one after the other, the last ones for ever."""

    def __init__(self, *overs, **k):
        super().__init__("ok", **k)
        self.overs = list(overs)

    def glass_over(self):
        self.calls.append("glass_over")
        return self.overs.pop(0) if len(self.overs) > 1 else self.overs[0]


def test_how_much_may_be_in_the_cup(controller):
    assert controller._room([{"ml": 150}, {"ml": 50}]) is None      # grams of a scale nobody calibrated
    controller.scale_ref = 1100.0
    assert controller._room([{"ml": 150}, {"ml": 50}]) == 230       # a cup of 60 g with 170 g of ice
    assert controller._room([{"ml": 300}]) == 130


@pytest.mark.parametrize("ref, over", [(None, 900), (1100.0, None), (1100.0, 150)])
def test_ice_that_leaves_room_stops_nothing(controller, ref, over):
    controller.scale_ref = ref
    steps = order(controller, IceHector(over))
    assert steps[-1]["status"] == "ok" and "glass" not in [s["phase"] for s in steps]
    assert ("glass_over" in controller.hector.calls) is bool(ref)


def test_a_cup_that_is_too_full_waits_until_something_is_taken_out(controller):
    controller.scale_ref = 1100.0
    hector = IceHector(900, 900, 120, 120)
    steps = order(controller, hector)
    assert [s["phase"] for s in steps[:4]] == ["arm_out", "glass", "arm_out", "pour"]
    assert steps[1]["glass"] == "heavy" and steps[-1]["status"] == "ok" and "glass_anyway" not in hector.calls
    assert hector.calls.index("arm_out") > max(i for i, c in enumerate(hector.calls) if c == "glass_over")


def test_a_heavy_glass_is_no_full_cup_people_can_say_go(controller):
    controller.scale_ref = 1100.0
    hector = IceHector(900, answers=[None, "go"])
    steps = order(controller, hector)
    assert steps[1]["glass"] == "heavy" and steps[-1]["status"] == "ok" and "glass_anyway" in hector.calls


def test_nobody_empties_the_cup(controller):
    controller.scale_ref, controller.GLASS_S = 1100.0, 0.05
    steps = order(controller, IceHector(900))
    assert steps[-1]["status"] == "aborted" and controller.hector.dosed == []


def test_the_check_can_be_switched_off(controller):
    saved = {}
    controller.db.save_Setting = saved.__setitem__
    controller.db.load_Setting = lambda name, default: saved.get(name, default)
    assert controller._load_glass() is True
    controller.on_message(None, None, Msg("Hector9000/set_glass_check", b"0"))
    assert controller.client.sent[-1] == (Events.TOPIC_GLASS, '{"check":false,"jump":20,"calibrated":false}', True)
    assert controller._load_glass() is False
    steps = order(controller, GlassHector("none"))
    assert steps[-1]["status"] == "ok" and "glass_check" not in controller.hector.calls
    controller.on_message(None, None, Msg("Hector9000/set_glass_check", b"what"))
    assert controller.glass_on is False


def test_the_check_does_not_touch_the_pause_for_an_empty_bottle(controller):
    hector = GlassHector("ok", "full", results=["timeout"], answers=["go"])
    steps = order(controller, hector)
    assert steps[-1]["status"] == "ok" and hector.calls.count("glass_check") == 1
    assert "refill" in [s["phase"] for s in steps] and "glass" not in [s["phase"] for s in steps]


# ------------------------------------------------------- open, locked or off --
def test_service_state_is_kept_and_stops_orders(controller):
    saved = {}
    controller.db.save_Setting = saved.__setitem__
    controller.db.load_Setting = lambda name, default: saved.get(name, default)
    assert controller._load_service() is None
    controller._publish_service()
    assert controller.client.sent[-1] == (Events.TOPIC_SERVICE, '{"state":null}', True)
    for state in ("locked", "off"):
        controller.on_message(None, None, Msg("Hector9000/set_service", state.encode()))
        assert controller.client.sent[-1] == (Events.TOPIC_SERVICE, '{"state":"%s"}' % state, True)
        assert controller._load_service() == state
        controller.client.sent.clear()
        steps = order(controller, FakeHector())
        assert [(s["phase"], s["status"]) for s in steps] == [("end", "aborted")] and controller.hector.calls == []
    controller.on_message(None, None, Msg("Hector9000/set_service", b"what"))
    assert controller.service == "off"
    controller.on_message(None, None, Msg("Hector9000/set_service", b"open"))
    assert order(controller, FakeHector())[-1]["status"] == "ok"


def test_broken_service_state_locks_nobody_out(controller):
    controller.db.load_Setting = lambda name, default: "nonsense"
    assert controller._load_service() is None


# --------------------------------------------------------------- out of order --
@pytest.fixture
def stored(controller):
    saved = {}
    controller.db.save_Setting = saved.__setitem__
    controller.db.load_Setting = lambda name, default: saved.get(name, default)
    return saved


class Scale(FakeHector):
    """glass: what the server says to glass_check (None: no answer), server: answers to drink_start, the last one stays"""
    def __init__(self, *results, glass="ok", server=(True,), answers=()):
        super().__init__(results=results, answers=answers)
        self.glass, self.starts = glass, list(server)

    def glass_check(self):
        return self.glass

    def drink_start(self):
        return self.starts.pop(0) if len(self.starts) > 1 else self.starts[0]


def told_service(controller):
    return json.loads([p for t, p, _ in controller.client.sent if t == Events.TOPIC_SERVICE][-1])


def set_fault(controller, by="display", **more):
    controller.on_message(None, None, Msg("Hector9000/set_fault", json.dumps(dict(by=by, **more)).encode()))


@pytest.mark.parametrize("hector", [
    Scale("ok", "offline"), Scale("ok", "error", glass="unknown"), Scale("ok", "error", glass=None), Scale(server=(False,))])
def test_a_critical_fault_puts_hector_out_of_order(controller, stored, hector):
    order(controller, hector)
    fault = told_service(controller)["fault"]
    assert told_service(controller)["state"] == "locked" and fault["by"] == "auto" and DRINK_DEF["name"] in fault["reason"]
    errors = controller.client.events(Events.TOPIC_ERROR)
    assert len(errors) == 1 and errors[0]["level"] == "critical" and errors[0]["message"].startswith(Events.OUT_OF_ORDER + ":")
    # after a restart still so, and nobody gets a drink
    assert controller._load_fault() == fault and controller._load_service() == "locked"
    controller.client.sent.clear()
    assert [(s["phase"], s["status"]) for s in order(controller, FakeHector())] == [("end", "aborted")]
    # until somebody opens it
    controller.on_message(None, None, Msg("Hector9000/set_service", b"open"))
    assert told_service(controller) == {"state": "open"} and controller._load_fault() is None
    controller.client.sent.clear()
    assert order(controller, Scale())[-1]["status"] == "ok" and controller.fault is None


@pytest.mark.parametrize("hector", [
    Scale("timeout"), Scale("timeout", "ok", answers=["go"]), Scale("full"), Scale("aborted"), Scale("jump", answers=["go"]),
    Scale("jump"), Scale("ok", "error"), Scale("arm", "arm", "arm"), Scale(server=(False, True))])
def test_everyday_trouble_and_a_single_glitch_do_not(controller, stored, hector):
    order(controller, hector)
    assert controller.fault is None and controller.service is None and "fault" not in stored
    assert all(e["level"] != "critical" for e in controller.client.events(Events.TOPIC_ERROR))


@pytest.mark.parametrize("first, second, broken", [
    ("arm", "arm", True), ("error", "arm", True), ("arm", "ok", False), ("arm", "timeout", False), ("timeout", "arm", False)])
def test_two_drinks_in_a_row_with_trouble_are_a_fault(controller, stored, first, second, broken):
    order(controller, Scale(first))
    order(controller, Scale(second))
    assert bool(controller.fault) == broken


def test_a_good_drink_or_opening_forgets_the_trouble(controller, stored):
    for between in (lambda: order(controller, Scale()),
                    lambda: controller.on_message(None, None, Msg("Hector9000/set_service", b"open"))):
        order(controller, Scale("arm"))
        between()
        order(controller, Scale("arm"))
        assert controller.fault is None
        order(controller, Scale())


@pytest.mark.parametrize("topic", ["cleanMe", "dryMe", "pumpValve"])
def test_a_server_that_is_cleaning_is_not_broken(controller, stored, topic):
    controller.hector = Scale()
    controller.on_message(None, None, Msg("Hector9000/" + topic, b"1"))
    order(controller, Scale(server=(False,)))
    assert controller.fault is None and len(controller.client.events(Events.TOPIC_ERROR)) == 1
    controller.maintenance_until = 0
    order(controller, Scale(server=(False,)))
    assert controller.fault


def test_out_of_order_by_hand(controller, stored):
    set_fault(controller, reason="Pumpe  klemmt\n")
    first = told_service(controller)
    assert first["state"] == "locked" and first["fault"]["reason"] == "Pumpe klemmt" and first["fault"]["by"] == "display"
    set_fault(controller, by="chat", reason="noch was")
    assert told_service(controller) == first
    for state in ("locked", "off"):                 # both keep it
        controller.on_message(None, None, Msg("Hector9000/set_service", state.encode()))
        assert told_service(controller) == {"state": state, "fault": first["fault"]}
    controller.on_message(None, None, Msg("Hector9000/set_service", b"open"))
    assert told_service(controller) == {"state": "open"}
    controller.on_message(None, None, Msg("Hector9000/set_service", b"off"))
    set_fault(controller, by="watchdog")            # nobody is there: it is told again later
    assert controller.service == "off" and controller.fault is None


@pytest.mark.parametrize("payload", [b"", b"true", b"[]", b"{}", b'{"by": "me"}', b'{"by": ["chat"]}', b"\xff"])
def test_nonsense_is_no_fault(controller, stored, payload):
    controller.on_message(None, None, Msg("Hector9000/set_fault", payload))
    msg = Msg("Hector9000/set_fault", b'{"by": "chat"}')
    msg.retain = True
    controller.on_message(None, None, msg)
    assert controller.fault is None and not stored
    stored["fault"] = "nonsense"
    assert controller._load_fault() is None


# -------------------------------------------------------- the web interface --
def setup_of(c):
    return send(c, "get_setup", "true")


@pytest.fixture
def web(own):
    codes = set(drinks.ingredients)
    here = list(drinks.available_ingredients)
    yield own
    drinks.hidden = set()
    for code in set(drinks.ingredients) - codes:
        del drinks.ingredients[code]
    drinks.set_positions(here)
    drinks.set_alcohol({})


def test_a_hidden_drink_is_not_on_the_menu_and_cannot_be_ordered(web):
    drink = setup_of(web)["drinks"][0]
    assert not drink["hidden"] and drink["id"] in listed(web)
    assert send(web, "set_hidden", {"id": drink["id"], "hidden": True})["ok"]
    assert drink["id"] not in listed(web)
    assert web.client.events("Hector9000/get_drinks/return")[-1]["drinks"][0]["id"] != drink["id"]
    assert setup_of(web)["drinks"][0]["hidden"]
    assert web._load_hidden() == {drink["name"]}              # after a restart as well
    msg = Msg("Hector9000/doseDrink", str(drink["id"]).encode())
    web._do_dose_drink(msg)
    assert web.client.events("Hector9000/event/step")[-1]["status"] == "aborted"
    assert not web.client.events("Hector9000/event/dose")
    assert send(web, "set_hidden", {"id": drink["id"], "hidden": False})["ok"]
    assert drink["id"] in listed(web)


def test_the_last_drink_cannot_be_hidden(web):
    answers = [send(web, "set_hidden", {"id": d["id"], "hidden": True}) for d in setup_of(web)["drinks"]]
    assert [a["ok"] for a in answers] == [True] * (len(answers) - 1) + [False] and answers[-1]["reason"] == "last"
    assert len(listed(web)) == 1


@pytest.mark.parametrize("order", [{"id": 99999, "hidden": True}, {"id": 1, "hidden": 1}, {"id": [], "hidden": True}, [], {}])
def test_a_broken_order_hides_nothing(web, order):
    assert not send(web, "set_hidden", order)["ok"] and not drinks.hidden


def test_a_new_ingredient_can_be_connected_and_mixed(web):
    made = send(web, "save_ingredient", {"name": "Kirschsaft", "alcohol": False})
    assert made["ok"] and send(web, "save_ingredient", {"name": "Kirschsaft", "alcohol": False}) == made      # sent twice
    code = made["code"]
    assert send(web, "save_ingredient", {"name": "VODKA", "alcohol": True})["reason"] == "taken"
    assert web.db.get_AllIngredientsAsDict()[code] == ("Kirschsaft", False)
    send(web, "set_position", {"position": 6, "code": code})
    assert setup_of(web)["positions"][5] == {"position": 6, "code": code}
    drink = send(web, "save_own_drink", {"name": "Kirsch pur", "ingredients": [{"code": code, "ml": 100}]})
    assert drink["ok"] and listed(web)[drink["id"]]["ingredients"][0]["name"] == "Kirschsaft"
    assert send(web, "delete_ingredient", {"code": code})["reason"] == "used"
    send(web, "set_position", {"position": 6, "code": ""})
    mine = [d for d in setup_of(web)["drinks"] if d["id"] == drink["id"]]
    assert len(mine) == 1 and not mine[0]["available"]
    assert send(web, "delete_ingredient", {"code": code})["reason"] == "used"      # still in the drink
    send(web, "delete_own_drink", {"id": drink["id"]})
    assert send(web, "delete_ingredient", {"code": code})["ok"] and code not in drinks.ingredients
    assert send(web, "save_ingredient", {"name": "Neu", "alcohol": True})["code"] != code     # never used again


def test_the_ingredients_of_hector_cannot_be_deleted(web):
    assert not send(web, "delete_ingredient", {"code": "mango"})["ok"] and "mango" in drinks.ingredients
