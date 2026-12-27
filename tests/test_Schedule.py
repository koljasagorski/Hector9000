"""The next talks for the idle screen, against a small web server."""
import gzip
import json
import threading
import time
from email.utils import formatdate
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from Hector9000 import StatsServer as SS
from Hector9000.utils import Schedule as S

T0 = 1798383000             # 2026-12-27 15:50 in Hamburg


def talk(date, title, room="fork", **more):
    return dict({"date": date, "start": date[11:16], "duration": "00:40", "room": room, "title": title}, **more)


def plan(*talks):
    rooms = {}
    for t in talks:
        rooms.setdefault(t.get("room", "?"), []).append(t)
    return json.dumps({"schedule": {"version": "x", "conference": {
        "acronym": "40c3", "time_zone_name": "Europe/Berlin", "days": [{"index": 1, "rooms": rooms}]}}})


PLAN = plan(talk("2026-12-27T16:00:00+01:00", "Zweiter"), talk("2026-12-27T15:55:00+01:00", " Erster\n<b>Talk</b> ", "access"),
            talk("2026-12-27T11:00:00+01:00", "Vorbei"), talk("2026-12-28T00:15:00+01:00", "Nachts"))


class Web(BaseHTTPRequestHandler):
    def do_GET(self):
        s = self.server
        s.asked.append(dict(self.headers))
        same = self.headers["If-None-Match"] == s.etag
        body = b"" if same else gzip.compress(s.body.encode())
        self.send_response_only(s.code if s.code != 200 else 304 if same else 200)
        self.send_header("Date", formatdate(s.now, usegmt=True))
        self.send_header("ETag", s.etag)
        self.send_header("Content-Encoding", "gzip")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


@pytest.fixture
def web():
    server = HTTPServer(("127.0.0.1", 0), Web)
    server.asked, server.body, server.etag, server.code, server.now = [], PLAN, '"1"', 200, T0
    server.link = "http://127.0.0.1:%d/fahrplan.json" % server.server_port
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield server
    server.shutdown()
    server.server_close()


def make(web, tmp_path, now=T0, synced=None):
    said, lines, clock = [], [], {"now": now}
    s = S.Schedule(lambda topic, payload, retained: said.append((topic, json.loads(payload), retained)), str(tmp_path),
                   web.link, log=lines.append, clock=lambda: clock["now"], synced=lambda: synced)
    s.said, s.lines, s.time = said, lines, clock
    return s


def titles(s):
    return [t["title"] for t in s.said[-1][1]["talks"]]


def test_the_next_talks_in_order_without_those_that_have_started(web, tmp_path):
    s = make(web, tmp_path)
    s.step()
    topic, message, retained = s.said[-1]
    assert topic == "Hector9000/event/talks" and retained and message["event"] == "40C3" and message["at"] == T0
    assert message["talks"][0] == {"start": T0 + 300, "room": "access", "title": "Erster <b>Talk</b>"}
    assert titles(s) == ["Erster <b>Talk</b>", "Zweiter", "Nachts"]
    s.time["now"] += 300
    s.step()
    assert titles(s) == ["Zweiter", "Nachts"] and len(web.asked) == 1      # not asked again every minute


def test_asks_only_for_changes(web, tmp_path):
    s = make(web, tmp_path)
    s.step()
    s.due, s.time["now"], web.now = 0, T0 + 60, T0 + 60
    s.step()
    assert web.asked[1]["If-None-Match"] == '"1"' and len(titles(s)) == 3 and s.said[-1][1]["at"] == T0 + 60
    web.body, web.etag, s.due = plan(talk("2026-12-27T17:00:00+01:00", "Verlegt")), '"2"', 0
    s.step()
    assert titles(s) == ["Verlegt"] and s.due - time.monotonic() > S.RETRY_S


def test_without_a_network_the_last_schedule_stays_also_after_a_restart(web, tmp_path):
    make(web, tmp_path).step()
    web.code = 503
    s = make(web, tmp_path, T0 + 60, synced=True)
    s.step()
    s.due = 0
    s.step()
    assert len(titles(s)) == 3 and s.said[-1][1]["at"] == T0 and len(s.lines) == 1


def test_no_talks_as_long_as_the_clock_may_be_wrong(web, tmp_path):
    make(web, tmp_path).step()
    web.code = 503
    s = make(web, tmp_path, T0 - 7200, synced=False)
    s.step()
    assert titles(s) == []
    web.code, web.now, s.due = 200, T0, 0                # the server says it is two hours later
    s.step()
    assert titles(s) == []
    s.time["now"], s.due = T0, 0
    s.step()
    assert len(titles(s)) == 3


@pytest.mark.parametrize("body", ["", "<html>", "[]", "{}", '{"schedule": null}', plan(),
                                  '{"schedule": {"conference": {"days": [{"rooms": []}]}}}'])
def test_a_broken_answer_does_not_replace_the_schedule(web, tmp_path, body):
    s = make(web, tmp_path)
    s.step()
    web.body, web.etag, s.due = body, '"2"', 0
    s.step()
    assert len(titles(s)) == 3 and s.failing


def test_a_broken_entry_or_file_is_left_out(web, tmp_path):
    (tmp_path / S.FILE).write_text("{")
    web.body = plan(talk("2026-12-27T17:00:00+01:00", "Gut"), talk("bald", "x"), talk("2026-12-27T17:00:00", "ohne Zone"),
                    talk("2026-12-27T17:00:00+01:00", None), {"room": "fork"})
    s = make(web, tmp_path)
    s.step()
    assert titles(s) == ["Gut"]


def test_a_full_schedule_fits_into_a_message(web, tmp_path):
    web.body = plan(*[talk("2026-12-28T%02d:00:00+01:00" % (i % 24), "ü" * 500) for i in range(200)])
    s = make(web, tmp_path)
    s.step()
    assert len(titles(s)) == S.MAX_TALKS and len(s.message().encode()) < 65536


def test_after_the_congress_nothing_is_announced_and_it_asks_rarely(web, tmp_path):
    web.now = T0 + 5 * 86400
    s = make(web, tmp_path, web.now)
    s.step()
    assert titles(s) == [] and s.due - time.monotonic() > S.REFRESH_S


def test_it_can_be_switched_off(tmp_path, monkeypatch):
    class App:
        said, state_dir = [], str(tmp_path)

        def publish(self, *args):
            self.said.append(args)
    monkeypatch.setattr(S.Schedule, "run", lambda self: None)
    assert SS.start_schedule(App(), {"HECTOR_SCHEDULE_URL": "off"}) is None and App.said == [("Hector9000/event/talks", "{}", True)]
    assert SS.start_schedule(App(), {"HECTOR_SCHEDULE_URL": "file:///etc/passwd"}) is None
    assert SS.start_schedule(App(), {}).url == S.URL
