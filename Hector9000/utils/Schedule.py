#!/usr/bin/env python3
# -*- coding: utf8 -*-
##
#   Schedule.py     The next talks of the congress, for the idle screen of the display
#
#   Fetches the official schedule of the main stages (classic c3voc JSON) every 15 minutes, asks only
#   for changes, and publishes the talks that start next (retained, Hector9000/event/talks):
#
#     {"event": "40C3", "at": 1798380000, "talks": [{"start": 1798383600, "room": "fork", "title": "..."}]}
#
#   "at": when the server last confirmed this schedule. Without a network the last schedule stays in
#   use, also after a restart (schedule.json in the state dir). The Pi has no battery clock: until a
#   server or NTP has confirmed the time, nothing is announced instead of talks that are long over.
#
#   HECTOR_SCHEDULE_URL (hector.env): another address in the same format, "off" switches it off.
#

import json
import os
import time
import urllib.error
import urllib.request
import zlib
from datetime import datetime
from email.utils import parsedate_to_datetime

from Hector9000.utils import Events, SystemHealth

# linked on https://events.ccc.de/congress/2026/hub/de/wiki/schedule/
URL = "https://fahrplan.events.ccc.de/congress/2026/schedules/fahrplan.json"
FILE = "schedule.json"
STEP_S = 60                 # look for talks that have started
REFRESH_S = 900
RETRY_S = 300
OVER_S = 6 * 3600           # nothing comes any more: the congress is over, ask rarely
TIMEOUT_S = 20
MAX_BYTES = 20 * 1024 * 1024
MAX_TALKS = 30              # so many are announced; the display drops what has started by itself
CLOCK_OFF_S = 300


def parse(data):
    """(name of the event, [{"start", "room", "title"}, ...] in order). ValueError if it is no schedule."""
    try:
        conference = json.loads(data)["schedule"]["conference"]
        events = [e for day in conference["days"] for room in day["rooms"].values() for e in room]
    except (KeyError, TypeError, AttributeError, RecursionError) as e:
        raise ValueError("not a schedule: %r" % e)
    talks = []
    for e in events:
        try:                                     # one broken entry must not hide the others
            start = datetime.fromisoformat(e["date"].replace("Z", "+00:00"))
            title, room = " ".join(e["title"].split()), " ".join(e["room"].split())
            if start.tzinfo is None or not title:
                continue
            talks.append({"start": int(start.timestamp()), "room": room[:40], "title": title[:200]})
        except (KeyError, TypeError, AttributeError, ValueError, OverflowError):
            continue
    if not talks:
        raise ValueError("no talks in the schedule")
    name = conference.get("acronym")
    return (name[:20].upper() if isinstance(name, str) else ""), sorted(talks, key=lambda t: (t["start"], t["room"]))


class Schedule:

    def __init__(self, publish, state_dir, url=URL, log=print, clock=time.time, synced=SystemHealth.clock_synced):
        self.publish, self.url, self.log, self.clock, self.synced = publish, url, log, clock, synced
        self.path = os.path.join(state_dir, FILE)
        self.event, self.talks, self.at, self.tags = "", [], 0, {}
        self.clock_ok = False
        self.due = 0.0                           # time.monotonic(): the clock may jump
        self.failing = False
        self._load()

    def _load(self):
        try:
            with open(self.path, encoding="utf-8") as f:
                saved = json.load(f)
            if saved["url"] != self.url:
                return
            talks = [{"start": int(t["start"]), "room": str(t["room"]), "title": str(t["title"])} for t in saved["talks"]]
            self.event, self.at, self.tags = str(saved["event"]), int(saved["at"]), dict(saved["tags"])
            self.talks = talks
        except (OSError, ValueError, KeyError, TypeError):
            pass                                 # nothing there yet, or broken: the next fetch replaces it

    def _save(self):
        with open(self.path + ".tmp", "w", encoding="utf-8") as f:
            json.dump({"url": self.url, "event": self.event, "at": self.at, "tags": self.tags, "talks": self.talks},
                      f, ensure_ascii=False)
        os.replace(self.path + ".tmp", self.path)

    def _heard(self, headers):
        """A server answered. Its clock tells whether ours can be right."""
        self.at = int(self.clock())
        try:
            self.clock_ok = abs(parsedate_to_datetime(headers["Date"]).timestamp() - self.at) < CLOCK_OFF_S
        except (TypeError, ValueError, OverflowError):
            pass

    def fetch(self):
        asked = dict({"Accept-Encoding": "gzip", "User-Agent": "schedule-display"},
                     **{k: str(v) for k, v in self.tags.items() if k in ("If-None-Match", "If-Modified-Since")})
        try:
            with urllib.request.urlopen(urllib.request.Request(self.url, headers=asked), timeout=TIMEOUT_S) as answer:
                data, headers = answer.read(MAX_BYTES + 1), answer.headers
        except urllib.error.HTTPError as e:
            if e.code != 304:
                raise
            self._heard(e.headers)
            return
        if headers.get("Content-Encoding", "").lower() == "gzip":
            unpack = zlib.decompressobj(31)
            data = unpack.decompress(data, MAX_BYTES + 1)
        if len(data) > MAX_BYTES:
            raise ValueError("schedule too big")
        event, talks = parse(data)
        self._heard(headers)
        self.event, self.talks = event, talks
        self.tags = {ask: headers[got] for ask, got in (("If-None-Match", "ETag"), ("If-Modified-Since", "Last-Modified"))
                     if headers.get(got)}
        try:
            self._save()
        except OSError as e:
            self.log("schedule: not saved: %s" % e)

    def message(self):
        now = self.clock()
        known = self.talks and (self.clock_ok or self.synced())
        return json.dumps({"event": self.event, "at": self.at,
                           "talks": [t for t in self.talks if t["start"] > now][:MAX_TALKS] if known else []},
                          ensure_ascii=False, separators=(",", ":"))

    def step(self):
        if time.monotonic() >= self.due:
            try:
                self.fetch()
                if self.failing:
                    self.log("schedule: up to date again")
                self.failing = False
                over = self.clock_ok and self.talks[-1]["start"] < self.clock()
                self.due = time.monotonic() + (OVER_S if over else REFRESH_S)
            except Exception as e:               # offline, broken answer, ...: the last schedule stays
                self.due = time.monotonic() + RETRY_S
                if not self.failing:
                    self.failing = True
                    self.log("schedule: not fetched, trying again every %d s: %s" % (RETRY_S, e))
        self.publish(Events.TOPIC_TALKS, self.message(), True)

    def run(self):
        # at once, before a fetch that may take a while: the broker may still hold the talks of yesterday
        self.publish(Events.TOPIC_TALKS, self.message(), True)
        while True:
            try:
                self.step()
            except Exception as e:
                self.log("schedule: %r" % e)
            time.sleep(STEP_S)
