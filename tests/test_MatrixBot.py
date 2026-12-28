import json
import threading
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from Hector9000 import StatsServer as SS
from Hector9000.utils import Events
from Hector9000.utils import MatrixBot as M
from Hector9000.utils import Notifier as N
from Hector9000.utils.StatsRecorder import StatsRecorder
from Hector9000.utils.StatsStore import StatsStore

ROOM, BOT, BOSS, MOD, GUEST = "!room", "@hector9000:x.org", "@boss:x.org", "@mod:y.org", "@guest:z.org"
CREATE = {"type": "m.room.create", "sender": BOSS, "content": {"room_version": "12"}}
LEVELS = {"users": {MOD: 50, GUEST: 0}, "users_default": 0}


class Server:
    """A homeserver on localhost: what the bot asks for, and what it says."""

    def __init__(self):
        self.asked, self.said, self.batches, self.fail = [], [], [], {}
        self.name, self.create, self.levels = "hector9000", CREATE, LEVELS
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _answer(self):
                url = urllib.parse.urlsplit(self.path)
                path = urllib.parse.unquote(url.path)[len("/_matrix/client/v3/"):]
                query = dict(urllib.parse.parse_qsl(url.query))
                raw = self.rfile.read(int(self.headers.get("Content-Length") or 0))
                outer.asked.append((self.command, path, query, self.headers.get("Authorization")))
                status = next((s for key, s in outer.fail.items() if key in path), 200)
                body = outer.answer(self.command, path, query, json.loads(raw or b"null")) if status == 200 else {}
                data = json.dumps(body).encode()
                self.send_response(status)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            do_GET = do_PUT = do_POST = _answer

        self.http = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.http.serve_forever, daemon=True).start()
        self.url = "http://127.0.0.1:%d" % self.http.server_port

    def answer(self, method, path, query, body):
        if path == "account/whoami":
            return {"user_id": BOT}
        if path.endswith("/displayname"):
            if method == "PUT":
                self.name = body["displayname"]
            return {"displayname": self.name}
        if path == "sync":
            if "since" not in query:       # the backlog: must never be acted on
                return batch("s0", [message("!aus", BOSS)])
            return self.batches.pop(0) if self.batches else {"next_batch": query["since"]}
        if path.endswith("/state/m.room.create"):
            assert query == {"format": "event"}
            return self.create
        if path.endswith("/state/m.room.power_levels"):
            return self.levels
        if "/send/m.room.message/" in path:
            self.said.append(body)
            return {"event_id": "$1"}
        assert path == "join/" + ROOM, path
        return {"room_id": ROOM}


def message(body, sender=GUEST, age=100, unsigned=None, origin_server_ts=None, **content):
    return {"type": "m.room.message", "sender": sender, "unsigned": unsigned or {"age": age},
            "origin_server_ts": origin_server_ts, "content": dict({"msgtype": "m.text", "body": body}, **content)}


def batch(token, events):
    return {"next_batch": token, "rooms": {"join": {ROOM: {"timeline": {"events": events}}}}}


class Clock:
    t = 1_790_000_000.0

    def __call__(self):
        return self.t


@pytest.fixture
def server():
    s = Server()
    yield s
    s.http.shutdown()


@pytest.fixture
def app(server):
    clock, published = Clock(), []
    store = StatsStore(":memory:")
    notifier = N.Notifier([N.MatrixBackend(server.url, ROOM, "secret-token", allow_http=True)], clock=clock)

    def publish(topic, payload, retained=False):
        published.append((topic, payload, retained))
        if topic == SS.TOPIC_SET_SERVICE and a.controller:          # the controller confirms
            a.on_mqtt(Events.TOPIC_SERVICE, Events.service_event(payload).encode(), clock(), True)

    a = SS.StatsApp(store, StatsRecorder(store), notifier, publish, "s3cret", clock=clock,
                    bottle_names=lambda: {"rum": "Rum", "gin": "Gin"})
    a.published, a.controller, a.service = published, True, "open"
    return a


@pytest.fixture
def bot(app):
    waits = []
    b = M.MatrixBot(app, clock=app.clock, sleep=waits.append, log=lambda text: b.logged.append(text))
    b.waits, b.logged = waits, []
    return b


@pytest.fixture
def ask(bot, server):
    """Writes into the room, returns what the bot says to it."""
    assert bot.step() == 0

    def ask(body, sender=GUEST, **more):
        before = len(server.said)
        server.batches.append(batch("s", [message(body, sender, **more)]))
        assert bot.step() == 0
        return [s["body"] for s in server.said[before:]]
    return ask


# ------------------------------------------------------------------ words --
@pytest.mark.parametrize("text,command", [
    ("!status", "status"), ("! Status", "status"), ("hector status", "status"), ("Hector9000: Statistik", "stats"),
    ("@hector9000:matrix.c3re.de status?", "status"), ("!AUS", "off"), ("!ein", "open"), ("!neustart  ja", "reboot_yes"),
    ("!kaffee", ""), ("hector ist kaputt", ""), ("status", None), ("bitte aus", None), ("hectorstatus", None),
    ("!", None), ("", None), (None, None), (7, None), ("!status " + "x" * 300, None)])
def test_only_what_is_meant_for_hector_is_a_command(text, command):
    assert M.parse(text) == command


@pytest.mark.parametrize("user,create,levels,allowed", [
    (BOSS, CREATE, LEVELS, True), (MOD, CREATE, LEVELS, True), (GUEST, CREATE, LEVELS, False),
    ("@new:x.org", CREATE, LEVELS, False), ("@new:x.org", CREATE, {"users_default": 100}, False),
    ("@co:x.org", {"sender": BOSS, "content": {"room_version": "12", "additional_creators": ["@co:x.org"]}}, {}, True),
    (BOSS, {"sender": BOSS, "content": {"room_version": "11"}}, {"users": {BOSS: 0}}, False),    # gave it away
    (BOSS, {"sender": BOSS, "content": {"room_version": "11"}}, {"users": {BOSS: 100}}, True),
    (BOSS, {"room_version": "12"}, {}, False), (BOSS, {}, {}, False),
    (MOD, CREATE, {"users": {MOD: "100"}}, False), (MOD, CREATE, {"users": {MOD: True}}, False),
    (MOD, CREATE, {"users": [MOD]}, False)])
def test_who_may_control(user, create, levels, allowed):
    assert M.may_control(user, create, levels) is allowed


# ------------------------------------------------------------------- room --
def test_begin_joins_takes_the_name_and_ignores_the_backlog(bot, server, app):
    assert bot.step() == 0
    assert server.name == "Hector9000" and server.said == [] and app.published == []
    assert ("POST", "join/" + ROOM) in [a[:2] for a in server.asked]
    assert {a[3] for a in server.asked} == {"Bearer secret-token"}
    assert bot.since == "s0" and not any("secret-token" in line for line in bot.logged)


def test_everybody_may_ask(ask, app, server):
    app.store.refill_bottle("rum", app.clock(), 700)
    app.last_health = {"uptime": 7300, "cpu_temp": 51.25}
    app.recorder.services = {"led": {"state": "offline"}, "server": {"state": "online"}}
    status = ask("!status")[0]
    assert "geöffnet" in status and "2 h 1 min" in status and "led" in status and "server" not in status
    assert "Heute: 0 Drinks" in ask("!statistik")[0]
    assert ask("!flaschen")[0].splitlines() == ["Gin: unbekannt", "Rum: ca. 700 ml von 700 ml"]
    app.empty = frozenset(["rum"])              # the scale knows better than the estimate
    assert ask("!flaschen")[0].splitlines() == ["Gin: unbekannt", "Rum: leer, bitte wechseln"]
    assert "!sperren" in ask("!hilfe")[0] and "!hilfe" in ask("!quatsch")[0]
    assert app.published == []
    assert {s["msgtype"] for s in server.said} == {"m.notice"} and all(s["m.mentions"] == {} for s in server.said)


@pytest.mark.parametrize("word", ["sperren", "entsperren", "aus", "an", "glocke", "update", "neustart", "neustart ja"])
def test_guests_control_nothing_if_only_moderators_may(ask, app, word, monkeypatch):
    monkeypatch.setenv("HECTOR_MATRIX_CONTROL", "moderators")
    assert ask("!" + word) == ["Das dürfen nur Moderatoren dieses Raums."]
    assert app.published == []


def test_everybody_in_the_room_controls(ask, app, server, monkeypatch):
    monkeypatch.delenv("HECTOR_MATRIX_CONTROL", raising=False)
    server.fail = {"m.room.power_levels": 500}          # the rights are not even asked
    assert "gesperrt" in ask("!sperren")[0] and app.service == "locked"
    assert "geöffnet" in ask("!an")[0]
    ask("!glocke")
    ask("!update")
    ask("!neustart")
    assert "neu" in ask("!neustart ja")[0]
    assert [p[0].rsplit("/", 1)[1] for p in app.published] == ["set_service", "set_service", "ring", "update", "reboot"]
    assert not any("power_levels" in a[1] for a in server.asked)


@pytest.mark.parametrize("who", [BOSS, MOD])
def test_lock_off_and_open_again(ask, app, who):
    assert "gesperrt" in ask("!sperren", who)[0] and app.service == "locked"
    assert ask("!sperren", who) == ["Ich bin schon gesperrt 🔒."]
    assert "ausgeschaltet" in ask("!aus", who)[0]
    assert "geöffnet" in ask("!an", who)[0]
    assert app.published == [("Hector9000/set_service", s, False) for s in ("locked", "off", "open")]
    assert [e["kind"] for e in app.store.recent_events(3)] == ["chat"] * 3


def test_only_what_the_controller_confirms_is_said(ask, app):
    app.controller = False
    assert "nicht bestätigt" in ask("!sperren", BOSS)[0]
    app.recorder.live = {"state": "dosing", "drink": "Mojito", "progress": 40}
    assert "wird noch fertig" in ask("!sperren", BOSS)[0]
    assert "Mojito (40 %)" in ask("!status")[0]


def test_restart_has_to_be_confirmed_by_the_same_person(ask, app):
    assert "zuerst" in ask("!neustart ja", BOSS)[0]
    assert "!neustart ja" in ask("!neustart", BOSS)[0]
    assert "zuerst" in ask("!neustart ja", MOD)[0]
    app.clock.t += M.CONFIRM_S + 1
    assert "zuerst" in ask("!neustart ja", BOSS)[0] and app.published == []
    ask("!neustart", BOSS)
    assert "neu" in ask("!neustart ja", BOSS)[0]
    assert app.published == [("Hector9000/system/reboot", "true", False)]
    assert "zuerst" in ask("!neustart ja", BOSS)[0]             # once


def test_no_restart_while_a_drink_is_made(ask, app):
    app.recorder.live = {"state": "dosing", "drink": "x", "progress": 1}
    ask("!neustart", BOSS)
    assert "zubereitet" in ask("!neustart ja", BOSS)[0] and app.published == []


def test_bell_and_update(ask, app):
    ask("!glocke", MOD)
    ask("!update", MOD)
    assert app.published == [("Hector9000/ring", "manual", False), ("Hector9000/system/update", "true", False)]


@pytest.mark.parametrize("more", [
    {"sender": BOT}, {"msgtype": "m.notice"}, {"age": 10 ** 7}, {"age": None},
    {"m.relates_to": {"rel_type": "m.replace"}}])
def test_not_a_command(ask, app, more):
    assert ask(**dict({"body": "!aus", "sender": BOSS}, **more)) == [] and app.published == []


def test_no_rights_without_an_answer_of_the_server(ask, app, server, monkeypatch):
    monkeypatch.setenv("HECTOR_MATRIX_CONTROL", "moderators")
    for part in ("m.room.create", "m.room.power_levels"):
        for status in (403, 500):
            server.fail = {part: status}
            assert "nicht prüfen" in ask("!aus", BOSS)[0]
    assert app.published == []


def test_a_flood_is_not_answered(ask, app):
    assert sum(len(ask("!hilfe")) for _ in range(20)) == M.PER_SENDER
    assert len(ask("!hilfe", BOSS)) == 1
    app.clock.t += M.WINDOW_S + 1
    assert len(ask("!hilfe")) == 1


def test_people_of_other_servers_are_heard(ask, app):
    """Synapse sends their messages without an age."""
    def say(seconds_ago):
        return ask("!status", unsigned={"membership": "join"}, origin_server_ts=int((app.clock() - seconds_ago) * 1000))
    assert len(say(1)) == 1 and len(say(-5)) == 1           # their clock may be a bit ahead
    assert say(600) == []


def test_a_message_is_never_carried_out_twice(bot, server, app):
    """Even if answering fails: the position is moved on first."""
    bot.step()
    server.batches.append(batch("s1", [message("!sperren", BOSS), None, {"type": "m.room.message"}]))
    server.fail = {"/send/": 403}
    assert bot.step() == 0 and bot.since == "s1"
    server.fail = {}
    bot.step()
    assert len(app.published) == 1


# ----------------------------------------------------------------- trouble --
def test_errors_wait_longer_and_longer_and_are_logged_once(bot, server):
    server.fail = {"sync": 502}
    assert [bot.step() for _ in range(5)] == [5, 15, 60, 300, 300]
    assert len(bot.logged) == 1
    server.fail = {}
    assert bot.step() == 0 and "connected again" in " ".join(bot.logged)


def test_wrong_token_starts_from_the_beginning(bot, server):
    bot.step()
    server.fail = {"sync": 401}
    assert bot.step() == 300 and bot.backend is None


def test_without_matrix_nothing_happens(bot, app, server):
    app.notifier.backends = []
    assert bot.step() == 10 and server.asked == []


def test_new_settings_are_used_at_once(bot, app, server):
    bot.step()
    app.notifier.backends = [N.MatrixBackend(server.url, ROOM, "other-token", allow_http=True)]
    bot.step()
    assert server.asked[-1][3] == "Bearer other-token"


def test_an_endless_answer_is_refused(server):
    server.answer = lambda *a: {"x": "y" * 1100000}
    with pytest.raises(N.TemporaryError):
        N.MatrixBackend(server.url, ROOM, "t", allow_http=True).api("GET", "sync")


@pytest.mark.parametrize("value,digits,text", [(1234.5, 1, "1.234,5"), (0, 0, "0"), (51.25, 1, "51,2")])
def test_german_numbers(value, digits, text):
    assert M.number(value, digits) == text
