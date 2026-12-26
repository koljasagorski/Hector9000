#!/usr/bin/env python3
# -*- coding: utf8 -*-
##
#   StatsStore.py     SQLite store + all aggregations for the statistics pages
#
#   Own database file (stats.db) so that it never collides with h9k.db, which
#   belongs to the hardware setup (and has local edits on the Pi).
#
#   Everything that the public page shows is computed in public_stats(); the
#   admin dashboard builds on top of it (see StatsServer.py). No hardware and
#   no MQTT needed, so it is fully testable.
#
#   An existing database is extended when it is opened (see _migrate). The updater can go back to
#   an older version of this program, so the old tables must stay usable for it: new measurements
#   get new tables (samples is written by position there), doses only gets columns that may be NULL.
#

import json
import os
import re
import sqlite3
import threading
import time
from collections import Counter
from contextlib import contextmanager
from datetime import datetime, timedelta

from Hector9000.utils import StatsInsights

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS doses(
    id INTEGER PRIMARY KEY, ts REAL NOT NULL, ended REAL, drink_id INTEGER,
    drink TEXT NOT NULL, alcohol INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'running', cup_ml INTEGER,
    volume_ml INTEGER NOT NULL DEFAULT 0, duration_s REAL,
    planned TEXT, failed TEXT);
CREATE INDEX IF NOT EXISTS doses_ts ON doses(ts);
CREATE TABLE IF NOT EXISTS ingredient_use(
    id INTEGER PRIMARY KEY, dose_id INTEGER, ts REAL NOT NULL, code TEXT NOT NULL,
    name TEXT, ml INTEGER NOT NULL, alcohol INTEGER NOT NULL DEFAULT 0);
CREATE INDEX IF NOT EXISTS iu_code ON ingredient_use(code, ts);
CREATE TABLE IF NOT EXISTS errors(
    id INTEGER PRIMARY KEY, ts REAL NOT NULL, source TEXT, level TEXT,
    message TEXT, acked INTEGER NOT NULL DEFAULT 0);
CREATE INDEX IF NOT EXISTS errors_ts ON errors(ts);
CREATE TABLE IF NOT EXISTS events(
    id INTEGER PRIMARY KEY, ts REAL NOT NULL, kind TEXT NOT NULL, detail TEXT);
CREATE INDEX IF NOT EXISTS events_kind ON events(kind, ts);
CREATE TABLE IF NOT EXISTS samples(
    ts REAL PRIMARY KEY, cpu_temp REAL, load1 REAL, mem_pct REAL,
    disk_pct REAL, throttled INTEGER, uptime REAL);
CREATE TABLE IF NOT EXISTS bottles(
    code TEXT PRIMARY KEY, name TEXT, capacity_ml INTEGER NOT NULL DEFAULT 700,
    refilled REAL);
CREATE TABLE IF NOT EXISTS pours(
    id INTEGER PRIMARY KEY, dose_id INTEGER NOT NULL, step INTEGER NOT NULL, ts REAL NOT NULL,
    code TEXT NOT NULL, name TEXT, alcohol INTEGER NOT NULL DEFAULT 0, valve INTEGER,
    target_ml INTEGER, ml INTEGER, duration_s REAL, first_s REAL, result TEXT NOT NULL,
    UNIQUE(dose_id, step));
CREATE INDEX IF NOT EXISTS pours_code ON pours(code, ts);
CREATE TABLE IF NOT EXISTS ui_events(
    id INTEGER PRIMARY KEY, ts REAL NOT NULL, action TEXT NOT NULL, detail TEXT, seconds REAL);
CREATE TABLE IF NOT EXISTS vitals(
    ts REAL PRIMARY KEY, wifi_dbm REAL, net_rx INTEGER, net_tx INTEGER, sd_bytes INTEGER,
    cpu_mhz INTEGER, core_v REAL, mem_free_mb INTEGER);
CREATE TABLE IF NOT EXISTS counters(
    day TEXT NOT NULL, kind TEXT NOT NULL, n INTEGER NOT NULL DEFAULT 0, total REAL NOT NULL DEFAULT 0,
    peak REAL, PRIMARY KEY(day, kind)) WITHOUT ROWID;
"""
DOSE_COLUMNS = (("first_pour_s", "REAL"),     # order -> first ingredient runs
                ("abort_code", "TEXT"),       # ingredient that was running when somebody pressed abort
                ("abort_s", "REAL"))          # ... seconds after the order; NULL = nobody did (power cut)

# Permanent counters per day: they outlive the row limits below. What can be counted from the rows is
# counted again at every start and the larger number wins. That fills them for an old database, does no
# harm when it runs twice, and closes the gap after an older version of this program was running.
_DAY = "COALESCE(date(ts, 'unixepoch', 'localtime'), '1970-01-01')"
_DOOM_S = "CASE kind WHEN 'doom' THEN CAST(detail AS INTEGER) END"
RECOUNT = [q.format(day=_DAY, doom=_DOOM_S) for q in (
    "SELECT {day}, 'drink:' || status, COUNT(*), SUM(volume_ml), NULL FROM doses WHERE status!='running' GROUP BY 1, 2",
    "SELECT {day}, 'pour:' || result, COUNT(*), COALESCE(SUM(ml), 0), NULL FROM pours GROUP BY 1, 2",
    "SELECT {day}, 'event:' || kind, COUNT(*), COALESCE(SUM({doom}), 0), MAX({doom}) FROM events GROUP BY 1, 2",
    "SELECT {day}, 'error:' || level, COUNT(*), 0, NULL FROM errors GROUP BY 1, 2",
    "SELECT {day}, 'temp', COUNT(*), SUM(cpu_temp), MAX(cpu_temp) FROM samples WHERE cpu_temp IS NOT NULL GROUP BY 1",
    "SELECT {day}, 'up', COUNT(*), COUNT(*) * 60.0, NULL FROM samples GROUP BY 1")]
RECOUNT_ML = "SELECT {day}, 'ml:' || code, COUNT(*), SUM(ml) FROM ingredient_use GROUP BY 1, 2 ORDER BY 1, 2".format(day=_DAY)
_PEAK = "peak=MAX(COALESCE(peak, excluded.peak), COALESCE(excluded.peak, peak))"

# typical alcohol content in % vol by ingredient code / name keyword - only used
# for the "estimated alcohol" statistic, shown as an estimate everywhere
ABV_BY_KEYWORD = [
    ("vodka", 40), ("gin", 40), ("rum", 40), ("tequila", 40), ("whisk", 40),
    ("whisky", 40), ("brandy", 40), ("cognac", 40), ("korn", 32),
    ("likör", 20), ("liqueur", 20), ("aperol", 11), ("campari", 25),
    ("sekt", 11), ("prosecco", 11), ("wein", 12), ("wine", 12), ("bier", 5),
    ("beer", 5), ("vermouth", 15), ("triple", 30), ("curacao", 30),
]
DEFAULT_ALCOHOL_ABV = 35
ETHANOL_DENSITY = 0.789      # g/ml
UNIT_GRAMS = 10.0            # 1 "standard drink" (DE: 10 g pure alcohol)

SESSION_GAP_S = 2 * 3600     # a pause longer than this starts a new session
HEALTH_RETENTION_S = 30 * 86400
ERROR_RETENTION_S = 365 * 86400
# Hard caps per table (newest rows win). Years of normal use stay far below them; they only
# bite when somebody floods the (anonymous) MQTT broker, so the SD card and the RAM that
# public_stats() needs stay bounded.
MAX_DOSES = 20000
MAX_INGREDIENT_ROWS = 100000
MAX_ERRORS = 5000
MAX_EVENTS = 5000
MAX_POURS = 100000
MAX_UI_EVENTS = 20000
MAX_KINDS = 300              # names per group of counters (NAMED); a real machine has less than 100
MAX_PENDING = 200            # display events that wait in memory for the next commit
SAMPLE_S = 60                # one row in samples stands for this much running time
EXPORT_ORDER = dict({t: "ts" for t in ("doses", "ingredient_use", "pours", "errors", "events", "ui_events",
                                       "samples", "vitals")}, counters="day, kind")

COUNTED = ("ok", "partial")  # doses that count as a served drink

# counters with a name in them that came over the (anonymous) broker, and the group they belong to:
# ml:<ingredient>, ui:<action>:<detail>. All others are named by this program and never limited.
NAMED = re.compile(r"(ml|ui:[^:]+):")

# drinks that got a new name: the rows keep the old one, everything that is shown uses the new one
RENAMED = {"Moscow Mule": "Kiew Mule"}


def drink_name(name):
    return RENAMED.get(name, name)


def renamed(text):
    """The same for a message that contains the name of a drink."""
    text = text or ""
    for old, new in RENAMED.items():
        text = text.replace(old, new)
    return text


def taken(planned, pours, status, failed=()):
    """What a drink took out of the bottles: [(code, name, ml, alcohol)].

    With step events the scale decides, whatever became of the drink: aborted drinks and ingredients
    that ran into the timeout can have poured something. If the scale said nothing, a pour that ended
    well counts with the planned amount and any other with 0. Without step events (old controller, lost
    message) the plan counts, but only for drinks that were served."""
    out, seen = [], Counter()
    for p in pours:
        seen[p["code"]] += 1
        ml = p["ml"] if p["ml"] is not None else (p["target_ml"] or 0) if p["result"] == "ok" else 0
        if ml > 0:
            out.append((p["code"], p["name"], ml, p["alcohol"]))
    for p in planned if status in COUNTED else ():
        if seen[p["code"]]:
            seen[p["code"]] -= 1
        elif p["code"] not in failed:
            out.append((p["code"], p.get("name"), int(p["ml"]), 1 if p.get("alcohol") else 0))
    return out


def abv_for(code, name=""):
    text = ("%s %s" % (code, name)).lower()
    for keyword, abv in ABV_BY_KEYWORD:
        if keyword in text:
            return abv
    return DEFAULT_ALCOHOL_ABV


def percentile(values, p):
    if not values:
        return None
    ordered = sorted(values)
    k = (len(ordered) - 1) * p
    lo, hi = int(k), min(int(k) + 1, len(ordered) - 1)
    return ordered[lo] + (ordered[hi] - ordered[lo]) * (k - lo)


class StatsStore:

    def __init__(self, path=":memory:"):
        if path != ":memory:":
            os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
        self.path = path
        self.lock = threading.RLock()
        self.con = sqlite3.connect(path, check_same_thread=False)
        self.con.row_factory = sqlite3.Row
        with self.lock:
            if path != ":memory:":
                self.con.execute("PRAGMA journal_mode=WAL")
                # FULL: a drink that was recorded survives when somebody pulls the plug
                self.con.execute("PRAGMA synchronous=FULL")
            self._depth = 0
            self._pending = []            # display events, written with the next commit
            self.changes = Counter()      # table -> number of changes since the start of the program
            self._kinds, self._names = set(), Counter()      # known counters, names per group
            self._migrate()
            if not self.get_meta("tracked_since"):
                first = self._one("SELECT MIN(ts) AS ts FROM samples")["ts"]
                if first:
                    self.set_meta("tracked_since", first)

    def _migrate(self):
        """Every step can be interrupted (power cut) and is simply done again at the next start."""
        self.con.executescript(SCHEMA)
        there = {r["name"] for r in self._all("PRAGMA table_info(doses)")}
        for name, kind in DOSE_COLUMNS:
            if name not in there:
                self.con.execute("ALTER TABLE doses ADD COLUMN %s %s" % (name, kind))
        for r in self._all("SELECT DISTINCT kind FROM counters"):
            self._remember_kind(r["kind"])
        larger = " ON CONFLICT(day, kind) DO UPDATE SET n=MAX(n, excluded.n), total=MAX(total, excluded.total), " + _PEAK
        with self.tx() as con:
            for query in RECOUNT:
                con.execute("INSERT INTO counters(day, kind, n, total, peak) " + query + larger)
            used = {}
            for day, kind, n, ml in con.execute(RECOUNT_ML):         # day by day: who was there first keeps the name
                e = used.setdefault((day, self._limited(kind)), [0, 0])
                e[0], e[1] = e[0] + n, e[1] + ml
            con.executemany("INSERT INTO counters(day, kind, n, total) VALUES(?,?,?,?)" + larger,
                            [key + tuple(e) for key, e in used.items()])

    # ------------------------------------------------------------- helpers --
    @contextmanager
    def tx(self):
        """All or nothing, and one commit (one wait for the SD card) for everything inside."""
        with self.lock:
            self._depth += 1
            try:
                yield self.con
                if self._depth == 1:
                    self._write_pending()
                    self.con.commit()
            except BaseException:
                if self._depth == 1:
                    self.con.rollback()
                raise
            finally:
                self._depth -= 1

    def _exec(self, sql, args=()):
        with self.tx() as con:
            return con.execute(sql, args)

    def _remember_kind(self, kind):
        group = NAMED.match(kind)
        if group and kind not in self._kinds:
            self._names[group.group(1)] += 1
        self._kinds.add(kind)

    def _limited(self, kind):
        """Where to book it: the kind itself or, if somebody floods the broker with made-up names, what
        takes the rest of its group (None for the display: its total has a counter of its own)."""
        group = NAMED.match(kind)
        if group and kind not in self._kinds and self._names[group.group(1)] >= MAX_KINDS:
            return "ml:other" if group.group(1) == "ml" else None
        self._remember_kind(kind)
        return kind

    def count(self, ts, kind, n=1, total=0, peak=None):
        """Add to the permanent counter of that day."""
        kind = self._limited(kind)
        if kind is None:
            return
        with self.tx() as con:
            con.execute("INSERT INTO counters(day, kind, n, total, peak) VALUES(?,?,?,?,?) ON CONFLICT(day, kind) DO "
                        "UPDATE SET n=n+excluded.n, total=total+excluded.total, " + _PEAK,
                        (time.strftime("%Y-%m-%d", time.localtime(ts)), kind, n, total, peak))

    def _all(self, sql, args=()):
        with self.lock:
            return [dict(r) for r in self.con.execute(sql, args).fetchall()]

    def _one(self, sql, args=()):
        rows = self._all(sql, args)
        return rows[0] if rows else None

    def get_meta(self, key, default=None):
        row = self._one("SELECT value FROM meta WHERE key=?", (key,))
        return row["value"] if row else default

    def set_meta(self, key, value):
        self._exec("INSERT INTO meta(key,value) VALUES(?,?) "
                   "ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key, str(value)))

    def close(self):
        with self.lock:
            self.flush()
            self.con.close()

    # --------------------------------------------------------------- write --
    def start_dose(self, ts, drink_id, drink, alcohol, cup_ml=None, planned=None):
        cur = self._exec(
            "INSERT INTO doses(ts, drink_id, drink, alcohol, status, cup_ml, planned) "
            "VALUES(?,?,?,?, 'running', ?, ?)",
            (ts, drink_id, str(drink)[:100], 1 if alcohol else 0, cup_ml,
             json.dumps(planned) if planned is not None else None))
        self.changes["doses"] += 1
        return cur.lastrowid

    def update_dose_plan(self, dose_id, drink, alcohol, cup_ml, planned):
        self._exec("UPDATE doses SET drink=?, alcohol=?, cup_ml=?, planned=? WHERE id=?",
                   (str(drink)[:100], 1 if alcohol else 0, cup_ml, json.dumps(planned), dose_id))
        self.changes["doses"] += 1

    def add_pour(self, dose_id, ts, step, code, name, result, alcohol=False, valve=None, target_ml=None,
                 ml=None, duration_s=None, first_s=None, first_pour_s=None):
        """One ingredient ran. On the SD card when this returns. False = that step is known already."""
        with self.tx() as con:
            cur = con.execute(
                "INSERT OR IGNORE INTO pours(dose_id, step, ts, code, name, alcohol, valve, target_ml, ml, "
                "duration_s, first_s, result) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                (dose_id, step, ts, code, name, 1 if alcohol else 0, valve, target_ml, ml, duration_s, first_s, result))
            if not cur.rowcount:
                return False
            if first_pour_s is not None:
                con.execute("UPDATE doses SET first_pour_s=? WHERE id=? AND first_pour_s IS NULL", (first_pour_s, dose_id))
            self.count(ts, "pour:" + result, total=ml or 0)
        self.changes["pours"] += 1
        return True

    def pours_of(self, first_id, last_id=None):
        """dose id -> its pours in order, for one drink or a range of them."""
        out = {}
        for p in self._all("SELECT * FROM pours WHERE dose_id BETWEEN ? AND ? ORDER BY dose_id, step",
                           (first_id, first_id if last_id is None else last_id)):
            out.setdefault(p["dose_id"], []).append(p)
        return out

    def finish_dose(self, dose_id, ts, status, duration_s=None, failed=None, abort_s=None):
        """Close a dose and book the ingredients that really left the bottles."""
        row = self._one("SELECT * FROM doses WHERE id=?", (dose_id,))
        if not row or row["status"] != "running":
            return False
        failed = list(failed or [])
        pours = self.pours_of(dose_id).get(dose_id, [])
        used = taken(json.loads(row["planned"]) if row["planned"] else [], pours, status, failed)
        volume = sum(ml for _, _, ml, _ in used)
        abort_code = next((p["code"] for p in pours if p["result"] == "aborted"), None) if abort_s is not None else None
        with self.tx() as con:
            for code, name, ml, alcohol in used:
                con.execute("INSERT INTO ingredient_use(dose_id, ts, code, name, ml, alcohol) VALUES(?,?,?,?,?,?)",
                            (dose_id, row["ts"], code, name, ml, alcohol))
                self.count(row["ts"], "ml:" + code, total=ml)
            if duration_s is None:
                duration_s = max(0.0, ts - row["ts"])
            con.execute(
                "UPDATE doses SET ended=?, status=?, volume_ml=?, duration_s=?, failed=?, abort_code=?, abort_s=? "
                "WHERE id=?", (ts, status, volume, duration_s, json.dumps(failed), abort_code, abort_s, dose_id))
            self.count(row["ts"], "drink:" + status, total=volume)
        self.changes["doses"] += 1
        return True

    def add_error(self, ts, source, level, message):
        with self.tx() as con:
            cur = con.execute("INSERT INTO errors(ts, source, level, message) VALUES(?,?,?,?)",
                              (ts, str(source)[:50], str(level)[:20], str(message)[:300]))
            self.count(ts, "error:" + str(level)[:20])
        self.changes["errors"] += 1
        return cur.lastrowid

    def ack_errors(self, ids=None):
        with self.tx() as con:
            if ids is None:
                con.execute("UPDATE errors SET acked=1 WHERE acked=0")
            else:
                con.executemany("UPDATE errors SET acked=1 WHERE id=?", [(int(i),) for i in ids])

    def add_event(self, ts, kind, detail=""):
        seconds = int(detail) if kind == "doom" else None
        with self.tx() as con:
            con.execute("INSERT INTO events(ts, kind, detail) VALUES(?,?,?)", (ts, str(kind)[:30], str(detail)[:300]))
            self.count(ts, "event:" + str(kind)[:30], total=seconds or 0, peak=seconds)
        self.changes["events"] += 1

    def add_ui(self, ts, action, detail=None, seconds=None):
        """Something was tapped on the display. There are many of these and a lost one does not matter,
        so they wait in memory for the next commit (or flush(), every few seconds)."""
        self._later((ts, action, detail, seconds), [
            (ts, "ui:" + action, seconds or 0), (ts, "ui:%s:%s" % (action, detail), seconds or 0) if detail else None,
            (ts, time.strftime("touch:%H", time.localtime(ts)), 0) if action != "start" else None])

    def count_later(self, ts, kind):
        self._later(None, [(ts, kind, 0)])

    def _later(self, row, counts):
        with self.lock:
            self._pending.append((row, [c for c in counts if c]))
            if len(self._pending) >= MAX_PENDING:
                self.flush()

    def flush(self):
        with self.lock:
            if self._pending:
                with self.tx():
                    pass

    def _write_pending(self):
        pending, self._pending = self._pending, []
        for row, counts in pending:
            if row:
                self.con.execute("INSERT INTO ui_events(ts, action, detail, seconds) VALUES(?,?,?,?)", row)
                self.changes["ui_events"] += 1
            for ts, kind, total in counts:
                self.count(ts, kind, total=total)

    def add_sample(self, ts, cpu_temp=None, load1=None, mem_pct=None, disk_pct=None,
                   throttled=None, uptime=None, wifi_dbm=None, net_rx=None, net_tx=None, sd_bytes=None,
                   cpu_mhz=None, core_v=None, mem_free_mb=None, problems=()):
        """Once a minute. net_* and sd_bytes: since the last sample; problems: names of THROTTLE_NOW."""
        with self.tx() as con:
            con.execute("INSERT OR REPLACE INTO samples(ts, cpu_temp, load1, mem_pct, disk_pct, throttled, uptime) "
                        "VALUES(?,?,?,?,?,?,?)", (ts, cpu_temp, load1, mem_pct, disk_pct, throttled, uptime))
            con.execute("INSERT OR REPLACE INTO vitals(ts, wifi_dbm, net_rx, net_tx, sd_bytes, cpu_mhz, core_v, "
                        "mem_free_mb) VALUES(?,?,?,?,?,?,?,?)",
                        (ts, wifi_dbm, net_rx, net_tx, sd_bytes, cpu_mhz, core_v, mem_free_mb))
            con.execute("INSERT OR IGNORE INTO meta(key, value) VALUES('tracked_since', ?)", (str(ts),))
            self.count(ts, "up", total=SAMPLE_S)
            if cpu_temp is not None:
                self.count(ts, "temp", total=cpu_temp, peak=cpu_temp)
            if wifi_dbm is not None:                      # negative: the peak is the weakest signal
                self.count(ts, "wifi", total=-wifi_dbm, peak=-wifi_dbm)
            for kind, value in (("net_rx", net_rx), ("net_tx", net_tx), ("sd", sd_bytes)):
                if value:
                    self.count(ts, kind, total=value)
            for name in problems:
                self.count(ts, "power:" + name)

    def prune(self, now):
        with self.tx() as con:
            for table, age in (("samples", HEALTH_RETENTION_S), ("vitals", HEALTH_RETENTION_S),
                               ("errors", ERROR_RETENTION_S), ("events", ERROR_RETENTION_S)):
                con.execute("DELETE FROM %s WHERE ts < ?" % table, (now - age,))
            self._remember_milestones()
            self._trim("doses", MAX_DOSES)
            self._trim("ingredient_use", MAX_INGREDIENT_ROWS)
            self._trim("pours", MAX_POURS)
            self._trim("errors", MAX_ERRORS)
            self._trim("events", MAX_EVENTS)
            self._trim("ui_events", MAX_UI_EVENTS)

    def _trim(self, table, keep):
        """Keep only the newest `keep` rows (ids grow with time). Table names are constants."""
        assert table in ("doses", "ingredient_use", "pours", "errors", "events", "ui_events")
        self._exec("DELETE FROM %s WHERE id <= (SELECT MAX(id) FROM %s) - ?" % (table, table), (int(keep),))

    def _remember_milestones(self):
        """The first drinks are about to be deleted: keep their number and what is special about them."""
        gone = self._one("SELECT COUNT(*) AS n FROM doses WHERE status IN ('ok', 'partial') AND "
                         "id <= (SELECT MAX(id) FROM doses) - ?", (MAX_DOSES,))["n"]
        if gone:
            self.set_meta("milestones", json.dumps(self._milestones(self._dose_rows())))
            self.set_meta("served_before", int(self.get_meta("served_before", 0)) + gone)

    def _milestones(self, rows):
        return StatsInsights.milestones([r for r in rows if r["status"] in COUNTED],
                                        int(self.get_meta("served_before", 0)), json.loads(self.get_meta("milestones", "[]")))

    def checkpoint(self):
        """Move the write-ahead log into stats.db, so that a copy of that one file is complete."""
        with self.lock:
            self.con.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchall()

    def dose_state(self):
        """Changes whenever a drink starts or ends and with every ingredient."""
        return self.changes["doses"], self.changes["pours"]

    def running_dose(self, since):
        return self._one("SELECT * FROM doses WHERE status='running' AND ts>=? ORDER BY ts DESC LIMIT 1", (since,))

    def abort_running(self, ts, older_than=None):
        """Mark dosings that never ended (power loss, crash) as aborted."""
        sql = "SELECT id FROM doses WHERE status='running'"
        args = ()
        if older_than is not None:
            sql += " AND ts < ?"
            args = (older_than,)
        ids = [r["id"] for r in self._all(sql, args)]
        for i in ids:
            self.finish_dose(i, ts, "aborted")
        return ids

    # ------------------------------------------------------------- bottles --
    def set_bottle(self, code, capacity_ml=None, name=None):
        row = self._one("SELECT * FROM bottles WHERE code=?", (code,))
        if row is None:
            self._exec("INSERT INTO bottles(code, name, capacity_ml) VALUES(?,?,?)",
                       (code, name, int(capacity_ml or 700)))
        else:
            self._exec("UPDATE bottles SET capacity_ml=?, name=COALESCE(?, name) WHERE code=?",
                       (int(capacity_ml or row["capacity_ml"]), name, code))

    def refill_bottle(self, code, now, capacity_ml=None):
        self.set_bottle(code, capacity_ml)
        self._exec("UPDATE bottles SET refilled=? WHERE code=?", (now, code))
        self.changes["bottles"] += 1

    def bottle_levels(self, now, known=None):
        """Estimated level per bottle. Without a recorded refill the level is unknown."""
        known = dict(known or {})                     # code -> name from the hardware DB
        used_total = {r["code"]: r for r in self._all(
            "SELECT code, MAX(name) AS name, SUM(ml) AS ml, MAX(alcohol) AS alcohol "
            "FROM ingredient_use GROUP BY code")}
        bottles = {r["code"]: r for r in self._all("SELECT * FROM bottles")}
        out = []
        for code in sorted(set(known) | set(used_total) | set(bottles)):
            bottle = bottles.get(code)
            refilled = bottle["refilled"] if bottle else None
            since = self._one(
                "SELECT COALESCE(SUM(ml),0) AS ml FROM ingredient_use WHERE code=? AND ts>=?",
                (code, refilled if refilled is not None else 0))["ml"]
            capacity = bottle["capacity_ml"] if bottle else 700
            level = None
            if refilled is not None:
                level = max(0, capacity - since)
            out.append({
                "code": code,
                "name": (bottle and bottle["name"]) or known.get(code)
                        or (used_total.get(code) or {}).get("name") or code,
                "capacity_ml": capacity,
                "used_ml": int(since),
                "total_used_ml": int((used_total.get(code) or {}).get("ml") or 0),
                "refilled": refilled,
                "remaining_ml": level,
                "remaining_pct": None if level is None else round(100.0 * level / max(capacity, 1), 1),
                "alcohol": bool((used_total.get(code) or {}).get("alcohol")),
            })
        return out

    # --------------------------------------------------------------- read ---
    def recent_errors(self, limit=50, include_acked=True):
        sql = "SELECT * FROM errors %s ORDER BY ts DESC LIMIT ?" % (
            "" if include_acked else "WHERE acked=0")
        return [dict(r, message=renamed(r["message"])) for r in self._all(sql, (int(limit),))]

    def recent_events(self, limit=100):
        return self._all("SELECT * FROM events ORDER BY ts DESC LIMIT ?", (int(limit),))

    def recent_doses(self, limit=50):
        rows = self._all("SELECT * FROM doses ORDER BY ts DESC LIMIT ?", (int(limit),))
        return [dict(r, drink=drink_name(r["drink"])) for r in rows]

    def recent_pours(self, limit=50):
        rows = self._all("SELECT p.*, d.drink FROM pours p LEFT JOIN doses d ON d.id = p.dose_id "
                         "ORDER BY p.id DESC LIMIT ?", (int(limit),))
        return [dict(r, drink=drink_name(r["drink"])) for r in rows]

    def recent_ui(self, limit=50):
        rows = self._all("SELECT * FROM ui_events ORDER BY id DESC LIMIT ?", (int(limit),))
        return [dict(r, detail=drink_name(r["detail"])) for r in rows]

    def samples_since(self, since):
        return self._all("SELECT s.*, v.wifi_dbm, v.net_rx, v.net_tx, v.sd_bytes, v.cpu_mhz, v.core_v, v.mem_free_mb "
                         "FROM samples s LEFT JOIN vitals v ON v.ts = s.ts WHERE s.ts>=? ORDER BY s.ts", (since,))

    def hourly(self, until):
        """The health samples, one row per complete hour before `until`."""
        return self._all(
            "SELECT CAST(s.ts / 3600 AS INTEGER) * 3600 AS ts, COUNT(*) AS n, AVG(cpu_temp) AS temp, MAX(cpu_temp) AS temp_max, "
            "AVG(load1) AS load, MAX(load1) AS load_max, AVG(mem_pct) AS mem, MAX(mem_pct) AS mem_max, "
            "MIN(mem_free_mb) AS mem_free_min, MAX(disk_pct) AS disk, AVG(wifi_dbm) AS wifi, MIN(wifi_dbm) AS wifi_min, "
            "SUM(net_rx) AS net_rx, SUM(net_tx) AS net_tx, SUM(sd_bytes) AS sd, AVG(cpu_mhz) AS mhz, MIN(core_v) AS volt_min "
            "FROM samples s LEFT JOIN vitals v ON v.ts = s.ts WHERE s.ts < ? GROUP BY 1 ORDER BY 1", (until // 3600 * 3600,))

    def export_rows(self, table):
        if table not in EXPORT_ORDER:
            raise ValueError("unknown table")
        return self._all("SELECT * FROM %s ORDER BY %s" % (table, EXPORT_ORDER[table]))

    def each(self, table, chunk=1000):
        """Every row in the order it was written, a few at a time: the lists get long and the Pi is small."""
        assert table in ("doses", "ingredient_use", "pours", "errors", "events", "ui_events")
        last = -1
        while True:
            rows = self._all("SELECT * FROM %s WHERE id > ? ORDER BY id LIMIT ?" % table, (last, chunk))
            if not rows:
                return
            yield from rows
            last = rows[-1]["id"]

    # ---------------------------------------------------------- statistics --
    def public_stats(self, now, tz=None, health=None):
        """Everything the public page shows. Contains no secrets or personal data."""
        def local(ts):          # without tz: the offset that was valid then, not the one of today (summer time)
            return datetime.fromtimestamp(ts, tz) if tz else datetime.fromtimestamp(ts).astimezone()

        rows = self._dose_rows()
        served = [r for r in rows if r["status"] in COUNTED]
        ok_rows = [r for r in rows if r["status"] == "ok"]
        finished = [r for r in rows if r["status"] != "running"]
        failed = [r for r in rows if r["status"] == "failed"]
        aborted = [r for r in rows if r["status"] == "aborted"]
        counters = self.counters()

        volume_ml = sum(r["volume_ml"] for r in served)
        alcoholic = [r for r in served if r["alcohol"]]
        today = local(now).date()

        def count_since(seconds):
            return sum(1 for r in served if r["ts"] >= now - seconds)

        # local date and hour are the same for a whole quarter of an hour in every time zone
        quarters = {}

        # --- time distributions ------------------------------------------------
        by_hour = [0] * 24
        by_weekday = [0] * 7
        heat = [[0] * 24 for _ in range(7)]
        by_day = {}
        hour_buckets = {}
        for r in served:
            quarter = int(r["ts"] // 900)
            if quarter not in quarters:
                d = local(quarter * 900)
                quarters[quarter] = (d.date(), d.weekday(), d.hour, d.replace(minute=0))
            day, weekday, hour, full_hour = quarters[quarter]
            by_hour[hour] += 1
            by_weekday[weekday] += 1
            heat[weekday][hour] += 1
            hour_buckets[full_hour] = hour_buckets.get(full_hour, 0) + 1
            slot = by_day.setdefault(day, {"count": 0, "ml": 0, "first": r["ts"]})
            slot["count"] += 1
            slot["ml"] += r["volume_ml"]

        days60 = []
        for i in range(59, -1, -1):
            d = today - timedelta(days=i)
            slot = by_day.get(d, {"count": 0, "ml": 0})
            days60.append({"date": d.isoformat(), "count": slot["count"], "ml": slot["ml"]})

        hour_now = local(now).replace(minute=0, second=0, microsecond=0)
        last24 = []
        latest = [r["ts"] for r in served if r["ts"] >= now - 2 * 86400]
        for i in range(23, -1, -1):
            start = hour_now - timedelta(hours=i)
            lo, hi = start.timestamp(), (start + timedelta(hours=1)).timestamp()
            last24.append({"ts": lo, "count": sum(1 for t in latest if lo <= t < hi)})

        weeks = []
        monday = today - timedelta(days=today.weekday())
        for i in range(11, -1, -1):
            start = monday - timedelta(weeks=i)
            n = sum(slot["count"] for d, slot in by_day.items()
                    if start <= d < start + timedelta(days=7))
            weeks.append({"week": start.isoformat(), "count": n})

        # --- per drink / per ingredient ----------------------------------------
        drinks = {}
        for r in served:
            e = drinks.setdefault(r["drink"], {
                "name": r["drink"], "count": 0, "volume_ml": 0, "alcohol": bool(r["alcohol"]),
                "durations": [], "last_ts": 0, "first_ts": r["ts"]})
            e["count"] += 1
            e["volume_ml"] += r["volume_ml"]
            e["last_ts"] = max(e["last_ts"], r["ts"])
            if r["status"] == "ok" and r["duration_s"]:
                e["durations"].append(r["duration_s"])
        by_drink = []
        for e in drinks.values():
            durs = e.pop("durations")
            e["avg_s"] = round(sum(durs) / len(durs), 1) if durs else None
            e["share"] = round(100.0 * e["count"] / max(len(served), 1), 1)
            by_drink.append(e)
        by_drink.sort(key=lambda e: (-e["count"], e["name"]))

        ing = {}
        for u in self._all("SELECT code, name, alcohol, SUM(ml) AS ml, COUNT(*) AS uses, MAX(ts) AS last_ts "
                           "FROM ingredient_use GROUP BY code, name, alcohol ORDER BY MIN(id)"):
            e = ing.setdefault(u["code"], {
                "code": u["code"], "name": u["name"] or u["code"], "ml": 0, "uses": 0,
                "alcohol": bool(u["alcohol"]), "last_ts": 0})
            e["ml"] += u["ml"]
            e["uses"] += u["uses"]
            e["last_ts"] = max(e["last_ts"], u["last_ts"])
        by_ingredient = sorted(ing.values(), key=lambda e: -e["ml"])
        total_ing_ml = sum(e["ml"] for e in by_ingredient) or 1
        for e in by_ingredient:
            e["share"] = round(100.0 * e["ml"] / total_ing_ml, 1)

        # --- timing --------------------------------------------------------------
        durs = [r["duration_s"] for r in ok_rows if r["duration_s"]]
        timing = {
            "avg_s": round(sum(durs) / len(durs), 1) if durs else None,
            "median_s": round(percentile(durs, 0.5), 1) if durs else None,
            "p90_s": round(percentile(durs, 0.9), 1) if durs else None,
            "min_s": round(min(durs), 1) if durs else None,
            "max_s": round(max(durs), 1) if durs else None,
        }

        # --- sessions & streaks --------------------------------------------------
        sessions = []
        for r in served:
            if sessions and r["ts"] - sessions[-1]["end"] <= SESSION_GAP_S:
                s = sessions[-1]
                s["end"] = r["ts"]
                s["count"] += 1
                s["ml"] += r["volume_ml"]
            else:
                sessions.append({"start": r["ts"], "end": r["ts"], "count": 1,
                                 "ml": r["volume_ml"]})
        current = None
        if sessions and now - sessions[-1]["end"] <= SESSION_GAP_S:
            s = sessions[-1]
            dur = max(s["end"] - s["start"], 60)
            current = dict(s, duration_s=round(s["end"] - s["start"]),
                           per_hour=round(s["count"] * 3600.0 / dur, 1))
        biggest_session = max(sessions, key=lambda s: s["count"]) if sessions else None
        longest_session = max(sessions, key=lambda s: s["end"] - s["start"]) if sessions else None

        active_days = sorted(by_day)
        longest_streak = streak = 0
        prev = None
        for d in active_days:
            streak = streak + 1 if prev and (d - prev).days == 1 else 1
            longest_streak = max(longest_streak, streak)
            prev = d
        current_streak = 0
        if active_days and (today - active_days[-1]).days <= 1:
            current_streak = 1
            for a, b in zip(reversed(active_days[:-1]), reversed(active_days)):
                if (b - a).days == 1:
                    current_streak += 1
                else:
                    break

        # --- records ----------------------------------------------------------------
        best_day = max(by_day.items(), key=lambda kv: kv[1]["count"]) if by_day else None
        best_hour = max(hour_buckets.items(), key=lambda kv: kv[1]) if hour_buckets else None
        biggest_drink = max(served, key=lambda r: r["volume_ml"]) if served else None
        busiest_hour = by_hour.index(max(by_hour)) if served else None
        busiest_weekday = by_weekday.index(max(by_weekday)) if served else None
        popular = by_drink[0] if by_drink else None
        rarest = by_drink[-1] if len(by_drink) > 1 else None

        # --- alcohol -------------------------------------------------------------------
        # served drinks only, like the number of drinks it is divided by; aborted ones count as consumption
        pure_ml = sum(u["ml"] * abv_for(u["code"], u["name"] or "") / 100.0 for u in self._all(
            "SELECT u.code, u.name, SUM(u.ml) AS ml FROM ingredient_use u JOIN doses d ON d.id = u.dose_id "
            "WHERE u.alcohol AND d.status IN (?, ?) GROUP BY u.code, u.name", COUNTED))
        pure_g = pure_ml * ETHANOL_DENSITY
        alcohol = {
            "drinks": len(alcoholic),
            "share_pct": round(100.0 * len(alcoholic) / max(len(served), 1), 1),
            "est_pure_ml": round(pure_ml),
            "est_units": round(pure_g / UNIT_GRAMS, 1),
            "est_per_alcoholic_drink_ml": round(pure_ml / len(alcoholic), 1) if alcoholic else None,
        }

        # --- maintenance / system / errors / doom ----------------------------------------
        # from the permanent counters: the tables only keep the newest rows
        kinds = {k[len("event:"):]: c["n"] for k, c in counters.items() if k.startswith("event:")}
        last_clean = self._one("SELECT MAX(ts) AS ts FROM events WHERE kind='clean'")["ts"]
        doom = counters.get("event:doom") or {"n": 0, "total": 0, "peak": 0}
        err = {
            "total": sum(c["n"] for k, c in counters.items() if k.startswith("error:")),
            "last_24h": self._one("SELECT COUNT(*) AS n FROM errors WHERE ts>=?",
                                  (now - 86400,))["n"],
            "last_7d": self._one("SELECT COUNT(*) AS n FROM errors WHERE ts>=?",
                                 (now - 7 * 86400,))["n"],
            "by_source": {r["source"]: r["n"] for r in self._all(
                "SELECT source, COUNT(*) AS n FROM errors GROUP BY source")},
            "last_ts": self._one("SELECT MAX(ts) AS ts FROM errors")["ts"],
        }
        day_ago = self._one(
            "SELECT COUNT(*) AS n, AVG(s.cpu_temp) AS temp, MAX(s.cpu_temp) AS hottest, AVG(v.wifi_dbm) AS wifi, "
            "MIN(v.wifi_dbm) AS weakest FROM samples s LEFT JOIN vitals v ON v.ts = s.ts WHERE s.ts>=?", (now - 86400,))
        machine = {
            "boots": kinds.get("boot", 0),
            "samples_24h": day_ago["n"],
            "temp_avg_c": StatsInsights.rounded(day_ago["temp"]),
            "temp_max_c": StatsInsights.rounded(day_ago["hottest"]),
            "throttled_events": self._one(
                "SELECT COUNT(*) AS n FROM samples WHERE throttled>0")["n"],
            "wifi_avg_dbm": StatsInsights.rounded(day_ago["wifi"], 0),
            "wifi_min_dbm": StatsInsights.rounded(day_ago["weakest"], 0),
            "last_update_ts": self._one("SELECT MAX(ts) AS ts FROM events WHERE kind='update'")["ts"],
        }
        tracked = self.get_meta("tracked_since")
        # the counters know whole days only: start at midnight
        month = datetime.fromtimestamp(now - 30 * 86400).replace(hour=0, minute=0, second=0, microsecond=0)
        machine.update(StatsInsights.machine(
            counters, self.counters(month.strftime("%Y-%m-%d")),
            tracked and now - max(month.timestamp(), float(tracked)), self.uncounted()))
        machine.update(health or {})

        first_ts = served[0]["ts"] if served else None
        last_ts = served[-1]["ts"] if served else None
        liters = volume_ml / 1000.0
        span_days = max(len(active_days), 1)

        return {
            "generated_at": now,
            "totals": {
                "served": len(served), "ok": len(ok_rows),
                "partial": len([r for r in rows if r["status"] == "partial"]),
                "failed": len(failed), "aborted": len(aborted),
                "volume_ml": volume_ml, "liters": round(liters, 1),
                "alcoholic": len(alcoholic), "non_alcoholic": len(served) - len(alcoholic),
                "avg_ml": round(volume_ml / len(served)) if served else None,
                "success_pct": round(100.0 * len(ok_rows) / len(finished), 1) if finished else None,
                "different_drinks": len(by_drink),
                "different_ingredients": len(by_ingredient),
            },
            "recent": {
                "last_hour": count_since(3600), "last_24h": count_since(86400),
                "last_7d": count_since(7 * 86400),
                "today": by_day.get(today, {}).get("count", 0),
                "yesterday": by_day.get(today - timedelta(days=1), {}).get("count", 0),
                "today_ml": by_day.get(today, {}).get("ml", 0),
                "first_today": by_day.get(today, {}).get("first"),
                "last_ts": last_ts,
                "since_last_s": round(now - last_ts) if last_ts else None,
                "first_ts": first_ts,
            },
            "session": current,
            "sessions": {"count": len(sessions), "biggest": biggest_session,
                         "longest": longest_session},
            "records": {
                "best_day": best_day and {"date": best_day[0].isoformat(),
                                          "count": best_day[1]["count"], "ml": best_day[1]["ml"]},
                "best_hour": best_hour and {"ts": best_hour[0].timestamp(), "count": best_hour[1]},
                "busiest_hour_of_day": busiest_hour,
                "busiest_weekday": busiest_weekday,
                "biggest_drink": biggest_drink and {"name": biggest_drink["drink"],
                                                    "ml": biggest_drink["volume_ml"]},
                "most_popular": popular and {"name": popular["name"], "count": popular["count"]},
                "rarest": rarest and {"name": rarest["name"], "count": rarest["count"]},
                "streak_current_days": current_streak,
                "streak_longest_days": longest_streak,
                "active_days": len(active_days),
                "avg_per_active_day": round(len(served) / span_days, 1) if served else None,
            },
            "timing": timing,
            "by_drink": by_drink,
            "by_ingredient": by_ingredient,
            "by_hour_of_day": by_hour,
            "by_weekday": by_weekday,
            "heatmap": heat,
            "by_day": days60,
            "by_week": weeks,
            "last_24h_hourly": last24,
            "alcohol": alcohol,
            "maintenance": {
                "clean": kinds.get("clean", 0), "dry": kinds.get("dry", 0),
                "valves_open": kinds.get("valves_open", 0),
                "valves_close": kinds.get("valves_close", 0),
                "reboots": kinds.get("reboot", 0), "kiosk_exits": kinds.get("kiosk_exit", 0),
                "last_clean_ts": last_clean,
            },
            "errors": err,
            "doom": {"plays": doom["n"], "seconds": int(doom["total"]), "longest_s": int(doom["peak"] or 0)},
            "machine": machine,
            "fun": {
                "bathtubs": round(liters / 150.0, 2),
                "bottles_070": round(volume_ml / 700.0, 1),
                "shots_2cl": round(volume_ml / 20.0),
                "coffee_cups": round(volume_ml / 200.0),
                "per_hour_avg": round(len(served) / max(((last_ts or 0) - (first_ts or 0)) / 3600.0, 1), 1)
                                if served else None,
            },
            **self._insights(now, rows, served, sessions, current, counters, ing),
        }

    def _dose_rows(self):
        rows = self._all("SELECT ts, drink, alcohol, status, volume_ml, duration_s, first_pour_s, abort_code, abort_s "
                         "FROM doses ORDER BY ts")
        for r in rows:
            r["drink"] = drink_name(r["drink"])
        return rows

    def counters(self, since_day=""):
        """kind -> the permanent daily counters added up"""
        return {r["kind"]: r for r in self._all(
            "SELECT kind, SUM(n) AS n, SUM(total) AS total, MAX(peak) AS peak, MIN(day) AS first, MAX(day) AS last, "
            "COUNT(*) AS days FROM counters WHERE day >= ? GROUP BY kind", (since_day,))}

    def uncounted(self):
        """Counters that nothing on this machine can feed (no systemd, no git): a 0 would be made up."""
        return (() if self.get_meta("unit_restarts", "{}") != "{}" else ("restart:",)) + (
            () if self._one("SELECT 1 FROM meta WHERE key LIKE 'version@_%' ESCAPE '@'") else ("event:update",))

    def _insights(self, now, rows, served, sessions, session, counters, ingredients):
        """The newer half of public_stats(), see StatsInsights."""
        names = {"other": "Sonstige", **{code: e["name"] for code, e in ingredients.items()}}     # see _limited()
        totals = self._all(
            "SELECT code, valve, result, COUNT(*) AS n, COUNT(ml) AS measured, COALESCE(SUM(ml), 0) AS ml, "
            "SUM(CASE WHEN ml IS NOT NULL THEN target_ml END) AS target_ml FROM pours GROUP BY code, valve, result")
        by_code = {}
        for t in totals:
            by_code.setdefault(t["code"], []).append(t)
        levels = {b["code"]: b for b in self.bottle_levels(now)}
        bottles = []
        for code in sorted(by_code, key=lambda c: -sum(t["n"] for t in by_code[c]))[:50]:
            recent = self._all("SELECT * FROM pours WHERE code=? ORDER BY ts DESC LIMIT ?", (code, StatsInsights.RECENT_POURS))
            bottles.append(StatsInsights.bottle(code, by_code[code], recent, levels.get(code)))
        today = datetime.fromtimestamp(now).replace(hour=12)
        days = [(today - timedelta(days=i)).strftime("%Y-%m-%d") for i in range(29, -1, -1)]
        per_day = self._all("SELECT day, substr(kind, 4) AS code, n, total AS ml FROM counters "
                            "WHERE kind LIKE 'ml:%' AND day >= ?", (days[0],))
        session_ml = {} if not session else {r["code"]: r["ml"] for r in self._all(
            "SELECT code, SUM(ml) AS ml FROM ingredient_use WHERE ts>=? GROUP BY code", (session["start"],))}
        before = int(self.get_meta("served_before", 0))
        count = before + len(served)
        return {
            "lifetime": {
                "served": count, "liters": round(sum(c["total"] for k, c in counters.items()
                                                    if k in ("drink:ok", "drink:partial")) / 1000.0, 1)},
            "pouring": StatsInsights.pouring(totals, rows),
            "bottles": bottles,
            "valves": StatsInsights.valves(totals),
            "consumption": {"days": days, "ingredients": StatsInsights.consumption(
                per_day, days, levels, session_ml, session and (now - session["start"]) / 3600.0, names)[:20]},
            "drinks": StatsInsights.drinks(rows, counters, drink_name)[:50],
            "aborts": StatsInsights.aborts(rows, names),
            "followers": StatsInsights.followers(served, SESSION_GAP_S),
            "pauses": StatsInsights.pauses(served, SESSION_GAP_S, now),
            "milestones": {"reached": self._milestones(rows), "next": StatsInsights.next_milestone(count)},
            "evenings": StatsInsights.evenings(sessions, served),
            "display": StatsInsights.display(counters),
        }
