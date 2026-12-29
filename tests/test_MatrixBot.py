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
        if not a.controller:
            return
        if topic in (SS.TOPIC_SET_SERVICE, Events.TOPIC_SET_FAULT):          # the controller confirms
            broken = Events.clean_fault(json.loads(payload), clock()) if topic == Events.TOPIC_SET_FAULT else None
            a.on_mqtt(Events.TOPIC_SERVICE, Events.service_event("locked" if broken else payload, broken or (
                a.fault if payload != "open" else None)).encode(), clock(), True)
        if topic in (M.TOPIC_BOTTLE_EMPTY, M.TOPIC_BOTTLE_LOCK, "Hector9000/bottle_refilled"):
            if topic == M.TOPIC_BOTTLE_LOCK:
                order = json.loads(payload)
                (a.bar["locked"].add if order["locked"] else a.bar["locked"].discard)(order["code"])
            else:
                (a.bar["empty"].add if topic == M.TOPIC_BOTTLE_EMPTY else a.bar["empty"].discard)(payload)
            a.on_mqtt(Events.TOPIC_BOTTLES, Events.bottles_event(
                a.bar["empty"], {2: ["Rum"]} if a.bar["empty"] | a.bar["locked"] else {}, a.bar["locked"]).encode(), clock(), True)
        if topic == M.TOPIC_ABORT:
            a.recorder.live = {"state": "idle"}
        if topic in a.replies:                      # display, hardware
            said = a.replies[topic](payload) if callable(a.replies[topic]) else a.replies[topic]
            a.on_mqtt(topic + "/return", said.encode(), clock())

    a = SS.StatsApp(store, StatsRecorder(store), notifier, publish, "s3cret", clock=clock,
                    bottle_names=lambda: {"rum": "Rum", "gin": "Gin"})
    a.published, a.controller, a.service = published, True, "open"
    a.bar, a.replies = {"empty": set(), "locked": set()}, {}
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
    ("!defekt", "defect"), ("!Defekt Pumpe klemmt", "defect"), ("!out of order", "defect"), ("!außer Betrieb", "defect"), ("!repariert", "open"),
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


@pytest.mark.parametrize("text,found", [
    ("!leer Rum", ("bottle_empty", "Rum")), ("!voll", ("bottle_full", "")), ("!Flasche sperren Weißer Rum", ("bottle_lock", "Weißer Rum")),
    ("!flasche frei rum", ("bottle_unlock", "rum")), ("!flasche rum", ("bottle", "rum")),
    ("hector text  Hallo   40C3!", ("text", "Hallo 40C3!")), ("!text", ("text", "")), ("!licht ROT", ("light", "ROT")),
    ("!alkohol aus", ("alcohol_off", "")), ("!alkohol", ("alcohol", "")), ("!abbrechen!", ("abort", "")),
    ("!karte", ("menu", "")), ("!status jetzt", ("", "")), ("!ausschenken Mojito", ("", "")), ("!pumpen 3", ("", ""))])
def test_commands_with_something_behind_them(text, found):
    assert M.split(text) == found


@pytest.mark.parametrize("said,found", [
    ("Rum", "rum"), ("rum.", "rum"), ("WODKA", "vodka"), ("vod", "vodka"), ("Weißer", "wrum"), ("wrum", "wrum"),
    ("", None), ("Bier", None), ("v", None)])
def test_which_bottle_is_meant(said, found):
    names = {"rum": "Rum", "vodka": "Vodka", "wrum": "Weißer Rum", "vanille": "Vanillesirup"}
    code, why = M.find_bottle(said, names)
    assert code == found and (code or "Rum" in why)


@pytest.mark.parametrize("said,text", [
    ("Hallo 40C3", "Hallo 40C3"), ("  Hallo\n\t40C3 \u202e", "Hallo 40C3"), ("<b>Hi</b> <script>", "<b>Hi</b> <script>"),
    ("x" * 61, None), ("", None), ("\u200b\u0007", None), ("geh auf https://x.y", None), ("www.evil.example", None),
    ("evil.de gewinnt", None)])
def test_text_for_the_display(said, text):
    assert M.clean_text(said)[0] == text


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


# ------------------------------------------------------------- more commands --
MODERATED = ["abbrechen", "alkohol aus", "alkohol an", "flasche sperren Rum", "flasche frei Rum", "text Hallo", "menü"]


@pytest.mark.parametrize("word", MODERATED)
def test_guests_never_do_what_is_for_moderators(ask, app, word, monkeypatch):
    monkeypatch.delenv("HECTOR_MATRIX_CONTROL", raising=False)
    app.recorder.live = {"state": "dosing", "drink": "Mojito", "progress": 40}
    assert ask("!" + word) == ["Das dürfen nur Moderatoren dieses Raums."]
    assert app.published == [] and app.chat_text is None


def test_open_lets_everybody_do_everything(ask, app, monkeypatch):
    monkeypatch.setenv("HECTOR_MATRIX_CONTROL", "open")
    assert "gesperrt" in ask("!flasche sperren Rum")[0] and app.locked == {"rum"}


@pytest.mark.parametrize("word", ["leer Rum", "voll Rum", "licht rot"])
def test_moderators_only_covers_the_new_commands(ask, app, word, monkeypatch):
    monkeypatch.setenv("HECTOR_MATRIX_CONTROL", "moderators")
    assert ask("!" + word) == ["Das dürfen nur Moderatoren dieses Raums."] and app.published == []


def test_abort_only_stops_a_drink_that_is_made(ask, app):
    assert ask("!abbrechen", MOD) == ["Ich mixe gerade nichts."] and app.published == []
    app.recorder.live = {"state": "dosing", "drink": "Mojito", "progress": 40}
    assert "Mojito ist abgebrochen" in ask("!stopp", MOD)[0]
    assert app.published == [("Hector9000/abort", "1", False)]
    app.controller, app.recorder.live = False, {"state": "dosing", "drink": "Mojito", "progress": 40}
    assert "nicht bestätigt" in ask("!abbrechen", BOSS)[0]


def test_bottles_empty_full_locked(ask, app):
    app.store.refill_bottle("rum", app.clock() - 5, 700)
    assert "als leer gemeldet" in ask("!leer rum")[0] and app.empty == {"rum"}
    assert "schon" in ask("!leer Rum")[0]
    assert "wieder voll" in ask("!voll Rum")[0] and app.empty == frozenset()
    assert "gesperrt" in ask("!flasche sperren Rum", MOD)[0] and app.locked == {"rum"}
    assert "schon gesperrt" in ask("!flasche sperren Rum", MOD)[0]
    assert ask("!flaschen")[0].splitlines() == ["Gin: unbekannt", "Rum: ca. 700 ml von 700 ml, gesperrt 🔒"]
    assert "Gesperrt: Rum" in ask("!status")[0]
    assert "Gesperrt ist die Flasche aber noch" in ask("!voll rum")[0]
    assert "wieder frei" in ask("!flasche frei Rum", BOSS)[0] and app.locked == frozenset()
    assert [p[:2] for p in app.published] == [
        ("Hector9000/bottle_empty", "rum"), ("Hector9000/bottle_refilled", "rum"),
        ("Hector9000/bottle_lock", '{"code": "rum", "locked": true}'), ("Hector9000/bottle_refilled", "rum"),
        ("Hector9000/bottle_lock", '{"code": "rum", "locked": false}')]
    assert not any(p[2] for p in app.published)
    assert {e["kind"] for e in app.store.recent_events(9)} == {"chat"}


def test_unknown_bottles_and_a_silent_controller(ask, app):
    assert "Angeschlossen: Gin, Rum" in ask("!leer Bier")[0] and "Welche Flasche" in ask("!voll")[0]
    assert "!flasche sperren Rum" in ask("!flasche Rum")[0] and app.published == []
    app.controller = False
    assert "nicht bestätigt" in ask("!leer Gin")[0] and "nicht bestätigt" in ask("!flasche sperren Gin", MOD)[0]


def test_alcohol_is_locked_by_the_display(ask, app):
    assert "nicht geantwortet" in ask("!alkohol aus", MOD)[0] and "antwortet nicht" in ask("!alkohol")[0]
    state = {"on": "0"}

    def display(payload):
        if payload in ("0", "1"):
            state["on"] = payload
        return state["on"]
    app.replies[Events.TOPIC_NO_ALCOHOL] = display
    assert "ist frei" in ask("!alkohol")[0]
    assert "ist gesperrt" in ask("!alkohol aus", MOD)[0] and "ist gesperrt" in ask("!alkohol")[0]
    assert "ist frei" in ask("!alkohol an", BOSS)[0]
    assert [p[1] for p in app.published] == ["1", "?", "?", "1", "?", "0"]


@pytest.mark.parametrize("word", ["menü", "MENÜ!", "menu", "menue", "menu\u0308", "einstellungen"])
def test_settings_open_without_the_password(ask, app, word):
    assert "nicht geantwortet" in ask("!" + word, MOD)[0]
    for answer, text in (("busy", "Drink"), ("update", "Update"), ("open", "Menü ist offen")):
        app.replies[Events.TOPIC_OPEN_SETTINGS] = answer
        assert text in ask("!" + word, BOSS)[0]
    assert app.published == [(Events.TOPIC_OPEN_SETTINGS, "1", False)] * 4


def test_text_on_the_display_goes_away_again(ask, app):
    assert "zu lang" in ask("!text " + "x" * 70, MOD)[0] and "Adressen" in ask("!text mehr auf evil.de", MOD)[0]
    assert "!text Hallo 40C3" in ask("!text", MOD)[0] and app.published == []
    assert "Hallo <b>40C3</b>" in ask("!text Hallo  <b>40C3</b>\u202e", MOD)[0]
    assert app.published == [(Events.TOPIC_CHAT_TEXT, '{"text":"Hallo <b>40C3</b>","s":600}', True)]
    assert "Text am Display: Hallo" in ask("!status")[0]
    app.clock.t += M.TEXT_S - 1
    app.text_tick(app.clock())
    assert app.chat_text
    app.clock.t += 1
    app.text_tick(app.clock())
    assert app.chat_text is None and app.published[-1] == (Events.TOPIC_CHAT_TEXT, "", True)
    ask("!text Hi", BOSS)
    assert ask("!text aus", BOSS) == ["Der Text ist weg."] and app.published[-1] == (Events.TOPIC_CHAT_TEXT, "", True)


@pytest.mark.parametrize("said,level", [("!wichtig 1", 1), ("!Wichtig 2!", 2), ("!support level 3", 3), ("!support 1", 1),
                                        ("!wichtig level 2", 2), ("!wichtig", 0)])
def test_maintenance_page(ask, app, monkeypatch, said, level):
    monkeypatch.delenv("HECTOR_MATRIX_CONTROL", raising=False)
    assert "keine Wartungsseite" in ask("!wichtig aus")[0] and app.published == []
    told = ask(said)[0]
    assert "technische Wartung" in told and ("Support Level %d" % level in told) == bool(level)
    topic, payload, retained = app.published[-1]
    assert (topic, retained, json.loads(payload)["level"]) == (Events.TOPIC_NOTICE, True, level)
    assert "Wartungsseite" in ask("!status")[0]
    app.on_mqtt(Events.TOPIC_NOTICE, b"", app.clock())                   # "Enter" on the display
    assert app.notice is None and "Wartungsseite" not in ask("!status")[0]
    app.on_mqtt(Events.TOPIC_NOTICE, payload.encode(), app.clock(), True)    # after a restart of the service
    assert app.notice["level"] == level
    assert "wieder frei" in ask("!wichtig aus")[0] and app.published[-1] == (Events.TOPIC_NOTICE, "", True)


def test_maintenance_page_says_when_it_cannot_be_seen_yet(ask, app):
    assert "So geht es" in ask("!wichtig 4")[0] and "So geht es" in ask("!wichtig kein Eis")[0] and app.published == []
    app.recorder.live = {"state": "dosing"}
    assert "vorher noch fertig" in ask("!wichtig 1")[0]
    app.service = "off"
    assert "gerade aus" in ask("!wichtig 1")[0]


def test_light(ask, app):
    assert "Farben: rot" in ask("!licht")[0] and "Farben: rot" in ask("!licht kariert")[0] and app.published == []
    assert "eine Minute lang rot" in ask("!licht Rot")[0]
    assert ask("!licht aus") == ["Die LEDs machen wieder ihr Programm."]
    assert app.published == [("Hector9000/LEDStrip/select", "#ff0000", False), ("Hector9000/LEDStrip/deselect", "1", False)]
    app.recorder.live = {"state": "dosing", "drink": "x", "progress": 1}
    assert "mixe gerade" in ask("!licht blau")[0]
    app.recorder.live, app.service = {"state": "idle"}, "off"
    assert "ausgeschaltet" in ask("!licht blau")[0] and len(app.published) == 2


@pytest.mark.parametrize("answer,text", [("412.4", "412 g"), ("-0.3", "-0 g"), ("nan", "keinen Wert"), ("kaputt", "keinen Wert"),
                                         (None, "antwortet nicht")])
def test_scale(ask, app, answer, text):
    if answer is not None:
        app.replies[Events.TOPIC_SCALE] = answer
    assert text in ask("!waage")[0]
    app.recorder.live = {"state": "dosing", "drink": "x", "progress": 1}
    assert "beschäftigt" in ask("!waage")[0] and len(app.published) == 1


def test_menu(ask, app):
    assert "antwortet gerade nicht" in ask("!karte")[0]
    drinks = [{"name": "Mojito", "id": 1, "alcohol": True}, {"name": "Cuba Libre", "id": 2, "alcohol": True},
              {"name": "Spezi", "id": 3, "alcohol": False}, {"id": 4}, "x"]
    app.replies[Events.TOPIC_DRINKS] = json.dumps({"drinks": drinks})
    assert ask("!karte")[0].splitlines() == ["Mit Alkohol: Mojito, Cuba Libre", "Ohne Alkohol: Spezi"]
    ask("!leer Rum")
    assert ask("!karte")[0].splitlines() == ["Mit Alkohol: Mojito", "Ohne Alkohol: Spezi", "Geht gerade nicht: Cuba Libre (Rum fehlt)"]
    del app.replies[Events.TOPIC_DRINKS]            # busy with a drink: what the display was told last
    before = len(app.published)
    app.recorder.live = {"state": "dosing", "drink": "x", "progress": 1}
    assert "Mojito" in ask("!karte")[0] and len(app.published) == before
    app.replies[Events.TOPIC_DRINKS] = "{nonsense"
    app.recorder.live = {"state": "idle"}
    assert "antwortet gerade nicht" in ask("!karte")[0]


def test_talks_recent_and_errors(ask, app):
    assert "keine kommenden Talks" in ask("!fahrplan")[0]
    assert "noch nichts" in ask("!zuletzt")[0] and "Keine Fehler" in ask("!fehler")[0]
    now = app.clock()
    talks = [{"start": now - 60, "room": "Saal 1", "title": "Vorbei"}, {"start": now + 600, "room": "Saal 1", "title": "Opening"},
             {"start": "x", "title": "kaputt"}, None] + [{"start": now + 900 + n, "room": "Saal Z", "title": "T" * 200} for n in range(9)]
    app.on_mqtt(Events.TOPIC_TALKS, json.dumps({"event": "40C3", "talks": talks}).encode(), now, True)
    lines = ask("!fahrplan")[0].splitlines()
    assert len(lines) == 5 and lines[0].endswith(" Saal 1: Opening") and lines[0][2] == ":" and len(lines[1]) < 100
    app.on_mqtt(Events.TOPIC_DOSE, Events.dose_started(1, "Mojito", True, 300, [], now), now)
    app.on_mqtt(Events.TOPIC_ERROR, Events.error_event("dosing", "Mojito: Arm klemmt", now=now), now)
    assert "Mojito (läuft)" in ask("!zuletzt")[0] and "Arm klemmt" in ask("!fehler")[0]


def test_a_moved_cup_is_told_once_and_never_floods(app, server):
    sent = []
    app.notifier.notify = lambda level, text, **more: sent.append((level, text, more)) or True

    def cup(phase="cup", drink="Mojito", retained=False):
        app.on_mqtt(Events.TOPIC_STEP, Events.step_event(phase, 1, drink, 3).encode(), app.clock(), retained)
    cup("pour")
    cup(retained=True)
    assert sent == []
    for _ in range(10):                 # repeated while the machine waits
        cup()
        app.clock.t += 4
    assert len(sent) == 1 and sent[0][0] == "warning" and "Mojito" in sent[0][1] and sent[0][2]["untrusted"]
    for _ in range(3):                  # the next guests do the same
        app.clock.t += 60
        cup()
    assert len(sent) == 1
    app.clock.t += SS.CUP_MESSAGES_S
    cup(drink="x" * 300)
    assert len(sent) == 2 and "noch 3-mal" in sent[1][1] and len(sent[1][1]) < 300


# ----------------------------------------------------------- out of order --
def test_out_of_order_and_back(ask, app, monkeypatch):
    monkeypatch.delenv("HECTOR_MATRIX_CONTROL", raising=False)
    assert "Out of order" in ask("!defekt Pumpe klemmt")[0] and app.service == "locked"
    assert app.fault["reason"] == "Pumpe klemmt" and app.fault["by"] == "chat"
    assert "schon außer Betrieb" in ask("!defekt")[0]
    assert "Pumpe klemmt" in ask("!status")[0]
    assert "außer Betrieb" in ask("!sperren")[0]
    assert "geöffnet" in ask("!entsperren")[0] and app.fault is None
    assert app.notifier.queue == []                 # the bot has said it already
    assert ask("!defekt https://x.org") == ["Adressen zeige ich nicht an."] and app.fault is None
    app.recorder.live = {"state": "dosing"}
    assert "wird noch fertig" in ask("!defekt")[0]


def test_out_of_order_not_confirmed_or_not_allowed(ask, app, monkeypatch):
    app.controller = False
    assert "nicht bestätigt" in ask("!defekt")[0]
    monkeypatch.setenv("HECTOR_MATRIX_CONTROL", "moderators")
    assert ask("!defekt") == ["Das dürfen nur Moderatoren dieses Raums."]
