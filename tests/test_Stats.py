import json
import sqlite3
import time
from datetime import datetime, timedelta, timezone

import pytest

from Hector9000.utils import Events
from Hector9000.utils import StatsInsights as Insights
from Hector9000.utils.StatsRecorder import StatsRecorder, STALE_DOSE_S
from Hector9000.utils.StatsStore import MAX_KINDS, StatsStore, abv_for

UTC = timezone.utc


def ts(y, mo, d, h=12, mi=0):
    return datetime(y, mo, d, h, mi, tzinfo=UTC).timestamp()


@pytest.fixture
def store():
    s = StatsStore(":memory:")
    yield s
    s.close()


@pytest.fixture
def errors():
    return []


@pytest.fixture
def rec(store, errors):
    return StatsRecorder(store, on_error=lambda *a: errors.append(a))


PLAN = [{"code": "vodka", "name": "Vodka", "ml": 60, "alcohol": True},
        {"code": "oj", "name": "Orange Juice", "ml": 120, "alcohol": False}]


def start(rec, now, drink_id=4, name="Screwdriver", alcohol=True, plan=PLAN):
    rec.handle(Events.TOPIC_DOSE, Events.dose_started(drink_id, name, alcohol, 400, plan, now), now)


def done(rec, now, status="ok", failed=None, duration=21.5, drink_id=4):
    rec.handle(Events.TOPIC_DOSE_DONE, Events.dose_finished(drink_id, status, duration, failed, now), now)


# ------------------------------------------------------------------ recorder --
def test_dose_lifecycle_books_drink_and_ingredients(rec, store):
    start(rec, 1000)
    assert rec.live["state"] == "dosing" and rec.live["drink"] == "Screwdriver"
    rec.handle("Hector9000/doseDrink/progress", "50.0", 1010)
    assert rec.live["progress"] == 50
    done(rec, 1021)
    assert rec.live["state"] == "idle"
    row = store.recent_doses(1)[0]
    assert row["status"] == "ok" and row["volume_ml"] == 180 and row["alcohol"] == 1
    assert row["duration_s"] == 21.5
    assert {r["code"]: r["ml"] for r in store.export_rows("ingredient_use")} == {"vodka": 60, "oj": 120}


def test_partial_dose_only_books_what_was_dosed(rec, store):
    start(rec, 1000)
    done(rec, 1030, status="partial", failed=["vodka"])
    row = store.recent_doses(1)[0]
    assert row["status"] == "partial" and row["volume_ml"] == 120
    assert [r["code"] for r in store.export_rows("ingredient_use")] == ["oj"]


def test_failed_dose_books_no_volume(rec, store):
    start(rec, 1000)
    done(rec, 1005, status="failed")
    assert store.recent_doses(1)[0]["volume_ml"] == 0
    assert store.export_rows("ingredient_use") == []


def test_old_controller_without_events_is_still_counted(rec, store):
    rec.handle("Hector9000/get_drinks/return", json.dumps({"drinks": [{"id": 7, "name": "Tschunk"}]}), 900)
    rec.handle("Hector9000/doseDrink", b"7", 1000)
    rec.handle("Hector9000/doseDrink/progress", "end", 1030)
    row = store.recent_doses(1)[0]
    assert row["drink"] == "Tschunk" and row["status"] == "ok"
    assert rec.live["state"] == "idle"


def test_plain_request_then_structured_event_make_one_dose(rec, store):
    rec.handle("Hector9000/doseDrink", b"4", 1000)
    start(rec, 1001)
    done(rec, 1020)
    doses = store.recent_doses(10)
    assert len(doses) == 1 and doses[0]["drink"] == "Screwdriver" and doses[0]["volume_ml"] == 180


def test_progress_end_does_not_close_a_structured_dose(rec, store):
    start(rec, 1000)
    rec.handle("Hector9000/doseDrink/progress", "end", 1015)
    assert rec.session is not None            # dose_done decides (partial / failed)
    done(rec, 1016, status="partial", failed=["oj"])
    assert store.recent_doses(1)[0]["status"] == "partial"


def test_stale_dose_is_aborted_and_reported(rec, store, errors):
    start(rec, 1000)
    rec.tick(1000 + STALE_DOSE_S - 1)
    assert rec.session is not None
    rec.tick(1000 + STALE_DOSE_S + 1)
    assert rec.session is None and store.recent_doses(1)[0]["status"] == "aborted"
    assert errors and errors[0][0] == "warning" and "Screwdriver" in errors[0][2]


def test_errors_are_stored_and_forwarded(rec, store, errors):
    rec.handle(Events.TOPIC_ERROR, Events.error_event("dosing", "Flasche leer?", now=5), 5)
    assert store.recent_errors()[0]["message"] == "Flasche leer?"
    assert errors == [("error", "dosing", "Flasche leer?")]


def test_actions_become_maintenance_events(rec, store):
    for topic in ("cleanMe", "dryMe", "system/reboot", "openAllValves", "pumpValve"):
        rec.handle("Hector9000/" + topic, "true", 10)
    assert sorted(e["kind"] for e in store.recent_events()) == ["clean", "dry", "pump_valve", "reboot", "valves_open"]


def test_retained_and_foreign_messages_are_ignored(rec, store):
    rec.handle("Hector9000/cleanMe", "true", 10, retained=True)
    rec.handle("Hector9000/Hardware/cleanMe", "3", 10)
    rec.handle("other/topic", "x", 10)
    assert store.recent_events() == []


def test_hostile_payloads_do_not_raise_or_store_junk(rec, store):
    for topic, payload in [(Events.TOPIC_DOSE, "{broken"), (Events.TOPIC_DOSE, "[1]"),
                           (Events.TOPIC_DOSE_DONE, '{"status": "weird"}'),
                           (Events.TOPIC_ERROR, "x" * 10000), ("Hector9000/doseDrink", "'; DROP TABLE doses;--"),
                           ("Hector9000/doseDrink/progress", "nan"), (Events.TOPIC_DOSE, b"\xff\xfe"),
                           (Events.TOPIC_DOSE, json.dumps({"drink_id": "x"}))]:
        rec.handle(topic, payload, 10)
    assert store.recent_doses() == [] and store.recent_errors() == []
    start(rec, 20, plan=[{"code": "x", "name": "x", "ml": 99999, "alcohol": False}])
    done(rec, 30)
    assert store.recent_doses(1)[0]["volume_ml"] == 0       # absurd amounts are dropped


def test_flood_is_rate_limited(rec, store):
    for i in range(500):
        rec.handle(Events.TOPIC_ERROR, Events.error_event("spam", "x%d" % i), 100)
    assert len(store.recent_errors(1000)) == 60


def test_service_going_offline_raises_an_error(rec, errors):
    rec.handle("Hector9000/status/controller", "online", 1)
    rec.handle("Hector9000/status/controller", "offline", 2, retained=True)
    assert errors == [("error", "service", "Dienst controller ist offline")]
    assert rec.services["controller"]["state"] == "offline"


def test_new_dose_closes_a_hanging_one(rec, store):
    start(rec, 1000)
    start(rec, 1100, drink_id=5, name="Virgin Sunrise")
    statuses = sorted((d["drink"], d["status"]) for d in store.recent_doses())
    assert statuses == [("Screwdriver", "aborted"), ("Virgin Sunrise", "running")]


# ------------------------------------------------------------------ statistics --
def seed(store, entries):
    """entries: (ts, drink, alcohol, ml, status, duration)"""
    for when, drink, alcohol, ml, status, dur in entries:
        i = store.start_dose(when, 1, drink, alcohol, 400, [{"code": "x", "name": "X", "ml": ml,
                                                                "alcohol": alcohol}])
        store.finish_dose(i, when + dur, status, dur)


def test_empty_database_gives_complete_structure(store):
    s = store.public_stats(ts(2026, 11, 14), tz=UTC)
    assert s["totals"]["served"] == 0 and s["records"]["best_day"] is None
    assert len(s["by_hour_of_day"]) == 24 and len(s["heatmap"]) == 7 and len(s["by_day"]) == 60
    assert s["session"] is None and s["timing"]["avg_s"] is None
    json.dumps(s)


def test_public_stats_aggregate(store):
    base = ts(2026, 11, 13, 20)
    seed(store, [
        (base, "Mate", False, 250, "ok", 10.0),
        (base + 600, "Moscow Mule", True, 300, "ok", 20.0),
        (base + 1200, "Moscow Mule", True, 300, "ok", 30.0),
        (base + 1800, "Mate", False, 250, "partial", 15.0),
        (base + 2400, "Gin", True, 100, "failed", 5.0),
        (ts(2026, 11, 14, 21), "Mate", False, 250, "ok", 12.0),
    ])
    s = store.public_stats(ts(2026, 11, 14, 22), tz=UTC)
    t = s["totals"]
    assert (t["served"], t["ok"], t["partial"], t["failed"]) == (5, 4, 1, 1)
    assert t["volume_ml"] == 1350 and t["alcoholic"] == 2 and t["non_alcoholic"] == 3
    assert [d["name"] for d in s["by_drink"]][:2] == ["Mate", "Kyjiw Mule"]
    assert s["by_drink"][0]["count"] == 3 and s["by_drink"][0]["share"] == 60.0
    assert s["by_hour_of_day"][20] == 4 and s["by_hour_of_day"][21] == 1
    assert s["recent"]["today"] == 1 and s["recent"]["yesterday"] == 4
    assert s["records"]["best_day"]["date"] == "2026-11-13"
    assert s["records"]["streak_longest_days"] == 2 and s["records"]["streak_current_days"] == 2
    assert s["records"]["most_popular"]["name"] == "Mate"
    assert s["timing"]["min_s"] == 10.0 and s["timing"]["max_s"] == 30.0
    assert s["sessions"]["count"] == 2 and s["session"] is not None and s["session"]["count"] == 1
    assert s["by_day"][-1]["date"] == "2026-11-14" and s["by_day"][-1]["count"] == 1
    assert s["by_weekday"][4] == 4        # Friday 2026-11-13
    json.dumps(s)


def test_alcohol_estimate_uses_known_strengths(store):
    rec = StatsRecorder(store)
    start(rec, 1000)                      # 60 ml vodka (40 %) = 24 ml pure alcohol
    done(rec, 1020)
    a = store.public_stats(2000, tz=UTC)["alcohol"]
    assert a["est_pure_ml"] == 24 and a["share_pct"] == 100.0
    assert a["est_units"] == pytest.approx(24 * 0.789 / 10, abs=0.1)
    assert abv_for("rum") == 40 and abv_for("sekt") == 11 and abv_for("zzz") == 35


def test_aborted_drinks_are_consumption_but_not_alcohol_per_drink(rec, store):
    vodka = PLAN[:1]
    start(rec, 900, plan=vodka)                           # the very first drink is aborted
    step(rec, 905, "poured", 1, poured_ml=50, result="aborted")
    rec.handle(Events.TOPIC_DOSE_DONE, json.dumps({"drink_id": 4, "status": "aborted"}), 906)
    a = store.public_stats(950, tz=UTC)["alcohol"]
    assert (a["drinks"], a["est_pure_ml"], a["est_units"], a["est_per_alcoholic_drink_ml"]) == (0, 0, 0, None)
    start(rec, 1000, plan=vodka)
    done(rec, 1020)
    s = store.public_stats(2000, tz=UTC)
    a = s["alcohol"]
    assert (a["drinks"], a["est_pure_ml"], a["est_units"], a["est_per_alcoholic_drink_ml"]) == (1, 24, 1.9, 24.0)
    assert s["totals"]["volume_ml"] == 60 and [i["ml"] for i in s["by_ingredient"]] == [110]


def test_bottle_levels_need_a_refill_to_know_the_level(store):
    rec = StatsRecorder(store)
    start(rec, 1000)
    done(rec, 1020)
    before = {b["code"]: b for b in store.bottle_levels(2000)}
    assert before["vodka"]["remaining_ml"] is None and before["vodka"]["total_used_ml"] == 60
    store.refill_bottle("vodka", 1500, capacity_ml=700)
    start(rec, 1600)
    done(rec, 1620)
    after = {b["code"]: b for b in store.bottle_levels(2000)}
    assert after["vodka"]["remaining_ml"] == 640 and after["vodka"]["remaining_pct"] == 91.4
    assert after["oj"]["remaining_ml"] is None            # never refilled: unknown


def test_abort_running_on_restart(store):
    store.start_dose(100, 1, "A", False)
    assert store.abort_running(200) != []
    assert store.recent_doses(1)[0]["status"] == "aborted"


def test_export_rejects_unknown_tables(store):
    with pytest.raises(ValueError):
        store.export_rows("sqlite_master")


def test_error_notifications_are_marked_untrusted_by_the_server_wiring(tmp_path):
    import argparse
    from Hector9000 import StatsServer as SS
    app = SS.build_app(argparse.Namespace(demo=True), env={"HECTOR_STATE_DIR": str(tmp_path)})
    calls = []
    app.notifier.notify = lambda *a, **k: calls.append(k)
    app.recorder.handle(Events.TOPIC_ERROR, Events.error_event("valve", "klemmt"), 100)
    assert calls and calls[0]["untrusted"] is True


def test_learned_drink_names_are_bounded(rec):
    for batch in range(40):                 # 40 messages of 50 names, a minute apart: 2000 ids
        drinks = [{"id": batch * 50 + i, "name": "d%d" % i} for i in range(50)]
        rec.handle("Hector9000/get_drinks/return", json.dumps({"drinks": drinks}), 100 + batch * 70)
    assert len(rec.drink_names) <= 500


def test_get_drinks_flood_is_rate_limited(rec):
    for i in range(1000):
        rec.handle("Hector9000/get_drinks/return", json.dumps({"drinks": [{"id": i, "name": "x"}]}), 100)
    assert len(rec.drink_names) <= 120          # the "event" bucket


def test_prune_keeps_the_tables_within_their_caps(store, monkeypatch):
    import Hector9000.utils.StatsStore as SSt
    monkeypatch.setattr(SSt, "MAX_DOSES", 50)
    monkeypatch.setattr(SSt, "MAX_INGREDIENT_ROWS", 80)
    monkeypatch.setattr(SSt, "MAX_ERRORS", 30)
    monkeypatch.setattr(SSt, "MAX_EVENTS", 30)
    for i in range(200):
        did = store.start_dose(1000 + i, 1, "Drink", 0, 200,
                               planned=[{"code": "c", "name": "C", "ml": 10, "alcohol": False}])
        store.finish_dose(did, 1001 + i, "ok")
        store.add_error(1000 + i, "x", "error", "m%d" % i)
        store.add_event(1000 + i, "boot", "")
    store.prune(1500)
    assert store._one("SELECT COUNT(*) AS n FROM doses")["n"] == 50
    assert store._one("SELECT COUNT(*) AS n FROM ingredient_use")["n"] <= 80
    assert store._one("SELECT COUNT(*) AS n FROM errors")["n"] == 30
    assert store._one("SELECT COUNT(*) AS n FROM events")["n"] == 30
    newest = store._one("SELECT MAX(ts) AS t FROM doses")["t"]
    assert newest == 1199                         # the newest rows survive, the oldest go


# ---------------------------------------------------------------- MQTT broker exposure

def test_mqtt_exposure_reports_ports_that_answer_on_the_lan_address():
    from Hector9000.utils import SystemHealth as SH
    tried = []

    class Sock:
        def close(self):
            pass

    def connect(address, timeout):
        tried.append(address)
        if address[1] == 1883:
            return Sock()
        raise ConnectionRefusedError()

    assert SH.mqtt_exposure(["192.168.1.20", "fe80::1", "127.0.0.1"], connect=connect) == [1883]
    assert all(ip == "192.168.1.20" for ip, _ in tried)             # only the own LAN address, never loopback/IPv6

    def refuse(address, timeout):
        raise ConnectionRefusedError()

    assert SH.mqtt_exposure(["192.168.1.20"], connect=refuse) == []   # only local: good
    assert SH.mqtt_exposure([], connect=refuse) is None               # no address: cannot say
    assert SH.mqtt_exposure(["127.0.0.1", "::1"], connect=refuse) is None


def test_mqtt_exposure_is_part_of_the_overview_and_checked_rarely(tmp_path):
    import argparse
    from Hector9000 import StatsServer as SS
    app = SS.build_app(argparse.Namespace(demo=True), env={"HECTOR_STATE_DIR": str(tmp_path)})
    calls = []
    app.health = lambda: {"cpu_temp": 40.0, "load1": 0.1, "mem_pct": 10.0, "disk_pct": 10.0, "throttled": None, "uptime": 5}
    orig = SS.SystemHealth.mqtt_exposure
    SS.SystemHealth.mqtt_exposure = lambda: calls.append(1) or [9001]
    try:
        assert app.overview()["mqtt_exposed"] is None                 # not checked yet
        app.sample_health(1000.0)
        app.sample_health(1060.0)                                     # a minute later: not asked again
        assert len(calls) == 1 and app.overview()["mqtt_exposed"] == [9001]
        app.sample_health(1000.0 + SS.MQTT_CHECK_S)
        assert len(calls) == 2
    finally:
        SS.SystemHealth.mqtt_exposure = orig


# ------------------------------------------------ single pours (Hector9000/event/step) --
def step(rec, now, phase, no=0, result="ok", drink_id=4, **more):
    data = {"phase": phase, "drink_id": drink_id, "drink": "Screwdriver", "step": no, "steps": 2, "ts": now}
    if no:
        p = PLAN[no - 1]
        data.update(code=p["code"], name=p["name"], valve=no + 3, ml=p["ml"])
    if phase == "poured":
        data.update(poured_ml=p["ml"], duration_s=5.0, first_s=0.8, result=result)
    data.update(more)
    rec.handle("Hector9000/event/step", json.dumps(data), now)


def used(store):
    return {r["code"]: r["ml"] for r in store.export_rows("ingredient_use")}


def test_the_measured_amounts_are_booked(rec, store):
    start(rec, 1000)
    step(rec, 1001, "arm_out")
    step(rec, 1003, "pour", 1)
    assert rec.live["step"] == {"phase": "pour", "step": 1, "steps": 2, "name": "Vodka", "ml": 60}
    step(rec, 1008, "poured", 1, poured_ml=57)
    first, = store.export_rows("pours")                  # already stored, the drink is still running
    assert (first["code"], first["valve"], first["target_ml"], first["ml"], first["alcohol"], first["result"]) == (
        "vodka", 4, 60, 57, 1, "ok")
    step(rec, 1009, "pour", 2)
    step(rec, 1015, "poured", 2, poured_ml=124)
    step(rec, 1016, "arm_in")
    step(rec, 1017, "end", status="ok")
    done(rec, 1017)
    row, = store.recent_doses()
    assert row["status"] == "ok" and row["volume_ml"] == 181 and row["first_pour_s"] == 3.0
    assert used(store) == {"vodka": 57, "oj": 124} and rec.live["step"] is None


def test_an_aborted_drink_ends_at_once_and_books_what_ran(rec, store, errors):
    start(rec, 1000)
    step(rec, 1003, "pour", 1)
    step(rec, 1008, "poured", 1)
    step(rec, 1009, "pour", 2)
    step(rec, 1011, "poured", 2, result="aborted", poured_ml=31)
    step(rec, 1011, "aborted")
    step(rec, 1012, "arm_in")
    step(rec, 1013, "end", status="aborted")
    rec.handle(Events.TOPIC_DOSE_DONE, json.dumps({"drink_id": 4, "status": "aborted", "duration_s": 13, "ts": 1013}), 1013)
    row, = store.recent_doses()
    assert (row["status"], row["volume_ml"], row["abort_code"], row["abort_s"]) == ("aborted", 91, "oj", 11.0)
    assert used(store) == {"vodka": 60, "oj": 31} and rec.session is None
    rec.tick(1013 + STALE_DOSE_S + 1)
    assert errors == []                                   # no warning about a drink that hangs
    s = store.public_stats(2000, tz=UTC)
    assert s["totals"]["served"] == 0 and s["totals"]["aborted"] == 1 and s["totals"]["volume_ml"] == 0
    assert s["aborts"] == {"by_hand": 1, "interrupted": 0, "avg_after_s": 11.0,
                           "while": [{"name": "Orange Juice", "count": 1}]}


def test_an_abort_without_step_events_books_nothing(rec, store):
    start(rec, 1000)
    rec.handle(Events.TOPIC_DOSE_DONE, '{"drink_id": 4, "status": "aborted", "duration_s": 7}', 1007)
    row, = store.recent_doses()
    assert (row["status"], row["volume_ml"], row["abort_code"], row["abort_s"]) == ("aborted", 0, None, 7.0)
    assert used(store) == {}


def test_a_timeout_that_poured_something_counts_for_the_bottle(rec, store):
    start(rec, 1000)
    step(rec, 1030, "poured", 1, result="timeout", poured_ml=12)
    step(rec, 1040, "poured", 2)
    done(rec, 1041, status="partial", failed=["vodka"])
    assert used(store) == {"vodka": 12, "oj": 120} and store.recent_doses()[0]["volume_ml"] == 132


def test_unknown_amounts_and_missing_messages(rec, store):
    start(rec, 1000)
    step(rec, 1005, "poured", 1, poured_ml=None)          # the scale said nothing: the plan is the best guess
    done(rec, 1012)                                       # nothing was heard about the orange juice
    assert used(store) == {"vodka": 60, "oj": 120}
    assert store.export_rows("pours")[0]["ml"] is None
    start(rec, 1100)
    step(rec, 1105, "poured", 1, poured_ml=None, result="timeout")
    step(rec, 1106, "poured", 2, poured_ml=-2)            # noise of an empty scale
    done(rec, 1107, status="failed", failed=["vodka", "oj"])
    assert store.recent_doses(1)[0]["volume_ml"] == 0


def test_a_message_that_comes_twice_counts_once(rec, store):
    start(rec, 1000)
    start(rec, 1000)
    step(rec, 1008, "poured", 1)
    step(rec, 1008, "poured", 1)
    done(rec, 1020)
    done(rec, 1020)
    assert len(store.recent_doses()) == 1 and len(store.export_rows("pours")) == 1
    assert store.counters()["pour:ok"]["n"] == 1 and store.counters()["drink:ok"]["n"] == 1


def test_a_drink_that_is_announced_twice_is_one_drink(rec, store, errors):
    """The broker sends event/dose again if this service lost the connection before it could confirm it."""
    message = Events.dose_started(4, "Screwdriver", True, 400, PLAN, 1000.05)
    rec.handle("Hector9000/doseDrink", "4", 1000.1)                       # always comes first
    rec.handle(Events.TOPIC_DOSE, message, 1000.2)
    rec.handle(Events.TOPIC_DOSE, message, 1001)
    step(rec, 1008, "poured", 1)
    again = StatsRecorder(store, on_error=lambda *a: errors.append(a))    # and the same after a restart
    again.resume(1009)
    again.handle(Events.TOPIC_DOSE, message, 1009)
    step(again, 1015, "poured", 2)
    done(again, 1020)
    assert [(d["status"], d["volume_ml"]) for d in store.recent_doses()] == [("ok", 180)] and errors == []
    start(again, 1022)                                                    # the same drink once more is a new one
    done(again, 1040)
    assert len(store.recent_doses()) == 2


def test_a_restart_between_the_order_and_its_details(rec, store, errors):
    rec.handle("Hector9000/doseDrink", "4", 1000.1)
    again = StatsRecorder(store, on_error=lambda *a: errors.append(a))
    again.resume(1003)
    start(again, 1000.2)
    done(again, 1020)
    assert [(d["drink"], d["status"], d["volume_ml"]) for d in store.recent_doses()] == [("Screwdriver", "ok", 180)]
    assert errors == []


def test_steps_cannot_get_around_the_limit_for_drinks(rec, store):
    for i in range(300):                                                  # with made-up times as well
        step(rec, 1000, "poured", 1, drink_id=1 + i % 2, ts=1000 - i * 100)
    assert len(store.export_rows("doses")) == 40


def test_steps_without_the_start_of_the_drink_are_not_lost(rec, store):
    step(rec, 1000, "end", status="ok")
    assert store.recent_doses() == []                     # an end alone is no drink
    step(rec, 1005, "poured", 2)
    done(rec, 1006)
    row, = store.recent_doses()
    assert row["drink"] == "Screwdriver" and row["status"] == "ok" and row["volume_ml"] == 120


def test_broken_steps_do_no_harm(rec, store):
    start(rec, 1000)
    for bad in ({"phase": "dance"}, {"phase": "poured", "step": "x"}, {"phase": "poured", "step": 0},
                {"phase": "poured", "step": [1], "code": {}}, {"phase": ["pour"]}, {}):
        rec.handle("Hector9000/event/step", json.dumps(dict({"drink_id": 4}, **bad)), 1001)
    rec.handle("Hector9000/event/step", "[]", 1001)
    assert store.export_rows("pours") == []
    step(rec, 1005, "poured", 1, poured_ml="viel", duration_s=True, first_s=-4, valve="x", result="toll")
    p, = store.export_rows("pours")
    assert (p["ml"], p["duration_s"], p["first_s"], p["valve"], p["result"]) == (None, None, None, None, "error")


def test_a_power_cut_in_the_middle_of_a_drink_loses_nothing(tmp_path):
    path = str(tmp_path / "stats.db")
    rec = StatsRecorder(StatsStore(path))
    start(rec, 1000)
    step(rec, 1008, "poured", 1, poured_ml=58)
    # no close(): what a second connection sees is what is on the card
    after = StatsStore(path)
    assert [p["ml"] for p in after.export_rows("pours")] == [58]
    after.abort_running(9000, older_than=8000)
    row, = after.recent_doses()
    assert row["status"] == "aborted" and row["volume_ml"] == 58 and row["abort_s"] is None
    assert after.public_stats(9100, tz=UTC)["aborts"]["interrupted"] == 1


# ------------------------------------------------------------------ display and bell --
def ui(rec, now, action, detail=None, seconds=None):
    rec.handle("Hector9000/event/ui", json.dumps({"action": action, "detail": detail, "seconds": seconds}), now)


def test_display_events_are_collected_and_written_together(tmp_path):
    path = str(tmp_path / "stats.db")
    store = StatsStore(path)
    rec, other = StatsRecorder(store), StatsStore(path)
    rec.tick(1000)
    ui(rec, 1001, "wake", seconds=300)
    ui(rec, 1002, "open", "Gin & Tonic")
    assert other.recent_ui() == []
    rec.tick(1005)
    assert other.recent_ui() == []                        # still waiting, that saves the SD card
    rec.tick(1016)
    assert [e["action"] for e in other.recent_ui()] == ["open", "wake"]
    ui(rec, 1017, "order", "Gin & Tonic", 6.5)
    start(rec, 1018)                                      # travels with the next commit
    assert other.recent_ui(1)[0]["seconds"] == 6.5


def test_display_events_keep_no_private_text(rec, store):
    ui(rec, 1, "denied", "hunter2", 3)
    ui(rec, 2, "theme", "<script>alert(1)</script>")
    ui(rec, 3, "keylogger", "x")
    ui(rec, 4, "open", "x" * 5000)                        # longer than a message may be
    ui(rec, 5, "open", "y" * 300)
    ui(rec, 6, "wake", seconds=-5)
    store.flush()
    assert [(e["action"], e["detail"], e["seconds"]) for e in reversed(store.recent_ui())] == [
        ("denied", None, 3), ("theme", None, None), ("open", "y" * 100, None), ("wake", None, None)]
    assert "hunter2" not in json.dumps([store.export_rows(t) for t in ("ui_events", "counters", "events")])


def test_display_statistics(rec, store):
    for i in range(4):
        ui(rec, 100 + i, "open", "Gin & Tonic")
    ui(rec, 105, "order", "Gin & Tonic", 8)
    ui(rec, 106, "order", "Gin & Tonic", 4)
    ui(rec, 107, "back", "Gin & Tonic", 3)
    ui(rec, 108, "lang", "en")
    ui(rec, 109, "calm", "on")
    ui(rec, 110, "bell")
    rec.handle("Hector9000/ring", "manual", 110)
    rec.handle("Hector9000/ring", "1", 111)
    rec.handle("Hector9000/ring", "1", 112, retained=True)
    store.flush()
    s = store.public_stats(200, tz=UTC)
    d, gin = s["display"], s["drinks"][0]
    assert (d["opened"], d["ordered"], d["conversion_pct"], d["decide_avg_s"], d["look_avg_s"]) == (4, 2, 50.0, 6.0, 3.0)
    assert (d["bell_manual"], d["bell_party"], d["languages"], d["calm"]) == (1, 1, {"en": 1}, {"on": 1})
    assert (gin["name"], gin["conversion_pct"], gin["decide_s"], gin["avg_s"]) == ("Gin & Tonic", 50.0, 6.0, None)
    assert sum(d["by_hour"]) == d["touches"] == 10


def test_a_flood_of_taps_is_limited_and_does_not_push_out_maintenance(rec, store):
    rec.handle("Hector9000/cleanMe", "true", 1)
    for i in range(5000):
        ui(rec, 2, "page")
    for i in range(3000):
        rec.handle("Hector9000/ring", "1", 3)
    store.flush()
    assert store._one("SELECT COUNT(*) AS n FROM ui_events")["n"] == 240
    assert [e["kind"] for e in store.recent_events()] == ["clean"] and store.counters()["ring:party"]["n"] == 30


# ------------------------------------------------------------------ permanent counters --
def test_long_term_numbers_survive_the_row_limits(store, monkeypatch):
    import Hector9000.utils.StatsStore as SSt
    for name in ("MAX_DOSES", "MAX_EVENTS", "MAX_ERRORS", "MAX_POURS"):
        monkeypatch.setattr(SSt, name, 20)
    rec = StatsRecorder(store)
    for i in range(110):
        at = 100000 + i * 300
        start(rec, at)
        step(rec, at + 5, "poured", 1)
        done(rec, at + 9, status="ok")
        store.add_event(at, "doom", 60 + i)
        store.add_error(at, "x", "error", "m")
        if i % 30 == 29:
            store.prune(at + 10)
    store.prune(100000 + 110 * 300)
    s = store.public_stats(140000, tz=UTC)
    assert len(store.export_rows("doses")) == 20 and s["totals"]["served"] == 20
    assert s["lifetime"] == {"served": 110, "liters": 19.8}
    assert s["doom"] == {"plays": 110, "seconds": sum(range(60, 170)), "longest_s": 169}
    assert s["errors"]["total"] == 110
    assert [(m["n"], m["ts"]) for m in s["milestones"]["reached"]] == [
        (1, 100000), (10, 102700), (50, 114700), (100, 129700)] and s["milestones"]["next"] == 250


def test_made_up_names_cannot_fill_the_counters(store):
    for i in range(3000):
        store.count(1000, "ml:%d" % i)
        store.count(1000, "ui:open:%d" % i)
    kinds = store.counters()
    assert len(kinds) == 2 * MAX_KINDS + 1 and kinds["ml:other"]["n"] == 3000 - MAX_KINDS
    store.count(1000, "ui:theme:pink")                    # every group has its own limit
    assert store.counters()["ui:theme:pink"]["n"] == 1


def test_a_flood_of_names_hurts_neither_restarts_nor_the_other_counters(tmp_path):
    path = str(tmp_path / "stats.db")
    now = 100000.0
    sizes = []
    for _ in range(3):
        store = StatsStore(path)
        store.con.execute("PRAGMA synchronous=OFF")
        sizes.append(len(store.counters()))
        rec = StatsRecorder(store)
        for i in range(60):
            now += 4
            plan = [{"code": "c%d-%d" % (now, j), "name": "x", "ml": 10, "alcohol": False} for j in range(20)]
            start(rec, now, name="d%d" % now, plan=plan)
            ui(rec, now, "open", "d%d" % now)
            done(rec, now + 1)
        store.flush()
        before = store.counters()
        store.close()
        store = StatsStore(path)
        assert store.counters() == before                 # counted again at the start: the same numbers
        store.close()
    assert sizes[2] < 2 * MAX_KINDS + 60
    store = StatsStore(path)
    rec = StatsRecorder(store)
    now += 100
    start(rec, now)                                       # what a real machine reports for the first time
    step(rec, now + 5, "poured", 1, result="timeout")
    done(rec, now + 9, status="partial", failed=["oj"])
    rec.handle("Hector9000/cleanMe", "true", now)
    rec.handle("Hector9000/ring", "manual", now)
    store.add_sample(now, 55.5, uptime=1)
    store.flush()
    s = store.public_stats(now + 10, tz=UTC)
    assert s["maintenance"]["clean"] == 1 and s["display"]["bell_manual"] == 1 and s["machine"]["temp_peak_c"] == 55.5
    assert s["lifetime"]["served"] == s["totals"]["served"] == 181
    c = store.counters()
    assert c["drink:partial"]["n"] == c["pour:timeout"]["n"] == c["up"]["n"] == 1
    total = sum(r["ml"] for r in store.export_rows("ingredient_use"))
    assert sum(v["total"] for k, v in c.items() if k.startswith("ml:")) == total     # nothing is lost, only the names
    store.close()


# ------------------------------------------------------------------ old databases --
OLD_SCHEMA = """
CREATE TABLE meta(key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE doses(id INTEGER PRIMARY KEY, ts REAL NOT NULL, ended REAL, drink_id INTEGER, drink TEXT NOT NULL,
    alcohol INTEGER NOT NULL DEFAULT 0, status TEXT NOT NULL DEFAULT 'running', cup_ml INTEGER,
    volume_ml INTEGER NOT NULL DEFAULT 0, duration_s REAL, planned TEXT, failed TEXT);
CREATE INDEX doses_ts ON doses(ts);
CREATE TABLE ingredient_use(id INTEGER PRIMARY KEY, dose_id INTEGER, ts REAL NOT NULL, code TEXT NOT NULL,
    name TEXT, ml INTEGER NOT NULL, alcohol INTEGER NOT NULL DEFAULT 0);
CREATE INDEX iu_code ON ingredient_use(code, ts);
CREATE TABLE errors(id INTEGER PRIMARY KEY, ts REAL NOT NULL, source TEXT, level TEXT, message TEXT,
    acked INTEGER NOT NULL DEFAULT 0);
CREATE INDEX errors_ts ON errors(ts);
CREATE TABLE events(id INTEGER PRIMARY KEY, ts REAL NOT NULL, kind TEXT NOT NULL, detail TEXT);
CREATE INDEX events_kind ON events(kind, ts);
CREATE TABLE samples(ts REAL PRIMARY KEY, cpu_temp REAL, load1 REAL, mem_pct REAL, disk_pct REAL,
    throttled INTEGER, uptime REAL);
CREATE TABLE bottles(code TEXT PRIMARY KEY, name TEXT, capacity_ml INTEGER NOT NULL DEFAULT 700, refilled REAL);
"""
OLD_TABLES = ("meta", "doses", "ingredient_use", "errors", "events", "samples", "bottles")


def old_database(path):
    """What the version before this one left on the device (commit 3c86ba4)."""
    con = sqlite3.connect(path)
    con.executescript(OLD_SCHEMA)
    con.execute("INSERT INTO meta VALUES('share_started', '900')")
    con.execute("INSERT INTO doses VALUES(1, 1000, 1025, 2, 'Moscow Mule', 1, 'ok', 400, 180, 25, ?, '[]')", (json.dumps(PLAN),))
    con.execute("INSERT INTO doses VALUES(2, 2000, 2025, 2, 'Kyjiw Mule', 1, 'partial', 400, 60, 25, ?, '[\"oj\"]')", (json.dumps(PLAN),))
    con.execute("INSERT INTO doses VALUES(3, 3000, NULL, 4, 'Screwdriver', 1, 'running', 400, 0, NULL, ?, NULL)", (json.dumps(PLAN),))
    con.executemany("INSERT INTO ingredient_use VALUES(?,?,?,?,?,?,?)", [
        (1, 1, 1000, "vodka", "Vodka", 60, 1), (2, 1, 1000, "oj", "Orange Juice", 120, 0), (3, 2, 2000, "vodka", "Vodka", 60, 1)])
    con.execute("INSERT INTO errors VALUES(1, 2025, 'dosing', 'error', 'leer', 0)")
    con.executemany("INSERT INTO events VALUES(?,?,?,?)", [(1, 500, "boot", ""), (2, 1500, "doom", "90"), (3, 1600, "clean", "")])
    con.executemany("INSERT INTO samples VALUES(?,?,?,?,?,?,?)", [(600, 50.0, 0.1, 30, 40, 0, 100), (660, 61.0, 0.1, 30, 40, 0, 160)])
    con.execute("INSERT INTO bottles VALUES('vodka', 'Vodka', 700, 1500)")
    con.commit()
    con.close()


def content(path):
    """The columns and rows of the old tables, whatever else there is by now."""
    con = sqlite3.connect(path)
    old = sqlite3.connect(":memory:")
    old.executescript(OLD_SCHEMA)
    out = {}
    for t in OLD_TABLES:
        cols = ", ".join(r[1] for r in old.execute("PRAGMA table_info(%s)" % t))
        where = " WHERE key != 'tracked_since'" if t == "meta" else ""
        out[t] = con.execute("SELECT %s FROM %s%s ORDER BY 1" % (cols, t, where)).fetchall()
    con.close()
    return out


def check_migrated(store):
    s = store.public_stats(4000, tz=UTC)
    assert (s["totals"]["served"], s["totals"]["volume_ml"], s["lifetime"]["served"]) == (2, 240, 2)
    assert [(d["name"], d["count"]) for d in s["by_drink"]] == [("Kyjiw Mule", 2)]        # one drink, renamed
    assert s["doom"]["seconds"] == 90 and s["maintenance"]["clean"] == 1 and s["errors"]["total"] == 1
    assert s["machine"]["temp_peak_c"] == 61.0 and s["machine"]["running_h"] is not None
    c = store.counters()
    assert (c["ml:vodka"]["n"], c["ml:vodka"]["total"], c["drink:ok"]["n"], c["up"]["total"]) == (2, 120, 1, 120)
    assert s["display"] is None and s["bottles"] == [] and s["pouring"]["count"] == 0     # nothing is made up


def test_an_old_database_is_taken_over_completely(tmp_path):
    path = str(tmp_path / "stats.db")
    old_database(path)
    before = content(path)
    for _ in range(3):                                    # every start does it again, nothing doubles
        store = StatsStore(path)
        check_migrated(store)
        store.close()
        assert content(path) == before
    rec = StatsRecorder(StatsStore(path))
    rec.resume(3010)                                      # and the drink that was running goes on
    step(rec, 3012, "poured", 1, poured_ml=59)
    done(rec, 3020, status="partial", failed=["oj"])
    assert rec.store.recent_doses(1)[0]["volume_ml"] == 59


def test_a_migration_that_was_interrupted_is_finished_at_the_next_start(tmp_path, monkeypatch):
    class PowerCut(Exception):
        pass

    real = sqlite3.connect
    for limit in range(1, 60):
        path = str(tmp_path / ("stats%d.db" % limit))
        old_database(path)
        before = content(path)
        left = [limit]

        class Fragile(sqlite3.Connection):
            def execute(self, sql, *args):
                left[0] -= 1
                if left[0] < 0:
                    raise PowerCut()
                return super().execute(sql, *args)

            def executescript(self, script):              # statement by statement, like the real thing
                for statement in script.split(";"):
                    self.execute(statement)

        monkeypatch.setattr(sqlite3, "connect", lambda p, **kw: real(p, factory=Fragile, **kw))
        try:
            StatsStore(path)
            finished = True
        except PowerCut:
            finished = False
        monkeypatch.setattr(sqlite3, "connect", real)
        store = StatsStore(path)
        check_migrated(store)
        store.close()
        assert content(path) == before, limit
        if finished:
            break
    assert finished and limit > 20                        # every point in between was tried


def test_the_old_version_can_go_on_with_the_new_database(tmp_path):
    """hector-update goes back to the version before if the new one does not come up."""
    path = str(tmp_path / "stats.db")
    old_database(path)
    StatsStore(path).close()
    con = sqlite3.connect(path)                           # the statements of the old code, word for word
    con.execute("INSERT OR REPLACE INTO samples VALUES(?,?,?,?,?,?,?)", (4000, 50.0, 0.1, 30, 40, 0, 1))
    con.execute("INSERT INTO doses(ts, drink_id, drink, alcohol, status, cup_ml, planned) VALUES(?,?,?,?, 'running', ?, ?)",
                (4000, 1, "Old", 0, 400, "[]"))
    con.execute("UPDATE doses SET ended=?, status=?, volume_ml=?, duration_s=?, failed=? WHERE id=4", (4020, "ok", 50, 20, "[]"))
    con.commit()
    con.close()
    c = StatsStore(path).counters()                       # back on the new version: the gap is closed
    assert c["drink:ok"]["n"] == 2 and c["up"]["n"] == 3


# ------------------------------------------------------------------ what follows from it --
def pour_row(at, ml=50, duration=6.0, first=1.0, result="ok"):
    return {"ts": at, "ml": ml, "duration_s": duration, "first_s": first, "result": result, "name": "Gin", "valve": 3}


def test_flow_and_the_hint_that_a_bottle_is_empty():
    usual = [pour_row(1000 - i) for i in range(20)]                # 10 ml/s
    assert Insights.flow(usual[0]) == 10.0
    assert Insights.flow(pour_row(1, result="timeout")) is None and Insights.flow(pour_row(1, ml=2)) is None
    assert Insights.bottle_hint(usual) is None and Insights.bottle_hint([]) is None
    slow = [pour_row(2000 - i, duration=16.0) for i in range(3)]
    assert Insights.bottle_hint(slow + usual) == "slow"
    assert Insights.bottle_hint(slow + usual, level_pct=80) == "clogged"
    assert Insights.bottle_hint(slow + usual, refilled=3000) is None          # a new bottle, nothing known yet
    timeout = [pour_row(2000, ml=3, result="timeout")]
    assert Insights.bottle_hint(timeout + usual) == "empty"
    assert Insights.bottle_hint(timeout + usual, level_pct=90) == "clogged"
    assert Insights.bottle_hint([pour_row(2001)] + timeout + usual) is None   # it runs again


def test_bottle_statistics(rec, store):
    for i in range(12):
        at = 1000 + i * 100
        start(rec, at)
        # 60 ml in 5 s at first, in 10 s at the end; the first drop after 0.8 s
        step(rec, at + 9, "poured", 1, poured_ml=63, duration_s=5.8 if i < 7 else 10.8)
        step(rec, at + 20, "poured", 2, result="timeout" if i == 11 else "ok", poured_ml=120 if i < 11 else 4)
        done(rec, at + 21)
    s = store.public_stats(5000, tz=UTC)
    juice, vodka = s["bottles"]
    assert (vodka["code"], vodka["valve"], vodka["pours"], vodka["timeouts"]) == ("vodka", 4, 12, 0)
    assert (vodka["accuracy_pct"], vodka["avg_diff_ml"], vodka["first_drop_s"]) == (105.0, 3.0, 0.8)
    assert vodka["flow_trend_pct"] == -50 and vodka["hint"] == "slow" and juice["hint"] == "empty"
    assert s["valves"] == [{"valve": 4, "pours": 12, "timeouts": 0, "timeout_pct": 0.0},
                           {"valve": 5, "pours": 12, "timeouts": 1, "timeout_pct": 8.3}]
    assert s["pouring"]["results"] == {"ok": 23, "timeout": 1} and s["pouring"]["first_pour_avg_s"] is not None


def test_forecast_needs_a_known_level(rec, store):
    now = 1798315000.0
    for i in range(6):
        start(rec, now - 7200 + i * 1200)
        done(rec, now - 7200 + i * 1200 + 20)
    store.refill_bottle("vodka", now - 7300, 700)
    s = store.public_stats(now)["consumption"]
    juice, vodka = s["ingredients"]
    assert len(s["days"]) == len(vodka["by_day"]) == 30 and sum(vodka["by_day"]) == vodka["ml"] == 360
    assert (vodka["remaining_ml"], vodka["drinks_left"], vodka["hours_left"]) == (340, 5, 1.9)
    assert (juice["remaining_ml"], juice["drinks_left"], juice["hours_left"], juice["active_days_left"]) == (None,) * 4


def test_order_of_drinks_pauses_and_evenings(store):
    t = 100000
    seed(store, [(t, "A", True, 100, "ok", 10), (t + 300, "B", True, 100, "ok", 10), (t + 400, "A", True, 100, "ok", 10),
                 (t + 1000, "B", True, 100, "ok", 10), (t + 90000, "A", True, 100, "ok", 10)])
    s = store.public_stats(t + 90100, tz=UTC)
    assert s["followers"][0] == {"from": "A", "to": "B", "count": 2, "share": 66.7}
    assert sum(f["count"] for f in s["followers"]) == 3                   # the next day follows nothing
    p = s["pauses"]
    assert (p["median_s"], p["shortest_s"], p["longest_dry_s"], p["longest_dry_to"]) == (300, 100, 89000, t + 90000)
    assert [(e["count"], e["different"], e["per_hour"]) for e in s["evenings"]] == [(1, 1, None), (4, 2, 14.4)]
    later = store.public_stats(t + 900000, tz=UTC)["pauses"]
    assert later["longest_dry_s"] == 810000 and later["longest_dry_to"] is None   # still going on


def test_vital_signs_are_added_up_per_day(store):
    now = 1798315000.0
    for i in range(120):
        store.add_sample(now - 7200 + i * 60, 50.0 + i / 10.0, uptime=i, wifi_dbm=-50 - i % 3, net_rx=1000, net_tx=500,
                         sd_bytes=2_000_000, problems=["undervoltage"] if i < 4 else [])
    m = store.public_stats(now)["machine"]
    assert (m["uptime_pct"], m["running_h"], m["temp_peak_c"]) == (100.0, 2.0, 61.9)
    assert (m["wifi_avg_dbm"], m["wifi_min_dbm"], m["sd_written_gb"]) == (-51, -52, 0.24)
    assert m["power_problem_min"] == {"undervoltage": 4}
    empty = StatsStore(":memory:").public_stats(now)["machine"]
    assert all(empty[k] is None for k in ("uptime_pct", "running_h", "temp_peak_c", "wifi_avg_dbm", "sd_written_gb",
                                          "sd_mb_per_day", "net_gb", "updates", "service_restarts", "power_ons"))


def test_a_day_without_power_is_seen(store):
    now = datetime(2026, 12, 26, 23, 50).timestamp()
    with store.tx():
        for minute in range(40 * 1440, 0, -1):
            at = now - minute * 60
            if datetime.fromtimestamp(at).day != 10:
                store.add_sample(at, 50.0)
    m = store.public_stats(now)["machine"]
    assert 96.0 <= m["uptime_pct"] <= 97.0                # 24 hours of 31 days


def test_crashes_and_updates_are_unknown_until_somebody_can_count_them(store):
    now = 1798315000.0
    store.add_sample(now - 60, 50.0)

    def shown():
        m = store.public_stats(now)["machine"]
        return m["updates"], m["service_restarts"]
    store.set_meta("unit_restarts", "{}")                 # systemd is there, but knows none of the services
    assert shown() == (None, None)
    store.set_meta("unit_restarts", '{"hector-server": 0}')
    store.set_meta("version_backend", "abc1234 1000")
    assert shown() == (0, 0)
    store.count(now, "restart:hector-server", 2)
    assert shown() == (0, 2)


@pytest.fixture
def berlin(monkeypatch):
    monkeypatch.setenv("TZ", "CET-1CEST,M3.5.0,M10.5.0/3")
    time.tzset()
    yield
    monkeypatch.undo()
    time.tzset()


def test_a_summer_night_stays_where_it_was_in_winter(store, berlin):
    at = datetime(2026, 7, 3, 0, 30).timestamp()
    seed(store, [(at, "A", False, 100, "ok", 10)])
    winter = datetime(2026, 12, 26, 12).timestamp()
    seed(store, [(winter - 3600, "A", False, 100, "ok", 10)])
    s = store.public_stats(winter)
    assert s["records"]["best_day"]["date"] == "2026-07-03" == store.counters()["drink:ok"]["first"]
    assert s["by_hour_of_day"][0] == 1 and s["by_hour_of_day"][11] == 1 and s["recent"]["today"] == 1
    assert s["last_24h_hourly"][-2]["count"] == 1 and s["by_day"][-1] == {"date": "2026-12-26", "count": 1, "ml": 100}


def test_the_old_name_of_a_drink_is_shown_nowhere(tmp_path):
    import Hector9000.StatsServer as SS
    from Hector9000.utils import StatsShare

    class Args:
        demo = False
    app = SS.build_app(Args, {"HECTOR_STATE_DIR": str(tmp_path), "HECTOR_ADMIN_PASSWORD": "x" * 16, "HECTOR_EXPECT_PROCESSES": ""})
    store, said = app.store, []
    now = app.clock() - 600
    store.add_error(now, "dosing", "error", "Moscow Mule: Vodka (60 ml) wurde nicht dosiert")       # an old row
    rec = app.recorder
    rec.on_error = rec.on_notice = lambda *a: said.append(a)
    rec.handle("Hector9000/get_drinks/return", json.dumps({"drinks": [{"id": 4, "name": "Moscow Mule"}]}), now)
    for i in range(3):                                                    # the second one never ends
        at = now + i * 60
        for action in ("open", "back", "order", "abort"):
            ui(rec, at, action, "Moscow Mule", 3)
        rec.handle("Hector9000/doseDrink", "4", at)
        assert rec.live["drink"] == "Kyjiw Mule"
        start(rec, at, name="Moscow Mule")
        step(rec, at + 5, "poured", 1, drink="Moscow Mule")
        rec.handle("Hector9000/event/error", json.dumps({"source": "dosing", "message": "Moscow Mule: Orange Juice (120 ml) fehlt"}), at + 6)
        if i != 1:
            done(rec, at + 20)
    store.flush()
    shown = [json.dumps(app.public_stats()), json.dumps(app.overview()), json.dumps(said, ensure_ascii=False)]
    shown += [build(store, now + 900).decode("utf-8-sig") for _, _, build in StatsShare.LISTS]
    shown.append(StatsShare.summary(store._dose_rows(), now + 900, app.public_stats()))
    assert [text for text in shown if "Moscow" in text] == []
    assert "Kyjiw Mule: Vodka (60 ml) wurde nicht dosiert" in shown[1] and "Kyjiw Mule: Orange Juice (120 ml) fehlt" in shown[2]
    store.close()


def test_both_old_names_count_as_the_new_one(store):
    for i, name in enumerate(("Moscow Mule", "Kiew Mule", "Kyjiw Mule")):
        store.finish_dose(store.start_dose(1000 + i * 60, 1, name, True, 400, PLAN), 1020 + i * 60, "ok")
    assert [(d["name"], d["count"]) for d in store.public_stats(4000, tz=UTC)["by_drink"]] == [("Kyjiw Mule", 3)]


def test_a_renamed_drink_has_its_new_name_while_it_is_made(store):
    notices = []
    rec = StatsRecorder(store, on_notice=lambda kind, text: notices.append((kind, text)))
    rec.handle("Hector9000/event/dose", json.dumps({"drink_id": 4, "drink": "Moscow Mule", "ingredients": PLAN}), 1000)
    assert rec.live["drink"] == "Kyjiw Mule"
    again = StatsRecorder(store)                         # restarted in the middle of it
    again.resume(1005)
    assert again.live["drink"] == "Kyjiw Mule"
    rec.handle("Hector9000/event/dose_done", json.dumps({"drink_id": 4, "status": "ok", "duration_s": 20}), 1020)
    assert notices == [("dose_ok", "Kyjiw Mule")]


def test_nothing_is_said_about_the_display_if_it_never_reported(rec, store):
    start(rec, 1000)
    done(rec, 1020)
    d, = store.public_stats(2000, tz=UTC)["drinks"]
    assert (d["opened"], d["ordered"], d["conversion_pct"], d["made"]) == (None, None, None, 1)


def test_an_aborted_drink_is_consumption_but_not_served_alcohol(rec, store):
    base = ts(2026, 12, 26, 20)
    start(rec, base)
    done(rec, base + 25)
    before = store.public_stats(base + 30, tz=UTC)
    for i in (1, 2):
        now = base + 100 * i
        rec.handle("Hector9000/event/step", json.dumps(dict(
            phase="pour", drink_id=4, drink="Screwdriver", step=1, steps=2, code="vodka", name="Vodka", ml=30)), now)
        rec.handle("Hector9000/event/step", json.dumps(dict(
            phase="poured", drink_id=4, drink="Screwdriver", step=1, steps=2, code="vodka", name="Vodka", ml=30,
            alcohol=True, poured_ml=20, duration_s=3, result="aborted")), now + 3)
        done(rec, now + 5, status="aborted")
    after = store.public_stats(base + 300, tz=UTC)
    assert after["alcohol"] == before["alcohol"] and after["alcohol"]["drinks"] == 1
    assert sum(i["ml"] for i in after["by_ingredient"]) == sum(i["ml"] for i in before["by_ingredient"]) + 40


def test_made_up_names_cannot_hide_the_machines_own_counters(store, monkeypatch):
    from Hector9000.utils import StatsStore as module
    monkeypatch.setattr(module, "MAX_KINDS", 20)
    for i in range(60):
        store.add_ui(1000 + i, "open", "Drink %d" % i)
    store.flush()
    store.add_event(2000, "clean")
    store.add_sample(2000, cpu_temp=50.0)
    kinds = {r["kind"] for r in store._all("SELECT kind FROM counters")}
    assert {"event:clean", "temp", "up"} <= kinds
    assert sum(k.startswith("ui:") for k in kinds) <= 21


def test_steps_cannot_start_more_drinks_than_the_dose_limit(rec, store):
    for i in range(200):
        rec.handle("Hector9000/event/step", json.dumps(dict(phase="arm_out", drink_id=1 + i % 2, drink="x")), 1000 + i / 10)
    assert store._one("SELECT COUNT(*) AS n FROM doses")["n"] <= 40


def test_old_names_are_shown_with_the_new_name(store):
    store.add_ui(1000, "open", "Moscow Mule")
    store.flush()
    assert store.recent_ui()[0]["detail"] == "Kyjiw Mule"
