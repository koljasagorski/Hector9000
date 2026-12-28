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
from Hector9000.utils.Notifier import Notifier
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
            if name in s.locked:
                code = 423
            elif self.command == "PUT" and name:
                s.files[name] = body
                s.puts.append(name)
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
    server.files, server.calls, server.puts, server.locked, server.broken = {}, [], [], (), False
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


def say(rec, now, kind, **data):
    rec.handle("Hector9000/event/" + kind, json.dumps(dict({"drink_id": 3, "ts": now}, **data)), now)


def poured(rec, now, no, ml, result="ok"):
    code, name, plan = (("gin", "Gin", 40), ("tonic", "Tonic Water", 120))[no - 1]
    say(rec, now, "step", phase="poured", step=no, steps=2, code=code, name=name, valve=no + 4, ml=plan, poured_ml=ml,
        duration_s=5.5, first_s=0.9, result=result)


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


def test_control_characters_do_not_hide_a_formula(store):
    drink(store, name="\t=1+1\r")
    dose = store.start_dose(T0 + 100, 1, "\r=2+2", False, 400, [{"code": "x", "name": "\n=3+3", "ml": 10}])     # an older row
    store.finish_dose(dose, T0 + 120, "ok")
    cells = [c for build in (share.drinks_csv, share.ingredients_csv) for row in csv.reader(
        io.StringIO(build(store, T0 + 200).decode("utf-8-sig"), newline=""), delimiter=";") for c in row]
    assert "'=1+1" in cells and "'\r=2+2" in cells and "'\n=3+3" in cells
    assert not [c for c in cells if c[:1] in tuple("=+-@\t\r\n")]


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


# ---------------------------------------------------------------- every file --
PLAN = [{"code": "gin", "name": "Gin", "ml": 40, "alcohol": True}, {"code": "tonic", "name": "Tonic Water", "ml": 120}]


def test_every_ingredient_is_in_the_cloud_at_once(cloud, store):
    s, clock, _ = make(cloud, store)
    s.step()
    rec = StatsRecorder(store)

    def sent():
        cloud.puts.clear()
        assert s.step()
        return set(cloud.puts)

    say(rec, T0, "dose", drink="Moscow Mule", alcohol=True, cup_ml=400, ingredients=PLAN)
    assert "getraenke.csv" in sent()
    row, = table(cloud.files["getraenke.csv"])
    assert row["Status"] == "läuft" and row["Zutaten"] == "Gin 40 ml, Tonic Water 120 ml"      # the plan
    poured(rec, T0 + 9, 1, 43)
    assert sent() == {"zapfungen.csv", "tage.csv"}      # nothing new in the others (the statistics here are a stub)
    poured(rec, T0 + 15, 2, 31, "aborted")
    say(rec, T0 + 15.5, "step", phase="aborted")
    say(rec, T0 + 16, "dose_done", status="aborted", duration_s=16, failed=[])
    assert sent() >= {"getraenke.csv", "zapfungen.csv", "zutaten.csv"}

    row, = table(cloud.files["getraenke.csv"])
    assert list(row)[:11] == ["Nr", "Beginn", "Ende", "Getränk", "Alkohol", "Status", "Menge_ml", "Dauer_s", "Becher_ml",
                              "Zutaten", "Nicht_dosiert"]                # columns of the first version, in their place
    assert (row["Getränk"], row["Status"], row["Menge_ml"], row["Zutaten"]) == (
        "Kyjiw Mule", "abgebrochen", "74", "Gin 43 ml, Tonic Water 31 ml")
    assert (row["Erste_Zutat_nach_s"], row["Abgebrochen_bei"], row["Abgebrochen_nach_s"]) == ("3.5", "Tonic Water", "15.5")
    assert [(r["Zutat"], r["Menge_ml"]) for r in table(cloud.files["zutaten.csv"])] == [("Gin", "43"), ("Tonic Water", "31")]
    first, second = table(cloud.files["zapfungen.csv"])
    assert [first[k] for k in ("Getränk", "Schritt", "Zutat", "Platz", "Soll_ml", "Ist_ml", "Dauer_s", "Erster_Tropfen_s",
                               "Ergebnis")] == ["Kyjiw Mule", "1", "Gin", "5", "40", "43", "5.5", "0.9", "ok"]
    assert second["Ergebnis"] == "abgebrochen"
    assert json.loads(cloud.files["statistik.json"]) == {"totals": {"served": 1}}


def test_only_new_content_is_sent(cloud, store):
    s, clock, _ = make(cloud, store)
    drink(store)
    assert s.step() and len(cloud.puts) == 9
    for _ in range(share.REFRESH_S // 2 - 1):          # nothing happens but time passes: silence until the sign of life
        clock["now"] += 2
        assert not s.step()
    clock["now"] += 4
    cloud.puts.clear()
    assert s.step() and cloud.puts == ["statistik.json", "Readme.md"]
    store.add_ui(clock["now"], "page")                 # taps wait for the next upload
    store.flush()
    assert not s.step()
    clock["now"] += share.REFRESH_S
    cloud.puts.clear()
    assert s.step() and set(cloud.puts) == {"statistik.json", "Readme.md", "ereignisse.csv", "tage.csv"}
    clock["now"] += share.RESEND_S                     # once a day everything, whatever happened to the folder
    cloud.puts.clear()
    assert s.step() and len(cloud.puts) == 9


def test_long_lists_leave_the_machine_time_to_breathe(cloud, store, monkeypatch):
    s, clock, _ = make(cloud, store)
    ticks = iter([100.0, 100.0, 110.0] + [120.0, 151.0, 151.0, 151.0])
    monkeypatch.setattr(share.time, "monotonic", lambda: next(ticks))
    assert s.step()                                    # took 10 s
    drink(store)
    assert not s.step() and s.step()


def test_days_hours_events_and_faults(cloud, store):
    drink(store)
    rec = StatsRecorder(store)
    poured(rec, T0 + 60, 1, 12, "timeout")
    store.add_event(T0 + 100, "doom", "95")
    store.add_event(T0 + 110, "update", "backend aaa -> bbb")
    store.add_event(T0 + 120, "admin", "=secret things")
    store.add_ui(T0 + 130, "open", "Moscow Mule")
    store.add_ui(T0 + 140, "denied")
    store.count_later(T0, "ring:party")
    store.add_error(T0 + 150, "dosing", "error", "Gin fehlt")
    store.add_error(T0 + 160, "controller", "warning", "private text")
    hour = T0 // 3600 * 3600
    for minute in range(90):
        store.add_sample(hour + minute * 60, 50 + minute % 2, 0.5, 40, 20, 0, 1000, wifi_dbm=-60, sd_bytes=1000000,
                         problems=["undervoltage"] if minute == 3 else [])
    s, clock, lines = make(cloud, store)
    clock["now"] = hour + 90 * 60
    assert s.step(), lines

    day, = table(cloud.files["tage.csv"])
    assert {k: day[k] for k in ("Fertig", "Abgebrochen", "Zapfungen", "Zeitlimits", "Doom", "Doom_min", "Angesehen", "Glocke_Party",
                                "Laufzeit_h", "Temperatur_max", "WLAN_dBm", "Karte_MB", "Netz_MB", "Unterspannung_min", "Updates",
                                "Fehler", "Warnungen")} == {
        "Fertig": "1", "Abgebrochen": "0", "Zapfungen": "1", "Zeitlimits": "1", "Doom": "1", "Doom_min": "1.6", "Angesehen": "1",
        "Glocke_Party": "1", "Laufzeit_h": "1.5", "Temperatur_max": "51.0", "WLAN_dBm": "-60.0", "Karte_MB": "90.0", "Netz_MB": "",
        "Unterspannung_min": "1", "Updates": "1", "Fehler": "1", "Warnungen": "1"}
    row, = table(cloud.files["messwerte.csv"])                           # the running hour is not in it
    assert (row["Messungen"], row["Temperatur"], row["Temperatur_max"], row["WLAN_dBm"], row["Karte_MB"], row["CPU_MHz"]) == (
        "60", "50.5", "51.0", "-60.0", "60.0", "")
    events = [(r["Bereich"], r["Ereignis"], r["Details"], r["Sekunden"]) for r in table(cloud.files["ereignisse.csv"])]
    assert events == [("Maschine", "Doom", "", "95"), ("Maschine", "Update", "backend aaa -> bbb", ""), ("Maschine", "Admin", "", ""),
                      ("Display", "Getränk angesehen", "Kyjiw Mule", ""), ("Display", "falsches Kennwort", "", "")]
    assert [(r["Quelle"], r["Stufe"], r["Meldung"]) for r in table(cloud.files["stoerungen.csv"])] == [
        ("dosing", "error", "Gin fehlt"), ("controller", "warning", "")]
    everything = b"".join(cloud.files.values()).decode("utf-8", "replace")
    assert "private text" not in everything and "secret things" not in everything and "Tok3n" not in everything


def test_a_day_says_nothing_about_what_nobody_counts(store):
    drink(store)
    day, = table(share.days_csv(store, T0 + 100))
    assert (day["Updates"], day["Abstürze"], day["Doom"]) == ("", "", "0")
    store.set_meta("unit_restarts", '{"hector-server": 0}')
    store.set_meta("version_backend", "abc1234 1000")
    day, = table(share.days_csv(store, T0 + 100))
    assert (day["Updates"], day["Abstürze"]) == ("0", "0")


def test_every_kind_has_a_german_name():
    from Hector9000.utils import StatsRecorder as R
    assert set(R.ACTION_KINDS.values()) | {"boot", "power_on", "update", "doom", "service", "admin", "chat"} == set(share.EVENTS)
    assert set(share.TAPS) == set(R.UI_ACTIONS) and set(share.RESULT) == set(R.RESULTS)


def test_the_readme_tells_the_story(cloud, store):
    import time
    from Hector9000.utils.StatsDemo import seed_demo
    now = time.time()
    seed_demo(store, now)
    s = share.StatsShare(store, lambda: store.public_stats(now), cloud.link, log=print, clock=lambda: now)
    assert s.step() and len(cloud.files) == 9
    readme = cloud.files["Readme.md"].decode()
    for title in ("Rangliste", "Zuletzt", "Flaschen", "Abende", "Meilensteine", "Am Display", "Dateien"):
        assert "## " + title in readme
    assert "defekt" not in b"".join(cloud.files[n] for n in cloud.files if n.endswith(".csv")).decode("utf-8-sig")


def test_broken_records_never_block_the_others(cloud, store, monkeypatch):
    drink(store)
    drink(store, T0 + 100, name="Broken")
    drink(store, T0 + 200, name="Last")
    store._exec("UPDATE doses SET planned='{oops', ts=1e300 WHERE id=2")
    store._exec("INSERT INTO errors(ts, source, level, message) VALUES (9e99, x'00ff', NULL, 5)")
    store._exec("INSERT INTO pours(dose_id, step, ts, code, result, duration_s) VALUES (1, 1, 5, 'gin', 'ok', 'abc')")
    s, clock, lines = make(cloud, store)
    assert s.step(), lines
    rows = table(cloud.files["getraenke.csv"])
    assert [r["Getränk"] for r in rows] == ["Gin & Tonic", None, "Last"] and rows[1]["Beginn"] == "defekter Eintrag"
    assert len(cloud.files) == 9

    # a file or the statistics that cannot be made at all: said once, everything else goes
    def broken(*args):
        raise ValueError("what is this")
    monkeypatch.setattr(share, "LISTS", (("getraenke.csv", ("doses",), broken),) + share.LISTS[1:])
    s, clock, lines = make(cloud, store)
    s.stats = broken
    cloud.files.clear()
    for _ in range(3):
        clock["now"] += share.REFRESH_S
        assert s.step()
    assert set(cloud.files) == {"zapfungen.csv", "zutaten.csv", "tage.csv", "ereignisse.csv", "stoerungen.csv", "messwerte.csv", "Readme.md"}
    assert len([line for line in lines if "left out" in line]) == 2


def test_a_file_that_is_open_in_the_cloud_waits(cloud, store):
    s, clock, lines = make(cloud, store)
    s.step()
    cloud.locked = ("getraenke.csv",)
    drink(store)
    assert not s.step() and "| Gin & Tonic | 1 |" in cloud.files["Readme.md"].decode() and s.status()["failing"]
    cloud.puts.clear()
    for _ in range(share.REFRESH_S // share.RETRY_S + 5):      # open for longer than a sign of life
        clock["now"] += share.RETRY_S + 1
        assert not s.step()
    assert cloud.puts == ["statistik.json", "Readme.md"]
    cloud.locked = ()
    clock["now"] += share.RETRY_S + 1
    cloud.puts.clear()
    assert s.step() and cloud.puts[0] == "getraenke.csv" and "zutaten.csv" not in cloud.puts
    assert s.status() == {"last": clock["now"], "failing": False} and "Tok3n" not in "".join(lines)


def test_the_link_never_leaves_over_http(cloud, tmp_path, monkeypatch):
    monkeypatch.setattr(share.StatsShare, "run", lambda self: None)
    s = StatsStore(":memory:")
    app = SS.StatsApp(s, StatsRecorder(s), Notifier([]), lambda *a: None, "s3cret", health=lambda: {}, clock=lambda: T0)
    assert app.overview()["share"] is None
    SS.start_share(app, {"HECTOR_SHARE_URL": cloud.link, "HECTOR_SHARE_PASSWORD": "f0lder"})
    text = json.dumps(app.overview()) + app.route("GET", "/api/stats", {})[2].decode()
    assert '"share": {"last": null, "failing": false}' in text and "Tok3n" not in text and "f0lder" not in text
