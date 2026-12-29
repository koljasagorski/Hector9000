"""The settings in the web interface: every change goes to the controller or the display, and only their answer counts."""
import json

import pytest

from Hector9000.utils import Events
from Hector9000.utils.WebSetup import WebSetup

SETUP = {"positions": [], "ingredients": [{"code": "x", "name": "n" * 5000}], "drinks": [], "limits": {}}


class App:
    service = fault = None
    empty, locked, missing = frozenset(), frozenset(), {}

    def __init__(self):
        self.sent, self.answers = [], {}
        self.web = WebSetup(self, wait_s=0.05)

    def bottle_names(self):
        return {"gin": "Gin"}

    def publish(self, topic, payload, retained=False):
        topic = topic.replace("Hector9000/", "", 1)
        self.sent.append((topic, payload, retained))
        for back, answer in self.answers.get(topic, []):
            self.web.on_mqtt("Hector9000/" + back, answer.encode())


@pytest.fixture
def app():
    return App()


def test_reading_asks_the_controller_and_the_display(app):
    app.answers = {"get_setup": [("get_setup/return", json.dumps(SETUP))], "set_no_alcohol": [("set_no_alcohol/return", "1")],
                   "set_flags": [("set_flags/return", "0")]}
    got = app.web.read(False)
    assert got["setup"] == SETUP and got["fresh"] and got["switches"]["no_alcohol"] is True and got["switches"]["flags"] is False
    app.answers, app.sent = {}, []
    got = app.web.read(True)                    # a drink is made: the controller is not asked, the last answer stays
    assert [s[0] for s in app.sent] == ["set_no_alcohol", "set_flags"] and got["setup"] == SETUP and not got["fresh"]
    assert got["switches"]["no_alcohol"] is None and got["switches"]["flags"] is None        # the display is away: not known
    assert not app.web._waiting


@pytest.mark.parametrize("answer", ["", "[]", "{}", '{"positions": 1}', "x" * 300000, "[" * 5000])
def test_a_broken_answer_is_no_setup(app, answer):
    app.answers = {"get_setup": [("get_setup/return", answer)]}
    assert app.web.read(False)["setup"] is None


def test_an_order_is_done_when_the_controller_says_so(app):
    order = {"position": 7, "code": "pine", "other": 1}
    app.answers = {"set_position": [("set_position/return", '{"position": 3, "ok": true}')]}      # somebody at the display
    assert app.web.action("set_position", order, False)[1] == 504
    app.answers = {"set_position": [("set_position/return", '{"position": 7, "ok": true}')]}
    assert app.web.action("set_position", order, False)[0]["ok"]
    assert json.loads(app.sent[-1][1]) == {"position": 7, "code": "pine"}
    app.answers = {"save_own_drink": [("save_own_drink/return", '{"ok": false, "id": null, "reason": "taken"}')]}
    answer, status = app.web.action("save_drink", {"name": "Mule", "ingredients": []}, False)
    assert status == 400 and "Namen" in answer["error"]
    app.sent = []
    assert app.web.action("save_drink", {"name": "Mule", "ingredients": []}, True)[1] == 409 and not app.sent


def test_switches_wait_for_the_event_or_for_the_end_of_the_drink(app):
    app.answers = {"set_glass_check": [("event/glass", '{"check": false, "jump": 20}')]}
    assert app.web.action("glass_check", {"on": False}, False)[0] == {"ok": True}
    assert app.web.switches()["glass_check"] is False and app.web.switches()["cup_stop"] == 20
    assert app.web.action("cup_stop", {"grams": 40}, False)[1] == 504
    assert app.web.action("cup_stop", {"grams": 40}, True)[0]["later"]
    assert app.sent[-1] == ("set_cup_stop", "40", False)
    app.answers = {"bottle_lock": [("event/bottles", '{"empty": [], "locked": ["gin"]}')]}
    assert app.web.action("bottle_lock", {"code": "gin", "on": True}, False)[0]["ok"]


def test_the_lock_of_alcohol_is_what_the_display_says(app):
    assert app.web.action("alcohol", {"on": False}, False)[1] == 504
    app.answers = {"set_no_alcohol": [("set_no_alcohol/return", "1")]}
    assert app.web.action("alcohol", {"on": False}, True)[0]["ok"] and app.web.switches()["no_alcohol"] is True
    app.web.on_mqtt(Events.TOPIC_NO_ALCOHOL + "/return", b"0")          # changed at the display
    assert app.web.switches()["no_alcohol"] is False


def test_the_flags_are_what_the_display_says(app):
    assert app.web.action("flags", {"on": True}, False)[1] == 504 and app.sent == [("set_flags", "1", False)]
    app.answers = {"set_flags": [("set_flags/return", "1")]}
    assert app.web.action("flags", {"on": True}, True)[0]["ok"] and app.web.switches()["flags"] is True
    app.answers = {"set_flags": [("set_flags/return", "0")]}
    assert app.web.action("flags", {"on": False}, False)[0]["ok"] and app.web.switches()["flags"] is False


@pytest.mark.parametrize("name,args", [("alcohol", {}), ("flags", {"on": "1"}), ("glass_check", {"on": 1}), ("cup_stop", {"grams": 15}), ("cup_stop", {"grams": True}),
                                       ("theme", {"theme": "x"}), ("theme", {"theme": []}), ("bottle_empty", {"code": "rum"}),
                                       ("bottle_lock", {"code": ["gin"], "on": True}), ("bottle_lock", {"code": "gin"})])
def test_nonsense_is_not_sent(app, name, args):
    assert app.web.action(name, args, False)[1] == 400 and not app.sent
