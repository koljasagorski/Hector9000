"""The live copy of the drink statistics in a Nextcloud folder, against a small WebDAV server."""
import base64
import csv
import io
import json
import threading
import urllib.parse
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from Hector9000 import StatsServer as SS
from Hector9000.utils import StatsShare as share
from Hector9000.utils.StatsRecorder import STALE_DOSE_S, StatsRecorder
from Hector9000.utils.StatsStore import StatsStore

T0 = 1798315000.0


class Cloud(BaseHTTPRequestHandler):
    def _answer(self):
        body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        s = self.server
        s.calls.append(self.command)
        if s.broken or self.headers["Authorization"] != "Basic " + base64.b64encode(b"Tok3n:").decode():
            code = 503
        else:
            prefix = "/public.php/webdav/"
            name = urllib.parse.unquote(self.path[len(prefix):]) if self.path.startswith(prefix) else None
            code = 201
            if self.command == "PUT" and name:
                s.files[name] = body
            elif self.command == "MOVE" and name in s.files:
                s.files[self.headers["Destination"].rsplit("/", 1)[1]] = s.files.pop(name)
            else:
                code = 404
        self.send_response(code)
        self.send_header("Content-Length", "0")
        self.end_headers()

    do_PUT = do_MOVE = _answer

    def log_message(self, *args):
        pass


@pytest.fixture
def cloud():
    server = HTTPServer(("127.0.0.1", 0), Cloud)
    server.files, server.calls, server.broken = {}, [], False
    server.link = "http://127.0.0.1:%d/s/Tok3n" % server.server_port
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield server
    server.shutdown()
    server.server_close()


@pytest.fixture
def store():
    s = StatsStore(":memory:")
    yield s
    s.close()


def make(cloud, store):
    clock = {"now": T0}
    lines = []
    s = share.StatsShare(store, lambda: {"totals": {"served": 1}}, cloud.link, log=lines.append,
                         clock=lambda: clock["now"])
    return s, clock, lines


def drink(store, ts=T0, name="Gin & Tonic", status="ok", failed=()):
    rec = StatsRecorder(store)
    rec.handle("Hector9000/event/dose", json.dumps({
        "drink_id": 3, "drink": name, "alcohol": True, "cup_ml": 400, "ts": ts, "ingredients": [
            {"code": "gin", "name": "Gin", "ml": 40, "alcohol": True},
            {"code": "tonic", "name": "Tonic Water", "ml": 120}]}), ts)
    rec.handle("Hector9000/event/dose_done", json.dumps({
        "drink_id": 3, "status": status, "duration_s": 30, "failed": list(failed), "ts": ts + 30}), ts + 30)


def table(data):
    return list(csv.DictReader(io.StringIO(data.decode("utf-8-sig")), delimiter=";"))


def test_a_drink_is_in_the_cloud_at_once_and_nothing_is_sent_without_a_reason(cloud, store):
    s, clock, _ = make(cloud, store)
    assert s.step() and table(cloud.files["getraenke.csv"]) == []
    clock["now"] += 2
    assert not s.step()
    drink(store, T0 + 10)
    assert s.step() and not s.step()
    row, = table(cloud.files["getraenke.csv"])
    assert (row["Getränk"], row["Status"], row["Menge_ml"], row["Zutaten"]) == (
        "Gin & Tonic", "fertig", "160", "Gin 40 ml, Tonic Water 120 ml")
    assert [r["Zutat"] for r in table(cloud.files["zutaten.csv"])] == ["Gin", "Tonic Water"]
    assert json.loads(cloud.files["statistik.json"])["totals"]["served"] == 1
    readme = cloud.files["Readme.md"].decode()
    assert "**1 Getränke**, davon heute 1. Ausgeschenkt: 0.2 Liter." in readme and "| Gin & Tonic | 1 |" in readme
    clock["now"] += share.REFRESH_S + 1
    assert s.step()                                   # sign of life


def test_offline_nothing_is_lost_and_the_log_stays_short(cloud, store):
    s, clock, lines = make(cloud, store)
    cloud.broken = True
    for _ in range(300):
        assert not s.step()
        clock["now"] += 2
    drink(store)
    assert 8 <= len(cloud.calls) <= 12 and len(lines) == 1 and "Tok3n" not in lines[0]
    cloud.broken = False
    clock["now"] += share.RETRY_S + 1
    assert s.step() and len(table(cloud.files["getraenke.csv"])) == 1


def test_a_new_database_puts_the_old_list_aside(cloud, store):
    cloud.files["getraenke.csv"] = b"old"
    make(cloud, store)[0].step()
    aside = [n for n in cloud.files if n.startswith("archiv-")]
    assert len(aside) == 1 and cloud.files[aside[0]] == b"old"
    make(cloud, store)[0].step()                      # restart of the service, same database
    assert len([n for n in cloud.files if n.startswith("archiv-")]) == 1


def test_failed_ingredients_and_names_that_look_like_code(cloud, store):
    drink(store, name="=1+1|<b>", status="partial", failed=["tonic"])
    make(cloud, store)[0].step()
    row, = table(cloud.files["getraenke.csv"])
    assert row["Getränk"] == "'=1+1|<b>" and row["Status"] == "unvollständig"
    assert row["Zutaten"] == "Gin 40 ml" and row["Nicht_dosiert"] == "Tonic Water"
    assert "| =1+1 b | 1 |" in cloud.files["Readme.md"].decode()


@pytest.mark.parametrize("link,base", [
    ("https://cloud.example.org/s/abC1", "https://cloud.example.org/public.php/webdav/"),
    ("https://cloud.example.org/index.php/s/abC1/", "https://cloud.example.org/public.php/webdav/"),
    ("https://example.org/next/cloud/s/abC1", "https://example.org/next/cloud/public.php/webdav/")])
def test_links(store, link, base):
    assert share.StatsShare(store, dict, link).base == base


@pytest.mark.parametrize("link", ["http://cloud.example.org/s/abc", "https://cloud.example.org/", "abc",
                                  "https://cloud.example.org/s/../x", "ftp://x/s/abc"])
def test_a_bad_link_does_not_stop_the_service(store, link):
    app = type("App", (), {"store": store, "public_stats": dict})()
    assert SS.start_share(app, {"HECTOR_SHARE_URL": link}) is None
    assert SS.start_share(app, {}) is None


def test_a_drink_survives_a_restart_of_the_service(store):
    first = StatsRecorder(store)
    first.handle("Hector9000/event/dose", '{"drink_id": 3, "drink": "Mule", "ingredients": [{"code": "gin", "ml": 40}]}', T0)
    second = StatsRecorder(store)                     # restarted while the drink is being made
    second.resume(T0 + 20)
    store.abort_running(T0 + 20, older_than=T0 + 20 - STALE_DOSE_S)
    assert second.live["state"] == "dosing"
    second.handle("Hector9000/event/dose_done", '{"drink_id": 3, "status": "ok", "duration_s": 25, "ts": %f}' % (T0 + 25), T0 + 40)
    row, = store.recent_doses()
    assert row["status"] == "ok" and row["volume_ml"] == 40 and row["ended"] == T0 + 25


def test_events_that_arrive_late_keep_their_time(store):
    drink(store, T0)
    rec = StatsRecorder(store)
    rec.handle("Hector9000/event/dose", '{"drink_id": 4, "drink": "Late", "ts": %f}' % (T0 + 100), T0 + 160)
    rec.handle("Hector9000/event/dose", '{"drink_id": 5, "drink": "Odd clock", "ts": %f}' % (T0 + 9e6), T0 + 170)
    assert [(d["drink"], d["ts"]) for d in store.recent_doses()][:2] == [("Odd clock", T0 + 170), ("Late", T0 + 100)]


def test_stats_db_is_complete_after_a_checkpoint(tmp_path):
    s = StatsStore(str(tmp_path / "stats.db"))
    drink(s)
    s.checkpoint()
    (tmp_path / "copy.db").write_bytes((tmp_path / "stats.db").read_bytes())
    s.close()
    copy = StatsStore(str(tmp_path / "copy.db"))
    assert copy.recent_doses()[0]["drink"] == "Gin & Tonic"
    copy.close()


def test_a_broken_message_cannot_block_the_upload(cloud, store):
    rec = StatsRecorder(store)
    rec.handle("Hector9000/event/dose", r'{"drink_id": 3, "drink": "A\ud800", "cup_ml": 400, "ingredients": '
                                        r'[{"code": "g\udfff", "name": "\ud800", "ml": 40}]}', T0)
    rec.handle("Hector9000/event/dose_done", '{"status": "ok", "duration_s": 1e999, "failed": [NaN]}', T0 + 9)
    drink(store, T0 + 20)
    s, _, lines = make(cloud, store)
    assert s.step(), lines
    first, second = table(cloud.files["getraenke.csv"])
    assert first["Status"] == "fertig" and first["Dauer_s"] == "9" and second["Getränk"] == "Gin & Tonic"
