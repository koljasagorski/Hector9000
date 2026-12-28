#!/usr/bin/env python3
# -*- coding: utf8 -*-
##
#   MatrixBot.py     Listens to commands in the Matrix chat room
#
#   A thread of StatsServer.py. It uses the account and the room of the Notifier (admin dashboard, tab
#   "Chat", or hector.env) and no extra libraries. See docs/matrix.md.
#
#     !hilfe !status !statistik !flaschen                      everybody in the room
#     !sperren !entsperren !aus !an !glocke !update !neustart  everybody in the room as well; with
#                                HECTOR_MATRIX_CONTROL=moderators only moderators and admins of the room
#
#   Everybody who can write in the room controls Hector, so:
#     - with HECTOR_MATRIX_CONTROL=moderators the rights are asked from the server for every command; no answer = no,
#     - a message only picks an entry of COMMANDS, its text never goes any further,
#     - nothing pours, pumps or cleans from the chat: nobody can see from there if a glass or a hand is below,
#     - what was written while the bot was away is never carried out, so a restart cannot repeat itself.
#

import json
import os
import re
import threading
import time
import urllib.parse

from Hector9000.utils.Notifier import PermanentError, TemporaryError

DISPLAY_NAME = "Hector9000"
CONTROL_LEVEL = 50            # moderator
SYNC_S = 30                   # the server answers after this time if nothing was written
MAX_AGE_S = 120               # older commands (the network was away) are no longer what somebody wants now
CONFIRM_S = 60                # time for "!neustart ja"
STATE_WAIT_S = 8              # so long the controller may take to confirm
PER_SENDER, PER_ROOM, WINDOW_S = 10, 40, 60.0         # commands per minute
ERROR_WAIT_S = (5, 15, 60, 300)

SERVICE_TEXT = {"open": "geöffnet 🍹", "locked": "gesperrt 🔒", "off": "ausgeschaltet 🌙"}

# word -> command
COMMANDS = {
    "hilfe": "help", "help": "help", "befehle": "help",
    "status": "status",
    "statistik": "stats", "statistiken": "stats", "stats": "stats",
    "flaschen": "bottles", "bottles": "bottles",
    "sperren": "locked", "lock": "locked",
    "entsperren": "open", "unlock": "open",
    "aus": "off", "ausschalten": "off", "off": "off",
    "an": "open", "ein": "open", "einschalten": "open", "on": "open",
    "glocke": "bell", "bell": "bell",
    "update": "update",
    "neustart": "reboot", "reboot": "reboot",
    "neustart ja": "reboot_yes", "reboot ja": "reboot_yes",
}
PUBLIC = ("help", "status", "stats", "bottles")

HELP = """Das kann ich:
!status – wie es mir geht
!statistik – was ich gemixt habe
!flaschen – was noch in den Flaschen ist
Steuern:
!sperren / !entsperren – keine Bestellungen annehmen / wieder annehmen
!aus / !an – Display, LEDs und Glocke aus und gesperrt / wieder da
!glocke – einmal läuten
!update – neue Version einspielen, wenn es eine gibt
!neustart – den Raspberry Pi neu starten"""

_CALL = re.compile(r"^(?:!\s*|@?hector(?:9000)?(?::[a-z0-9.\-]+(?::\d+)?)?\s*[:,]?\s+)", re.IGNORECASE)


def parse(body):
    """The command in a message, "" for an unknown one, None if Hector was not spoken to."""
    if not isinstance(body, str) or len(body) > 200:
        return None
    call = _CALL.match(body.strip())
    if not call:
        return None
    words = " ".join(body.strip()[call.end():].lower().split()).rstrip("!.?")
    if not words:
        return None
    return COMMANDS.get(words, "")


def may_control(user, create, levels):
    """create: the whole m.room.create event, levels: content of m.room.power_levels.
    Only people who are named count: a room that gives everybody a high level opens nothing here."""
    content = create.get("content")
    content = content if isinstance(content, dict) else {}
    try:
        version = int(content.get("room_version", 1))
    except (TypeError, ValueError):
        version = 0
    if version >= 12:       # the creators stand above all levels and are not listed there
        more = content.get("additional_creators")
        if user == create.get("sender") or (isinstance(more, list) and user in more):
            return True
    users = levels.get("users")
    level = users.get(user) if isinstance(users, dict) else None
    return isinstance(level, int) and not isinstance(level, bool) and level >= CONTROL_LEVEL


def number(value, digits=0):
    """1234.5 -> 1.234,5"""
    return "{:,.{}f}".format(value, digits).replace(",", " ").replace(".", ",").replace(" ", ".")


def duration(seconds):
    minutes = int(seconds // 60)
    if minutes < 60:
        return "%d min" % minutes
    if minutes < 48 * 60:
        return "%d h %d min" % (minutes // 60, minutes % 60)
    return "%d Tagen" % (minutes // 1440)


class MatrixBot:

    def __init__(self, app, clock=time.time, sleep=time.sleep, log=print):
        self.app, self.clock, self.sleep, self.log = app, clock, sleep, log
        self.backend = None           # the one self.user and self.since belong to
        self.user = self.since = None
        self._calls = {}              # sender -> times of the last commands
        self._reboot_asked = {}       # sender -> time
        self._txn = 0
        self._errors = 0
        self._last_error = None

    # -------------------------------------------------------------- loop ---
    def start(self):
        threading.Thread(target=self.run, name="matrix-bot", daemon=True).start()

    def run(self):
        while True:
            self.sleep(self.step())

    def step(self):
        """One round. Returns how many seconds to wait before the next one, never raises."""
        try:
            backend = next((b for b in list(self.app.notifier.backends) if hasattr(b, "api")), None)
            if backend is None:
                self.backend = None
                return 10
            if backend is not self.backend:
                self._begin(backend)
            self._sync()
            if self._errors:
                self.log("matrix bot: connected again")
            self._errors, self._last_error = 0, None
            return 0
        except Exception as e:
            wait = ERROR_WAIT_S[min(self._errors, len(ERROR_WAIT_S) - 1)]
            if isinstance(e, PermanentError):
                self.backend, wait = None, ERROR_WAIT_S[-1]      # wrong token or not in the room: from the beginning
            if isinstance(e, TemporaryError) and e.retry_after:
                wait = max(wait, min(e.retry_after, 3600))
            self._errors += 1
            if str(e) != self._last_error:                       # once, not every few seconds
                self._last_error = str(e)
                self.log("matrix bot: %s" % (e if isinstance(e, (PermanentError, TemporaryError)) else repr(e)))
            return wait

    @staticmethod
    def _quote(text):
        return urllib.parse.quote(text, safe="")

    def _begin(self, backend):
        self.backend = None
        user = backend.api("GET", "account/whoami").get("user_id")
        if not isinstance(user, str) or not user:
            raise TemporaryError("Matrix: unverständliche Antwort")
        backend.join()
        self._name(backend, user)
        # only where the conversation is now, nothing of what was said before
        self.since = self._ask(backend, None, 0)["next_batch"]
        self.user, self.backend = user, backend
        self.log("matrix bot: listening as %s" % user)

    def _name(self, backend, user):
        path = "profile/%s/displayname" % self._quote(user)
        try:
            if backend.api("GET", path).get("displayname") != DISPLAY_NAME:
                backend.api("PUT", path, {"displayname": DISPLAY_NAME})
        except PermanentError as e:            # a server may forbid it: no reason not to listen
            self.log("matrix bot: name not set: %s" % e)

    def _ask(self, backend, since, wait_s):
        none = {"types": []}
        query = {"timeout": int(wait_s * 1000), "filter": json.dumps({
            "presence": none, "account_data": none,
            "room": {"rooms": [backend.room], "ephemeral": none, "account_data": none, "state": none,
                     "timeline": {"types": ["m.room.message"], "limit": 20 if since else 1}}})}
        if since:
            query["since"] = since
        answer = backend.api("GET", "sync", query=query, timeout=wait_s + 20)
        if not isinstance(answer.get("next_batch"), str):
            raise TemporaryError("Matrix: unverständliche Antwort")
        return answer

    def _sync(self):
        answer = self._ask(self.backend, self.since, SYNC_S)
        self.since = answer["next_batch"]      # first: whatever happens now, no message comes twice
        try:
            events = answer["rooms"]["join"][self.backend.room]["timeline"]["events"]
        except (KeyError, TypeError):
            return
        for event in events if isinstance(events, list) else []:
            try:
                self.on_event(event)
            except Exception as e:
                self.log("matrix bot: message failed: %r" % e)

    # ---------------------------------------------------------- messages ---
    def on_event(self, event):
        content, sender = event.get("content"), event.get("sender")
        if event.get("type") != "m.room.message" or not isinstance(content, dict) or not isinstance(sender, str):
            return
        if sender == self.user or content.get("msgtype") != "m.text":       # bots answer with m.notice
            return
        relation = content.get("m.relates_to")
        if isinstance(relation, dict) and relation.get("rel_type") == "m.replace":
            return                    # an old message was corrected
        age = (event.get("unsigned") or {}).get("age")
        sent = event.get("origin_server_ts")
        if age is None and isinstance(sent, (int, float)):      # Synapse: no age for people of other servers
            age = self.clock() * 1000 - sent
        if not isinstance(age, (int, float)) or age > MAX_AGE_S * 1000:
            return
        command = parse(content.get("body"))
        if command is None or not self._allowed(sender):
            return
        self.reply(self.answer(command, sender))

    def _allowed(self, sender):
        """Against floods: a limit for everyone, and one for the room."""
        now = self.clock()
        self._calls = {s: t for s, t in ((s, [x for x in t if 0 <= now - x < WINDOW_S])
                                         for s, t in self._calls.items()) if t}
        mine = self._calls.setdefault(sender, [])
        if len(mine) >= PER_SENDER or sum(len(t) for t in self._calls.values()) >= PER_ROOM:
            return False
        mine.append(now)
        return True

    def _may_control(self, sender):
        if os.environ.get("HECTOR_MATRIX_CONTROL", "all").strip().lower() != "moderators":
            return True               # everybody who can write in the room
        room = "rooms/%s/state/" % self._quote(self.backend.room)
        create = self.backend.api("GET", room + "m.room.create", query={"format": "event"})
        return may_control(sender, create, self.backend.api("GET", room + "m.room.power_levels"))

    def answer(self, command, sender):
        if command == "help":
            return HELP
        if command == "":
            return "Das kenne ich nicht. !hilfe zeigt, was ich kann."
        if command in PUBLIC:
            return getattr(self, "_" + command)()
        try:
            allowed = self._may_control(sender)
        except (PermanentError, TemporaryError) as e:
            self.log("matrix bot: rights not checked: %s" % e)
            return "Ich kann gerade nicht prüfen, ob du das darfst. Bitte gleich noch einmal versuchen."
        if not allowed:
            return "Das dürfen nur Moderatoren dieses Raums."
        if command in SERVICE_TEXT:
            return self._set_service(command)
        if command == "reboot":
            self._reboot_asked = {sender: self.clock()}
            return "Wirklich neu starten? Dann schreib innerhalb einer Minute: !neustart ja"
        if command == "reboot_yes":
            if not 0 <= self.clock() - self._reboot_asked.pop(sender, float("-inf")) <= CONFIRM_S:
                return "Schreib zuerst !neustart."
            return self._do("reboot", "Ich starte neu und bin in etwa zwei Minuten wieder da.")
        if command == "update":
            return self._do("update", "Ich sehe nach, ob es eine neue Version gibt, und spiele sie ein.")
        return self._do("bell", "🔔")

    def _do(self, name, text, args=None):
        body = json.loads(self.app.action(name, args or {}, source="chat")[2].decode("utf-8"))
        return text if body.get("ok") else "Geht nicht: %s" % body.get("error")

    def _set_service(self, state):
        if self.app.service == state:
            return "Ich bin schon %s." % SERVICE_TEXT[state]
        busy = self.app.recorder.live.get("state") == "dosing"
        done = self._do("service", None, {"state": state})
        if done:
            return done
        if busy:          # the controller listens again when the drink is finished
            return "Der Drink, den ich gerade mixe, wird noch fertig. Danach bin ich %s." % SERVICE_TEXT[state]
        for _ in range(STATE_WAIT_S * 5):
            if self.app.service == state:
                return "Ich bin jetzt %s." % SERVICE_TEXT[state]
            self.sleep(0.2)
        return "Meine Steuerung hat das nicht bestätigt. !status zeigt, wie es steht."

    # ----------------------------------------------------------- answers ---
    def _status(self):
        live, health = self.app.recorder.live, self.app.last_health or {}
        lines = ["Ich bin %s." % SERVICE_TEXT.get(self.app.service, "in unbekanntem Zustand")]
        if live.get("state") == "dosing":
            lines.append("Ich mixe gerade: %s (%d %%)" % (live.get("drink") or "einen Drink", live.get("progress") or 0))
        away = sorted(n for n, s in dict(self.app.recorder.services).items() if s.get("state") != "online")
        if away:
            lines.append("⚠️ Nicht erreichbar: " + ", ".join(away))
        facts = []
        if health.get("uptime") is not None:
            facts.append("läuft seit " + duration(health["uptime"]))
        if health.get("cpu_temp") is not None:
            facts.append("CPU %s °C" % number(health["cpu_temp"], 1))
        if facts:
            lines.append(("Raspberry Pi: " + ", ".join(facts)))
        return "\n".join(lines)

    def _stats(self):
        s = self.app.public_stats()
        recent, totals = s["recent"], s["totals"]
        lines = ["Heute: %d Drinks, %s l" % (recent["today"], number(recent["today_ml"] / 1000.0, 1)),
                 "Letzte Stunde: %d · Gestern: %d" % (recent["last_hour"], recent["yesterday"]),
                 "Insgesamt: %d Drinks, %s l, davon %d mit Alkohol" % (
                     totals["served"], number(totals["volume_ml"] / 1000.0, 1), totals["alcoholic"])]
        if s["by_drink"]:
            lines.append("Am beliebtesten: " + ", ".join(
                "%s (%d)" % (d["name"], d["count"]) for d in s["by_drink"][:3]))
        if recent["since_last_s"] is not None:
            lines.append("Letzter Drink vor " + duration(recent["since_last_s"]))
        return "\n".join(lines)

    def _bottles(self):
        known = self.app.bottle_names()
        lines = []
        for b in self.app.store.bottle_levels(self.clock(), known):
            if b["code"] not in known:
                continue              # not connected any more
            left = b["remaining_ml"]
            if b["code"] in self.app.empty:
                lines.append("%s: leer, bitte wechseln" % b["name"])
                continue
            lines.append("%s: %s" % (b["name"], "unbekannt" if left is None else "ca. %d ml von %d ml" % (
                left, b["capacity_ml"])))
        return "\n".join(lines) or "Ich weiß gerade nicht, was angeschlossen ist."

    def reply(self, text):
        """m.notice: other bots do not answer it. The empty m.mentions keeps names in the text from ringing anybody."""
        self._txn += 1
        path = "rooms/%s/send/m.room.message/hbot-%d-%d" % (
            self._quote(self.backend.room), int(self.clock() * 1000), self._txn)
        for last in (False, True):
            try:
                self.backend.api("PUT", path, {"msgtype": "m.notice", "body": text, "m.mentions": {}})
                return
            except TemporaryError as e:
                if last or (e.retry_after or 0) > 15:
                    raise
                self.sleep(e.retry_after or 2)
