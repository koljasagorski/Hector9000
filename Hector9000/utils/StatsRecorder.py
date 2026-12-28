#!/usr/bin/env python3
# -*- coding: utf8 -*-
##
#   StatsRecorder.py     Turns MQTT messages into statistics rows
#
#   Pure logic (no MQTT client, no threads): StatsServer.py feeds handle() with
#   every message of the Hector9000/# tree and calls tick() once a second.
#   It understands the structured events of utils/Events.py and, as a fallback,
#   the plain topics of an older controller (doseDrink, doseDrink/progress).
#
#     event/step   every ingredient: planned and measured amount, written at once
#     event/ui     what is tapped on the display; no personal data, known actions only
#     ring         the bell (LED party or the button in the settings)
#
#   The broker is anonymous, so everything is validated and rate limited: a
#   stranger on the network must not be able to fill the disk or break the
#   statistics page with a flood of fake messages.
#

import json
import re

from Hector9000.utils import Events
from Hector9000.utils.DrinkNames import drink_name, renamed

STALE_DOSE_S = 150         # a dose without any sign of life this long was aborted
RATE_WINDOW_S = 60.0
RATE_LIMITS = {"dose": 40, "error": 60, "event": 120, "step": 300, "ui": 240, "ring": 30}
MAX_DRINK_NAMES = 500
FLUSH_S = 15               # display events wait this long at most before they are written
MAX_ML = 2000

STARTING_PHASES = ("arm_out", "pour", "poured")      # these mean that a drink is being made
PHASES = STARTING_PHASES + ("glass", "refill", "cup", "aborted", "arm_in", "end")
RESULTS = ("ok", "timeout", "aborted", "arm", "offline", "error", "jump", "full")

# action -> what its detail may look like (None: there is none worth keeping, "denied" must never have one)
_DRINK, _ID = re.compile(r"[^\x00-\x1f]{1,100}"), re.compile(r"[A-Za-z0-9_-]{1,30}")
UI_ACTIONS = {"start": None, "wake": None, "open": _DRINK, "back": _DRINK, "order": _DRINK, "abort": _DRINK, "page": None,
              "lang": _ID, "theme": _ID, "led": _ID, "calm": _ID, "settings": None, "denied": None, "bell": None,
              "guest": _ID, "saver": None, "wizard": _ID, "ice": _ID}

ACTION_KINDS = {
    "cleanMe": "clean",
    "dryMe": "dry",
    "pumpValve": "pump_valve",
    "openAllValves": "valves_open",
    "closeAllValves": "valves_close",
    "system/reboot": "reboot",
    "system/kioskExit": "kiosk_exit",
}

SERVICE_RE = re.compile(r"^[a-z][a-z0-9_-]{0,30}$")


def number(value, low, high):
    """value if it is a plain number in that range, else None"""
    ok = isinstance(value, (int, float)) and not isinstance(value, bool) and low <= value <= high
    return value if ok else None


def label(value, length=100):
    """A name on one line: control characters only serve to hide something (like a formula in a CSV file)."""
    return re.sub(r"[\x00-\x1f\x7f]", "", str(value))[:length]


class StatsRecorder:

    def __init__(self, store, on_error=None, on_notice=None):
        """on_error(level, source, message) and on_notice(kind, text) are optional hooks
        (the notifier hangs on them)."""
        self.store = store
        self.on_error = on_error or (lambda level, source, message: None)
        self.on_notice = on_notice or (lambda kind, text: None)
        self.session = None            # the dose currently running
        self._set_live("idle")
        self.services = {}             # name -> {"state": "online", "ts": ...}
        self.drink_names = {}          # id -> name, learned from get_drinks/return
        self.messages = 0
        self._rate = {}
        self._flushed = 0.0

    # ----------------------------------------------------------- plumbing --
    def _allowed(self, bucket, now):
        stamps = [t for t in self._rate.get(bucket, []) if now - t < RATE_WINDOW_S]
        if len(stamps) >= RATE_LIMITS[bucket]:
            self._rate[bucket] = stamps
            return False
        stamps.append(now)
        self._rate[bucket] = stamps
        return True

    def _set_live(self, state, drink=None, progress=0, since=None):
        # step: what is happening right now, None with an older controller
        self.live = {"state": state, "drink": drink_name(drink), "progress": progress, "since": since, "step": None}

    # ---------------------------------------------------------- dispatcher --
    def handle(self, topic, payload, now, retained=False):
        """Process one message. Never raises: broken messages are dropped."""
        try:
            self._handle(topic, payload, now, retained)
        except Exception:
            pass

    def _handle(self, topic, payload, now, retained):
        if not topic.startswith("Hector9000/"):
            return
        self.messages += 1
        t = topic[len("Hector9000/"):]
        if isinstance(payload, bytes):
            payload = payload.decode("utf-8", "replace")
        payload = str(payload)
        if len(payload) > 4096:
            return

        if t.startswith("status/"):
            self._status(t[len("status/"):], payload, now)
            return
        if retained:
            return            # retained messages are state, not something that just happened

        if t == "event/dose":
            if self._allowed("dose", now):
                self._dose_start(Events.parse(payload), now)
        elif t == "event/step":
            if self._allowed("step", now):
                self._step(Events.parse(payload), now)
        elif t == "event/ui":
            if self._allowed("ui", now):
                self._ui(Events.parse(payload), now)
        elif t == "ring":
            if self._allowed("ring", now):
                self.store.count_later(now, "ring:manual" if payload.strip() == "manual" else "ring:party")
        elif t == "event/dose_done":
            if self._allowed("dose", now):
                self._dose_done(Events.parse(payload), now)
        elif t == "event/error":
            if self._allowed("error", now):
                self._error(Events.parse(payload), now)
        elif t == "event/refilled":
            data = Events.parse(payload)
            if data and data.get("code") and self._allowed("event", now):
                self.store.refill_bottle(label(data["code"], 50), self._happened(data, now))
        elif t == "event/doom":
            data = Events.parse(payload)
            if data and self._allowed("event", now):
                seconds = max(0, min(int(data.get("seconds", 0)), 6 * 3600))
                self.store.add_event(now, "doom", seconds)
        elif t in ACTION_KINDS:
            if self._allowed("event", now):
                self.store.add_event(now, ACTION_KINDS[t], "")
                self.on_notice(ACTION_KINDS[t], t)
        elif t == "doseDrink":
            self._dose_fallback_start(payload, now)
        elif t == "doseDrink/progress":
            self._progress(payload, now)
        elif t == "get_drinks/return":
            if self._allowed("event", now):
                self._learn_drinks(payload)

    # -------------------------------------------------------------- doses --
    def resume(self, now):
        """This service was restarted while a drink was being made: go on with that drink."""
        row = self.store.running_dose(now - STALE_DOSE_S)
        if row:
            plan = json.loads(row["planned"] or "[]")
            # without a plan only the plain request was there: event/dose is still to come (or an old controller)
            self.session = {"id": row["id"], "id_drink": row["drink_id"], "drink": row["drink"],
                            "start": row["ts"], "last": now, "structured": bool(plan), "plan": plan, "resumed": True}
            self._set_live("dosing", row["drink"], 0, row["ts"])

    @staticmethod
    def _happened(data, now):
        """The broker keeps events while this service is down, so they can arrive late."""
        ts = data.get("ts")
        return float(ts) if isinstance(ts, (int, float)) and 0 <= now - ts <= 86400 else now

    def _close_stale(self, now, reason):
        if self.session:
            self.store.finish_dose(self.session["id"], now, "aborted")
            self.on_error("warning", "dosing", "Dosierung von %s nicht beendet (%s)" % (
                drink_name(self.session["drink"]), reason))
            self.session = None

    def _dose_start(self, data, now):
        if not data:
            return
        arrived, now = now, self._happened(data, now)
        drink_id = int(data.get("drink_id", 0))
        plan = []
        for ing in list(data.get("ingredients") or [])[:20]:
            ml = int(ing.get("ml", 0))
            if not 0 <= ml <= 2000:
                continue
            plan.append({"code": label(ing.get("code", "?"), 50), "name": label(ing.get("name", "")),
                         "ml": ml, "alcohol": bool(ing.get("alcohol"))})
        name = label(data.get("drink") or self.drink_names.get(drink_id) or "Drink #%d" % drink_id)
        alcohol = bool(data.get("alcohol"))
        cup = int(data.get("cup_ml", 0)) or None

        s, sent = self.session, data.get("ts")
        if s and s["id_drink"] == drink_id and (sent is not None and sent == s.get("sent") or
                                                s.get("resumed") and s["plan"] and abs(now - s["start"]) < 10):
            return            # the broker delivers a message again if this service stopped while handling it
        if s and s["id_drink"] == drink_id and not s["structured"] and now - s["start"] < 10:
            # the plain doseDrink request arrived first: complete that dose
            self.store.update_dose_plan(s["id"], name, alcohol, cup, plan)
            s.update(structured=True, drink=name, plan=plan)
            s["last"] = arrived
            self._set_live("dosing", name, 0, s["start"])
        else:
            self._open(now, arrived, drink_id, name, alcohol, cup, plan)
        self.session["sent"] = sent

    def _open(self, now, arrived, drink_id, name, alcohol, cup, plan, structured=True):
        self._close_stale(now, "neue Dosierung")
        dose_id = self.store.start_dose(now, drink_id, name, alcohol, cup, plan)
        self.session = {"id": dose_id, "id_drink": drink_id, "drink": name, "start": now,
                        "last": arrived, "structured": structured, "plan": plan}
        self._set_live("dosing", name, 0, now)

    def _dose_fallback_start(self, payload, now):
        if not payload.strip().isdigit():
            return
        drink_id = int(payload.strip())
        if not self._allowed("dose", now):
            return
        if self.session and self.session["id_drink"] == drink_id and now - self.session["start"] < 10:
            return            # structured event follows (or already came)
        name = label(self.drink_names.get(drink_id, "Drink #%d" % drink_id))
        self._open(now, now, drink_id, name, False, None, [], structured=False)

    def _step(self, data, now):
        """One phase of the drink that is being made (contract: Hector9000/event/step)."""
        if not data or data.get("phase") not in PHASES:
            return
        phase = data["phase"]
        arrived, now = now, self._happened(data, now)
        drink_id = int(data.get("drink_id") or (self.session or {}).get("id_drink") or 0)
        if not self.session or self.session["id_drink"] != drink_id:
            if phase not in STARTING_PHASES:
                return
            if not self._allowed("dose", arrived):
                return
            # the start of this drink was missed: better an incomplete drink than a lost amount
            name = label(data.get("drink") or self.drink_names.get(drink_id) or "Drink #%d" % drink_id)
            self._open(now, arrived, drink_id, name, False, None, [])
        s = self.session
        s.update(structured=True, last=arrived)
        step, name = number(data.get("step"), 1, 100), label(data.get("name") or data.get("code") or "")
        self.live["step"] = {"phase": phase, "step": step, "steps": number(data.get("steps"), 1, 100),
                             "name": name or None, "ml": number(data.get("ml"), 0, MAX_ML)}
        if phase == "aborted":
            s["abort_s"] = max(0.0, now - s["start"])
        elif phase == "pour":
            s.setdefault("first_pour", now)
        elif phase == "poured" and step:
            code = label(data.get("code") or "?", 50)
            duration = number(data.get("duration_s"), 0, 3600)
            begin = s.setdefault("first_pour", now - (duration or 0))
            poured = number(data.get("poured_ml"), -MAX_ML, MAX_ML)      # an empty scale can read a bit below 0
            result = data.get("result") if data.get("result") in RESULTS else "error"
            self.store.add_pour(
                s["id"], now, int(step), code, name or code, result,
                alcohol=any(p["alcohol"] for p in s["plan"] if p["code"] == code),
                valve=number(data.get("valve"), 1, 99), target_ml=number(data.get("ml"), 0, MAX_ML),
                ml=None if poured is None else max(0, round(poured)), duration_s=duration,
                first_s=number(data.get("first_s"), 0, 3600), first_pour_s=max(0.0, round(begin - s["start"], 1)))

    def _progress(self, payload, now):
        if not self.session:
            return
        self.session["last"] = now
        text = payload.strip().lower()
        if text == "end":
            if not self.session["structured"]:     # an old controller sends no dose_done
                self.store.finish_dose(self.session["id"], now, "ok")
                self.session = None
                self._set_live("idle")
            return
        try:
            value = float(text)
        except ValueError:
            return
        if value == value and 0 <= value <= 100:
            self.live["progress"] = round(value)

    def _dose_done(self, data, now):
        s = self.session
        if not data or not s:
            return
        status = data.get("status")
        if status not in ("ok", "partial", "failed", "aborted"):
            return
        failed = [label(f, 50) for f in (data.get("failed") or [])][:20]
        duration = min(max(float(data.get("duration_s") or 0), 0.0), 86400.0) or None
        ended = self._happened(data, now)
        abort_s = s.get("abort_s", duration or max(0.0, ended - s["start"])) if status == "aborted" else None
        self.store.finish_dose(s["id"], ended, status, duration, failed, abort_s)
        self.session = None
        self._set_live("idle")
        self.on_notice("dose_" + status, drink_name(s["drink"]))

    # ------------------------------------------------------------ display --
    def _ui(self, data, now):
        if not data or data.get("action") not in UI_ACTIONS:
            return
        action, form = data["action"], UI_ACTIONS[data["action"]]
        detail = str(data.get("detail") or "")[:100]
        self.store.add_ui(now, action, detail if form and form.fullmatch(detail) else None,
                          number(data.get("seconds"), 0, 30 * 86400))

    # ------------------------------------------------------------- errors --
    def _error(self, data, now):
        if not data:
            return
        level = data.get("level") if data.get("level") in Events.LEVELS else "error"
        source = str(data.get("source") or "unknown")[:50]
        message = str(data.get("message") or "")[:300]
        self.store.add_error(now, source, level, message)
        self.on_error(level, source, renamed(message))

    # ----------------------------------------------------------- services --
    def _status(self, name, payload, now):
        if not SERVICE_RE.match(name) or len(self.services) > 50 and name not in self.services:
            return
        state = payload.strip().lower()
        if state not in ("online", "offline"):
            return
        before = self.services.get(name, {}).get("state")
        self.services[name] = {"state": state, "ts": now}
        if before != state:
            self.store.add_event(now, "service", "%s %s" % (name, state))
            if state == "offline" and before == "online":
                self.on_error("error", "service", "Dienst %s ist offline" % name)

    def _learn_drinks(self, payload):
        try:
            data = json.loads(payload)
            for d in data.get("drinks", [])[:200]:
                drink_id = int(d["id"])
                if drink_id not in self.drink_names and len(self.drink_names) >= MAX_DRINK_NAMES:
                    continue                      # a real menu has a few dozen drinks
                self.drink_names[drink_id] = str(d["name"])[:100]
        except (ValueError, KeyError, TypeError, AttributeError, RecursionError):
            pass

    # --------------------------------------------------------------- tick --
    def tick(self, now):
        if not 0 <= now - self._flushed < FLUSH_S:
            self._flushed = now
            self.store.flush()
        s = self.session
        if s and now - s["last"] > STALE_DOSE_S:
            self._close_stale(now, "keine Meldung seit %d s" % STALE_DOSE_S)
            self._set_live("idle")
