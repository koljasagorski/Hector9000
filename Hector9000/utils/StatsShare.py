#!/usr/bin/env python3
# -*- coding: utf8 -*-
##
#   StatsShare.py     Keeps a copy of the drink statistics in a shared Nextcloud folder
#
#   HECTOR_SHARE_URL (hector.env) is the public link of a folder that may be edited:
#   https://cloud.example.org/s/abc. Whoever has the link can write there, so it is a secret and
#   belongs on the device only.
#
#     getraenke.csv    every drink ever made      zutaten.csv   every ingredient that was poured
#     statistik.json   what the statistics page shows, for programs
#     Readme.md        summary, Nextcloud shows it above the list of files
#
#   Written within seconds after a drink starts or ends, and every 15 minutes as a sign of life.
#   stats.db stays the original: without a network nothing is lost, the next upload has everything.
#

import base64
import csv
import io
import json
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime

CHECK_S = 2                # look for new drinks
REFRESH_S = 900            # sign of life without new drinks
RETRY_S = 60
TIMEOUT_S = 20
# plain http only for tests on the same machine
LINK_RE = re.compile(r"(https://[^/\s?#]+|http://127\.0\.0\.1:\d+)((?:/[^/\s?#]+)*?)(?:/index\.php)?/s/([A-Za-z0-9]+)/?")
STATUS = {"ok": "fertig", "partial": "unvollständig", "failed": "fehlgeschlagen",
          "aborted": "abgebrochen", "running": "läuft"}


def _local(ts):
    return datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M:%S") if ts else ""


def _csv(header, rows):
    """For a spreadsheet: semicolons and a BOM (German Excel), and no text that runs as a formula."""
    out = io.StringIO()
    writer = csv.writer(out, delimiter=";", lineterminator="\r\n")
    writer.writerow(header)
    for row in rows:
        writer.writerow(["'" + v if isinstance(v, str) and v[:1] in tuple("=+-@") else v for v in row])
    return out.getvalue().encode("utf-8-sig", "replace")


def _md(text):
    return re.sub(r"[|<>\[\]`*_\r\n]+", " ", str(text)).strip()


def drinks_csv(doses):
    rows = []
    for d in doses:
        failed = json.loads(d["failed"] or "[]")
        plan = json.loads(d["planned"] or "[]")
        rows.append([
            d["id"], _local(d["ts"]), _local(d["ended"]), d["drink"], "ja" if d["alcohol"] else "nein",
            STATUS.get(d["status"], d["status"]), d["volume_ml"], round(d["duration_s"] or 0), d["cup_ml"] or "",
            ", ".join("%s %d ml" % (p["name"], p["ml"]) for p in plan if p["code"] not in failed),
            ", ".join(p["name"] for p in plan if p["code"] in failed)])
    return _csv(["Nr", "Beginn", "Ende", "Getränk", "Alkohol", "Status", "Menge_ml", "Dauer_s", "Becher_ml",
                 "Zutaten", "Nicht_dosiert"], rows)


def ingredients_csv(uses):
    return _csv(["Zeit", "Getränk_Nr", "Zutat", "Menge_ml", "Alkohol"],
                [[_local(u["ts"]), u["dose_id"], u["name"] or u["code"], u["ml"], "ja" if u["alcohol"] else "nein"]
                 for u in uses])


def summary(doses, now):
    served = [d for d in doses if d["status"] in ("ok", "partial")]
    today = [d for d in served if _local(d["ts"])[:10] == _local(now)[:10]]
    count = {}
    for d in served:
        count[d["drink"]] = count.get(d["drink"], 0) + 1
    lines = ["# Hector 9000", "",
             "**%d Getränke**, davon heute %d. Ausgeschenkt: %.1f Liter." % (
                 len(served), len(today), sum(d["volume_ml"] for d in served) / 1000.0), "",
             "Stand: %s. Neu nach jedem Getränk, sonst alle %d Minuten." % (_local(now), REFRESH_S // 60)]
    if count:
        lines += ["", "## Rangliste", "", "| Getränk | Anzahl |", "|---|---|"]
        lines += ["| %s | %d |" % (_md(n), c) for n, c in sorted(count.items(), key=lambda i: (-i[1], i[0]))]
    if doses:
        lines += ["", "## Zuletzt", "", "| Zeit | Getränk | Menge | Status |", "|---|---|---|---|"]
        lines += ["| %s | %s | %d ml | %s |" % (_local(d["ts"]), _md(d["drink"]), d["volume_ml"],
                                                STATUS.get(d["status"], d["status"])) for d in doses[:-16:-1]]
    return ("\n".join(lines) + "\n").encode("utf-8", "replace")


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
        self.last = 0.0
        self.retry_at = 0.0
        self.failing = False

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
        for name in ("getraenke.csv", "zutaten.csv"):
            old = datetime.fromtimestamp(now).strftime("archiv-%Y%m%d-%H%M%S-") + name
            try:
                self._request("MOVE", name, Destination=self.base + old, Overwrite="F")
            except urllib.error.HTTPError as e:
                if e.code != 404:
                    raise
        self.store.set_meta("share_started", now)

    def upload(self, now):
        self._keep_older_files(now)
        doses = self.store.export_rows("doses")
        for name, data in (
                ("getraenke.csv", drinks_csv(doses)),
                ("zutaten.csv", ingredients_csv(self.store.export_rows("ingredient_use"))),
                ("statistik.json", json.dumps(self.stats(), ensure_ascii=False, indent=1).encode("utf-8", "replace")),
                ("Readme.md", summary(doses, now))):
            self._request("PUT", name, data)

    def step(self):
        """Upload if there is a reason to. Returns True after an upload."""
        now = self.clock()
        state = self.store.dose_state()
        if now < self.retry_at <= now + RETRY_S or (state == self.done and 0 <= now - self.last < REFRESH_S):
            return False
        try:
            self.upload(now)
        except Exception as e:           # offline, wrong clock, folder gone, ...: the data is safe in stats.db
            self.retry_at = now + RETRY_S
            if not self.failing:
                self.failing = True
                self.log("share: upload failed, trying again every %d s: %s" % (RETRY_S, e))
            return False
        if self.failing or self.done is None:
            self.log("share: statistics uploaded")
        self.failing, self.done, self.last, self.retry_at = False, state, now, 0.0
        return True

    def run(self):
        while True:
            try:
                self.step()
            except Exception as e:
                self.log("share: %r" % e)
            time.sleep(CHECK_S)
