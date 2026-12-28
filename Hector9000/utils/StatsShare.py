#!/usr/bin/env python3
# -*- coding: utf8 -*-
##
#   StatsShare.py     Keeps a copy of the drink statistics in a shared Nextcloud folder
#
#   HECTOR_SHARE_URL (hector.env) is the public link of a folder that may be edited:
#   https://cloud.example.org/s/abc. Whoever has the link can write there, so it is a secret and
#   belongs on the device only.
#
#     getraenke.csv    every drink ever made      zutaten.csv     every ingredient that was poured
#     zapfungen.csv    every pour, measured       ereignisse.csv  boots, cleaning, Doom, the display
#     tage.csv         one row per day            messwerte.csv   health of the machine per hour
#     stoerungen.csv   when something went wrong  statistik.json  what the statistics page shows
#     Readme.md        summary, Nextcloud shows it above the list of files
#
#   Written within seconds after a drink starts or ends and after every ingredient, but only the files
#   with new content; every 15 minutes a sign of life. A row or a file that cannot be written is left
#   out, the others still go. stats.db stays the original: without a network nothing is lost, the next
#   upload has everything.
#

import base64
import csv
import hashlib
import io
import json
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import Counter
from datetime import datetime
from itertools import islice

from Hector9000.utils.DrinkNames import drink_name, renamed
from Hector9000.utils.StatsStore import COUNTED, taken

CHECK_S = 2                # look for new drinks
REFRESH_S = 900            # sign of life without new drinks
RETRY_S = 60
RESEND_S = 86400           # everything again once a day: somebody may have changed or deleted a file
REST = 4                   # rest this many times as long as an upload took: long lists on a slow machine
TIMEOUT_S = 20
# plain http only for tests on the same machine
LINK_RE = re.compile(r"(https://[^/\s?#]+|http://127\.0\.0\.1:\d+)((?:/[^/\s?#]+)*?)(?:/index\.php)?/s/([A-Za-z0-9]+)/?")
STATUS = {"ok": "fertig", "partial": "unvollständig", "failed": "fehlgeschlagen",
          "aborted": "abgebrochen", "running": "läuft"}
RESULT = {"ok": "ok", "timeout": "Zeitlimit", "aborted": "abgebrochen", "arm": "Arm nicht in Position", "jump": "Becher bewegt", "full": "Becher voll",
          "offline": "Hardware nicht verbunden", "error": "Fehler"}
EVENTS = {"boot": "Start", "clean": "Reinigung", "dry": "Trocknung", "pump_valve": "Auslass gepumpt", "valves_open": "Ventile auf",
          "valves_close": "Ventile zu", "reboot": "Neustart", "kiosk_exit": "Kiosk verlassen", "doom": "Doom",
          "service": "Dienst", "admin": "Admin", "chat": "Chat", "power_on": "Eingeschaltet", "update": "Update"}
TAPS = {"start": "Oberfläche gestartet", "wake": "jemand kommt", "open": "Getränk angesehen", "back": "zurück",
        "order": "bestellt", "abort": "abgebrochen", "page": "geblättert", "lang": "Sprache", "theme": "Farbschema",
        "led": "LED-Modus", "calm": "ohne Blinken", "settings": "Einstellungen", "denied": "falsches Kennwort",
        "bell": "Glocke", "guest": "mit/ohne Alkohol", "saver": "Bildschirmschoner", "wizard": "Cocktail-Wizard",
        "ice": "Eis im Becher"}


def _local(ts):
    try:
        return datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M:%S") if ts else ""
    except (OverflowError, OSError, TypeError, ValueError):
        return "?"


def cell(value):
    """Keeps spreadsheet programs from running a text as a formula."""
    return "'" + value if isinstance(value, str) and value[:1] in tuple("=+-@\t\r\n") else value


def _csv(header, rows):
    """For a spreadsheet: semicolons and a BOM (German Excel)."""
    out = io.StringIO()
    writer = csv.writer(out, delimiter=";", lineterminator="\r\n")
    writer.writerow(header)
    for row in rows:
        writer.writerow(["" if v is None else cell(v) for v in row])
    return out.getvalue().encode("utf-8-sig", "replace")


def _rows(items, row):
    """One row per item. A record that cannot be read becomes a row that says so."""
    for item in items:
        try:
            yield row(item)
        except Exception:
            yield [item.get("id", ""), "defekter Eintrag"]


def _num(value, digits=1, factor=1.0):
    return "" if value is None else round(value * factor, digits)


def _yes(value):
    return "ja" if value else "nein"


def _md(text):
    return re.sub(r"[|<>\[\]`*_\r\n]+", " ", str(text)).strip()


def _with_pours(store):
    """Every drink with its pours, some hundred at a time."""
    doses = store.each("doses")
    while True:
        part = list(islice(doses, 500))
        if not part:
            return
        pours = store.pours_of(part[0]["id"], part[-1]["id"])
        for d in part:
            yield dict(d, pours=pours.get(d["id"], []))


def drinks_csv(store, now):
    def row(d):
        failed, plan = json.loads(d["failed"] or "[]"), json.loads(d["planned"] or "[]")
        names = {p["code"]: p.get("name") or p["code"] for p in plan}
        got = [(p["code"], p.get("name"), p["ml"]) for p in plan] if d["status"] == "running" else [
            t[:3] for t in taken(plan, d["pours"], d["status"], failed)]
        return [d["id"], _local(d["ts"]), _local(d["ended"]), drink_name(d["drink"]), _yes(d["alcohol"]),
                STATUS.get(d["status"], d["status"]), d["volume_ml"], round(d["duration_s"] or 0), d["cup_ml"] or "",
                ", ".join("%s %d ml" % (name or code, ml) for code, name, ml in got),
                ", ".join(names[c] for c in names if c in failed),
                _num(d["first_pour_s"]), names.get(d["abort_code"], d["abort_code"]), _num(d["abort_s"])]
    return _csv(["Nr", "Beginn", "Ende", "Getränk", "Alkohol", "Status", "Menge_ml", "Dauer_s", "Becher_ml",
                 "Zutaten", "Nicht_dosiert", "Erste_Zutat_nach_s", "Abgebrochen_bei", "Abgebrochen_nach_s"],
                _rows(_with_pours(store), row))


def ingredients_csv(store, now):
    return _csv(["Zeit", "Getränk_Nr", "Zutat", "Menge_ml", "Alkohol"], _rows(
        store.each("ingredient_use"),
        lambda u: [_local(u["ts"]), u["dose_id"], u["name"] or u["code"], u["ml"], _yes(u["alcohol"])]))


def pours_csv(store, now):
    drinks = {d["id"]: drink_name(d["drink"]) for d in store._all("SELECT id, drink FROM doses")}

    def row(p):
        return [p["id"], _local(p["ts"]), p["dose_id"], drinks.get(p["dose_id"]), p["step"], p["name"] or p["code"], p["valve"], p["target_ml"],
                p["ml"], _num(p["duration_s"]), _num(p["first_s"]), RESULT.get(p["result"], p["result"])]
    return _csv(["Nr", "Zeit", "Getränk_Nr", "Getränk", "Schritt", "Zutat", "Platz", "Soll_ml", "Ist_ml", "Dauer_s",
                 "Erster_Tropfen_s", "Ergebnis"], _rows(store.each("pours"), row))


def events_csv(store, now):
    """What happened at the machine and on its display. Free text stays on the machine."""
    def event(e):
        doom = e["kind"] == "doom" and str(e["detail"]).isdigit()
        return [_local(e["ts"]), "Maschine", EVENTS.get(e["kind"], "sonstiges"),
                e["detail"] if e["kind"] == "update" else "", e["detail"] if doom else ""]

    def tap(e):
        return [_local(e["ts"]), "Display", TAPS.get(e["action"], "sonstiges"),
                drink_name(e["detail"]) if e["detail"] else "", _num(e["seconds"])]
    rows = list(_rows(store.each("events"), event)) + list(_rows(store.each("ui_events"), tap))
    return _csv(["Zeit", "Bereich", "Ereignis", "Details", "Sekunden"], sorted(rows, key=lambda r: str(r[0])))


def errors_csv(store, now):
    """Messages about ingredients are shown to everybody anyway. Any other can contain anything."""
    return _csv(["Zeit", "Quelle", "Stufe", "Meldung"], _rows(store.each("errors"), lambda e: [
        _local(e["ts"]), e["source"], e["level"], renamed(e["message"]) if e["source"] == "dosing" else ""]))


def days_csv(store, now):
    n, total, peak = (lambda c: c["n"]), (lambda c: c["total"]), (lambda c: c["peak"])
    columns = (("Fertig", "drink:ok", n), ("Unvollständig", "drink:partial", n), ("Fehlgeschlagen", "drink:failed", n),
               ("Abgebrochen", "drink:aborted", n), ("Zapfungen", "pour:", n), ("Zeitlimits", "pour:timeout", n),
               ("Menge_ml", "ml:", total), ("Reinigungen", "event:clean", n), ("Doom", "event:doom", n),
               ("Doom_min", "event:doom", lambda c: _num(c["total"], 1, 1 / 60.0)),
               ("Bedienungen", "touch:", n), ("Besuche", "ui:wake", n), ("Angesehen", "ui:open", n), ("Bestellt", "ui:order", n),
               ("Glocke_Hand", "ring:manual", n), ("Glocke_Party", "ring:party", n),
               ("Laufzeit_h", "up", lambda c: _num(c["total"], 1, 1 / 3600.0)), ("Eingeschaltet", "event:power_on", n),
               ("Temperatur_max", "temp", peak), ("WLAN_dBm", "wifi", lambda c: _num(c["total"] / c["n"], 0, -1)),
               ("Karte_MB", "sd", lambda c: _num(c["total"], 1, 1e-6)),
               ("Netz_MB", "net_", lambda c: _num(c["total"], 1, 1e-6)),
               ("Unterspannung_min", "power:undervoltage", n), ("Updates", "event:update", n),
               ("Abstürze", "restart:", n), ("Fehler", "error:error", n), ("Warnungen", "error:warning", n))
    days = {}
    for c in store.export_rows("counters"):
        day = days.setdefault(c["day"], {})
        for kind in {column[1] for column in columns}:     # "ml:" adds up everything that starts like this
            if c["kind"] == kind or (c["kind"].startswith(kind) and kind[-1] in ":_"):
                e = day.setdefault(kind, {"n": 0, "total": 0.0, "peak": None})
                e["n"], e["total"] = e["n"] + c["n"], e["total"] + c["total"]
                e["peak"] = c["peak"] if e["peak"] is None else e["peak"] if c["peak"] is None else max(e["peak"], c["peak"])

    # a drink says 0 on a day without one, a sensor that does not exist says nothing
    measured = ("up", "temp", "wifi", "sd", "net_") + store.uncounted()
    return _csv(["Tag"] + [c[0] for c in columns], _rows([dict(v, id=k) for k, v in sorted(days.items())], lambda day: [
        day["id"]] + [value(day[kind]) if kind in day else "" if kind in measured else 0 for _, kind, value in columns]))


def hours_csv(store, now):
    return _csv(["Stunde", "Messungen", "Temperatur", "Temperatur_max", "Last", "Last_max", "Speicher_%", "Speicher_max_%",
                 "Frei_min_MB", "Karte_%", "WLAN_dBm", "WLAN_min_dBm", "Empfangen_MB", "Gesendet_MB", "Karte_MB",
                 "CPU_MHz", "Spannung_min_V"], _rows(store.hourly(now), lambda h: [
                     _local(h["ts"])[:16], h["n"], _num(h["temp"]), _num(h["temp_max"]), _num(h["load"], 2), _num(h["load_max"], 2),
                     _num(h["mem"]), _num(h["mem_max"]), _num(h["mem_free_min"], 0), _num(h["disk"]), _num(h["wifi"], 0),
                     _num(h["wifi_min"], 0), _num(h["net_rx"], 2, 1e-6), _num(h["net_tx"], 2, 1e-6), _num(h["sd"], 2, 1e-6),
                     _num(h["mhz"], 0), _num(h["volt_min"], 3)]))


def _table(title, heads, rows):
    return ["", "## " + title, "", "| %s |" % " | ".join(heads), "|" + "---|" * len(heads)] + [
        "| %s |" % " | ".join(_md(c) for c in row) for row in rows] if rows else []


def _more(stats):
    """The newer numbers of the statistics page, a section each. One that cannot be made is left out."""
    def bottles():
        flow = {b["code"]: b for b in stats["bottles"]}
        hints = {"empty": "wohl leer", "clogged": "wohl verstopft", "slow": "fast leer oder verstopft"}
        return _table("Flaschen", ["Zutat", "Verbraucht", "Noch da", "Reicht für", "Fluss", "Hinweis"], [[
            c["name"], "%.1f l" % (c["ml"] / 1000.0), "-" if c["remaining_ml"] is None else "%d ml" % c["remaining_ml"],
            "-" if c["drinks_left"] is None else "%d Drinks" % c["drinks_left"],
            "%.0f ml/s" % flow[c["code"]]["flow_ml_s"] if flow.get(c["code"], {}).get("flow_ml_s") else "-",
            hints.get(flow.get(c["code"], {}).get("hint"), "")] for c in stats["consumption"]["ingredients"]])

    def evenings():
        return _table("Abende", ["Beginn", "Getränke", "Liter", "Pro Stunde", "Favorit"], [[
            _local(e["start"])[:16], e["count"], "%.1f" % (e["ml"] / 1000.0), e["per_hour"], e["favourite"]]
            for e in stats["evenings"][:5]])

    def milestones():
        return _table("Meilensteine", ["Getränk Nr.", "Wann", "Was"], [[
            m["n"], _local(m["ts"])[:16], m["drink"]] for m in stats["milestones"]["reached"][::-1][:5]])

    def display():
        d = stats["display"]
        return ["", "## Am Display", "", "%d Bedienungen, %d Getränke angesehen, %d bestellt, %d von Hand abgebrochen." % (
            d["touches"], d["opened"], d["ordered"], d["aborts"])] if d else []

    lines = []
    for section in (bottles, evenings, milestones, display):
        try:
            lines += section()
        except Exception:
            pass
    return lines


def summary(doses, now, stats):
    served = [d for d in doses if d["status"] in COUNTED]
    today = [d for d in served if _local(d["ts"])[:10] == _local(now)[:10]]
    count = Counter(d["drink"] for d in served)
    lines = ["# Hector 9000", "",
             "**%d Getränke**, davon heute %d. Ausgeschenkt: %.1f Liter." % (
                 len(served), len(today), sum(d["volume_ml"] for d in served) / 1000.0), "",
             "Stand: %s. Neu nach jeder Zutat, sonst alle %d Minuten." % (_local(now), REFRESH_S // 60)]
    lines += _table("Rangliste", ["Getränk", "Anzahl"], sorted(count.items(), key=lambda i: (-i[1], i[0])))
    lines += _table("Zuletzt", ["Zeit", "Getränk", "Menge", "Status"], [
        [_local(d["ts"]), d["drink"], "%d ml" % d["volume_ml"], STATUS.get(d["status"], d["status"])] for d in doses[:-16:-1]])
    lines += _more(stats)
    lines += ["", "## Dateien", "", "Listen für die Tabellenkalkulation: getraenke.csv (jedes Getränk), zapfungen.csv (jede Zapfung), "
              "zutaten.csv (Verbrauch), tage.csv (je Tag), messwerte.csv (je Stunde), ereignisse.csv, stoerungen.csv. "
              "statistik.json ist für Programme."]
    return "\n".join(lines) + "\n"


# file, what it is made from (tables in store.changes; None: always look), builder
LISTS = (("getraenke.csv", ("doses",), drinks_csv),
         ("zapfungen.csv", ("pours",), pours_csv),
         ("zutaten.csv", ("doses",), ingredients_csv),
         ("tage.csv", None, days_csv),
         ("ereignisse.csv", ("events", "ui_events"), events_csv),
         ("stoerungen.csv", ("errors",), errors_csv),
         ("messwerte.csv", ("hour",), hours_csv))
# changes by itself, all the time: no reason to upload
CLOCKWORK = ("generated_at", "machine", "live", "recent", "pauses")


class StatsShare:

    def __init__(self, store, stats, link, password="", log=print, clock=time.time):
        """stats: function that returns the public statistics as a dict."""
        match = LINK_RE.fullmatch(link.strip())
        if not match:
            raise ValueError("HECTOR_SHARE_URL must look like https://cloud.example.org/s/abc")
        host, path, token = match.groups()
        self.base = host + path + "/public.php/webdav/"
        self.auth = "Basic " + base64.b64encode(("%s:%s" % (token, password)).encode()).decode()
        self.store, self.stats, self.log, self.clock = store, stats, log, clock
        self.done = None            # state of the drinks at the last upload
        self.built = {}             # file -> state of its tables when it was last sent
        self.sent = {}              # file -> hash of what is in the cloud
        self.sent_since = 0.0
        self.rest_until = 0.0       # time.monotonic()
        self.complained = set()     # files that could not be built
        self.last = 0.0
        self.retry_at = 0.0
        self.failing = False

    def status(self):
        """For the dashboard. Never contains the link: whoever has it can write to the folder."""
        return {"last": self.last or None, "failing": self.failing}

    def _request(self, method, name, data=None, **headers):
        req = urllib.request.Request(self.base + urllib.parse.quote(name), data=data, method=method, headers=dict(
            {"Authorization": self.auth, "X-Requested-With": "XMLHttpRequest",
             "Content-Type": "application/octet-stream"}, **headers))
        with urllib.request.urlopen(req, timeout=TIMEOUT_S) as answer:   # no redirects for PUT and MOVE
            answer.read()

    def _keep_older_files(self, now):
        """A new stats.db (new SD card) must not replace the list of an older one: put that aside."""
        if self.store.get_meta("share_started"):
            return
        for name, _, _ in LISTS:
            old = datetime.fromtimestamp(now).strftime("archiv-%Y%m%d-%H%M%S-") + name
            try:
                self._request("MOVE", name, Destination=self.base + old, Overwrite="F")
            except urllib.error.HTTPError as e:
                if e.code != 404:
                    raise
        self.store.set_meta("share_started", now)

    def _build(self, name, build, *args):
        try:
            return build(*args)
        except Exception as e:                   # a record that nobody thought of: the other files still go
            if name not in self.complained:
                self.complained.add(name)
                self.log("share: %s left out: %r" % (name, e))

    def _put(self, name, data, news, always=False):
        """Returns False if somebody has the file open in the cloud."""
        digest = hashlib.sha256(news.encode("utf-8", "replace") if isinstance(news, str) else news).digest()
        if not always and self.sent.get(name) == digest:
            return True
        self.sent.pop(name, None)                # if this fails halfway, nobody knows what is there
        try:
            self._request("PUT", name, data)
        except urllib.error.HTTPError as e:
            if e.code != 423:
                raise
            return False
        self.sent[name] = digest
        return True

    def upload(self, now, sign_of_life=True):
        self._keep_older_files(now)
        if not 0 <= now - self.sent_since < RESEND_S:
            self.sent, self.built, self.sent_since = {}, {}, now
        locked = []
        for name, tables, build in LISTS:
            state = tables and tuple(now // 3600 if t == "hour" else self.store.changes[t] for t in tables)
            if state and self.built.get(name) == state:
                continue
            data = self._build(name, build, self.store, now)
            if data is not None and not self._put(name, data, data):
                locked.append(name)
                continue
            self.built[name] = state
        stats = self._build("statistik.json", self.stats)
        if stats:
            text = json.dumps(stats, ensure_ascii=False, indent=1).encode("utf-8", "replace")
            news = json.dumps({k: v for k, v in stats.items() if k not in CLOCKWORK}, sort_keys=True)
            if not self._put("statistik.json", text, news, sign_of_life):
                locked.append("statistik.json")
        text = self._build("Readme.md", summary, self.store._dose_rows(), now, stats or {})
        if text and not self._put("Readme.md", text.encode("utf-8", "replace"), re.sub(r"(?m)^Stand: .*$", "", text), sign_of_life):
            locked.append("Readme.md")
        if sign_of_life:
            self.last = now                      # it was given, even if a locked file is still waiting
        if locked:
            raise OSError("open in the cloud: " + ", ".join(locked))

    def step(self):
        """Upload if there is a reason to. Returns True after an upload."""
        now = self.clock()
        state = self.store.dose_state()
        due = not 0 <= now - self.last < REFRESH_S
        if now < self.retry_at <= now + RETRY_S or (state == self.done and not due) or time.monotonic() < self.rest_until:
            return False
        started = time.monotonic()
        try:
            self.upload(now, due)
        except Exception as e:           # offline, wrong clock, folder gone, ...: the data is safe in stats.db
            self.retry_at = now + RETRY_S
            if not self.failing:
                self.failing = True
                self.log("share: upload failed, trying again every %d s: %s" % (RETRY_S, e))
            return False
        if self.failing or self.done is None:
            self.log("share: statistics uploaded")
        self.failing, self.done, self.last, self.retry_at = False, state, now, 0.0
        ended = time.monotonic()
        self.rest_until = ended + REST * (ended - started) if ended - started > 0.5 else 0.0
        return True

    def run(self):
        while True:
            try:
                self.step()
            except Exception as e:
                self.log("share: %r" % e)
            time.sleep(CHECK_S)
