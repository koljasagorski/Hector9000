#!/usr/bin/env python3
# -*- coding: utf8 -*-
##
#   MatrixBot.py     Listens to commands in the Matrix chat room
#
#   A thread of StatsServer.py. It uses the account and the room of the Notifier (admin dashboard, tab
#   "Chat", or hector.env) and no extra libraries. See docs/matrix.md.
#
#     !hilfe !status !statistik !einkauf !flaschen !karte !fahrplan !zuletzt !fehler !waage    everybody in the room
#     !defekt !wichtig !sperren !entsperren !aus !an !glocke !update !neustart !leer !voll !licht      everybody in the room as well; with
#                                HECTOR_MATRIX_CONTROL=moderators only moderators and admins of the room
#     !abbrechen !alkohol !flasche sperren/frei !text          only moderators and admins of the room; with
#                                HECTOR_MATRIX_CONTROL=open everybody
#
#   Everybody who can write in the room controls Hector, so:
#     - with HECTOR_MATRIX_CONTROL=moderators the rights are asked from the server for every command; no answer = no,
#     - a message only picks an entry of COMMANDS or ARGUMENTS. What follows the command picks a bottle or a
#       colour; only the text of !text goes any further, see clean_text(),
#     - no command gets around a protection: nothing here answers the questions of the display ("go on"),
#     - nothing pours, pumps or cleans from the chat: nobody can see from there if a glass or a hand is below,
#     - what was written while the bot was away is never carried out, so a restart cannot repeat itself.
#

import json
import os
import re
import threading
import time
import unicodedata
import urllib.parse
from datetime import datetime, timedelta, timezone

from Hector9000.utils import Events, Inventory

from Hector9000.utils.Notifier import PermanentError, TemporaryError

DISPLAY_NAME = "Hector9000"
CONTROL_LEVEL = 50            # moderator
SYNC_S = 30                   # the server answers after this time if nothing was written
MAX_AGE_S = 120               # older commands (the network was away) are no longer what somebody wants now
CONFIRM_S = 60                # time for "!neustart ja"
STATE_WAIT_S = 8              # so long the controller may take to confirm
PER_SENDER, PER_ROOM, WINDOW_S = 10, 40, 60.0         # commands per minute
ERROR_WAIT_S = (5, 15, 60, 300)
ANSWER_WAIT_S = 4             # so long the display or the hardware may take to answer a question
TEXT_MAX = 60                 # characters of !text
TEXT_S = 600                  # so long it stays on the idle screen
TOPIC_ABORT = "Hector9000/abort"
TOPIC_BOTTLE_EMPTY = "Hector9000/bottle_empty"
TOPIC_BOTTLE_LOCK = "Hector9000/bottle_lock"
TOPIC_LED = "Hector9000/LEDStrip/"

ALCOHOL_TEXT = {"1": "Alkohol ist gesperrt: am Display gibt es nur noch Drinks ohne Alkohol.",
                "0": "Alkohol ist frei: es gibt wieder alle Drinks."}
SERVICE_TEXT = {"open": "geöffnet 🍹", "locked": "gesperrt 🔒", "off": "ausgeschaltet 🌙"}

# word -> command
COMMANDS = {
    "hilfe": "help", "help": "help", "befehle": "help",
    "status": "status",
    "statistik": "stats", "statistiken": "stats", "stats": "stats",
    "flaschen": "bottles", "bottles": "bottles",
    "einkauf": "shopping", "einkaufsliste": "shopping", "bestand": "shopping", "tabelle": "shopping",
    "sperren": "locked", "lock": "locked",
    "entsperren": "open", "unlock": "open",
    "out of order": "defect", "außer betrieb": "defect", "ausser betrieb": "defect", "ooo": "defect",
    "defekt aus": "open", "defekt ende": "open", "repariert": "open",
    "aus": "off", "ausschalten": "off", "off": "off",
    "an": "open", "ein": "open", "einschalten": "open", "on": "open",
    "glocke": "bell", "bell": "bell",
    "update": "update",
    "neustart": "reboot", "reboot": "reboot",
    "neustart ja": "reboot_yes", "reboot ja": "reboot_yes",
    "karte": "menu", "cocktails": "menu", "drinks": "menu",
    "menü": "settings", "menue": "settings", "menu": "settings", "einstellungen": "settings", "settings": "settings",
    "fahrplan": "talks", "talks": "talks",
    "zuletzt": "recent", "letzte": "recent",
    "fehler": "faults", "errors": "faults",
    "waage": "scale", "gewicht": "scale", "scale": "scale",
    "abbrechen": "abort", "abbruch": "abort", "stopp": "abort", "stop": "abort", "abort": "abort",
    "alkohol aus": "alcohol_off", "alkohol sperren": "alcohol_off", "alkohol an": "alcohol_on",
    "alkohol ein": "alcohol_on", "alkohol frei": "alcohol_on", "alkohol": "alcohol",
}
# words -> command that takes what follows them
ARGUMENTS = {
    "defekt": "defect", "leer": "bottle_empty", "voll": "bottle_full",
    "flasche sperren": "bottle_lock", "flasche frei": "bottle_unlock", "flasche freigeben": "bottle_unlock",
    "flasche entsperren": "bottle_unlock", "flasche": "bottle",
    "bestand": "stock_count", "nachkauf": "stock_buy", "preis": "stock_price",
    "rückgängig": "stock_undo", "rueckgaengig": "stock_undo",
    "wichtig": "notice", "wartung": "notice", "support level": "notice", "support": "notice",
    "text": "text", "licht": "light", "led": "light",
}
PUBLIC = ("help", "status", "stats", "shopping", "bottles", "menu", "talks", "recent", "faults", "scale", "alcohol", "bottle")
# what stops a guest's drink, takes drinks off the menu or writes on the display: never for everybody by default
MODERATED = ("abort", "alcohol_off", "alcohol_on", "bottle_lock", "bottle_unlock", "text", "settings",
             "stock_count", "stock_buy", "stock_price", "stock_undo")

COLORS = {
    "rot": "#ff0000", "grün": "#00ff00", "gruen": "#00ff00", "blau": "#0000ff", "gelb": "#ffc800",
    "orange": "#ff6000", "pink": "#ff1493", "lila": "#8000ff", "türkis": "#00ffc8", "tuerkis": "#00ffc8",
    "weiß": "#ffffff", "weiss": "#ffffff",
}
COLOR_NAMES = "rot, grün, blau, gelb, orange, pink, lila, türkis, weiß"

HELP = """Das kann ich:
!status – wie es mir geht
!statistik – was ich gemixt habe
!flaschen – was wo hängt und was noch drin ist
!einkauf – Bestand, Verbrauch je Tag und Einkaufsliste für morgen
!karte – welche Cocktails es gibt und was gerade nicht geht
!zuletzt – die letzten Drinks
!fehler – die letzten Fehler
!waage – was die Waage gerade wiegt
!fahrplan – die nächsten Talks
Steuern:
!sperren / !entsperren – keine Bestellungen annehmen / wieder annehmen
!defekt – „Out of order“ aufs Display und sperren, gern mit Grund: !defekt Pumpe klemmt (zurück mit !entsperren)
!wichtig 1 – Wartungsseite aufs Display, mit Support Level 1, 2 oder 3; bleibt bis zum Enter am Display (!wichtig aus nimmt sie weg)
!aus / !an – Display, LEDs und Glocke aus und gesperrt / wieder da
!leer Rum / !voll Rum – Flasche als leer melden / ist gewechselt
!licht rot – LEDs für eine Minute färben (!licht zeigt die Farben)
!glocke – einmal läuten
!update – neue Version einspielen, wenn es eine gibt
!neustart – den Raspberry Pi neu starten
Nur Moderatoren:
!menü – Einstellungen am Display öffnen, ohne Kennwort
!abbrechen – den laufenden Drink stoppen
!alkohol aus / !alkohol an – keine Drinks mit Alkohol / wieder alle
!flasche sperren Rum / !flasche frei Rum – Drinks mit dieser Flasche von der Karte nehmen / zurück
!bestand Rum 4 x 0,7 12,99 – so viel ist jetzt da (Packungen x Liter, Preis je Packung)
!nachkauf Rum 6 x 0,7 11,49 – kommt zum Bestand dazu
!preis Rum 0,7 12,99 – nur den Preis eintragen
!rückgängig Rum – die letzte Eingabe zu dieser Zutat zurücknehmen
!text Hallo 40C3 – zehn Minuten lang im Leerlauf aufs Display (!text aus nimmt es weg)"""

STOCK_USAGE = {
    "count": "So geht es: !bestand Rum 4 x 0,7 12,99 (4 Packungen mit 0,7 Litern sind da, je 12,99 €). Angebrochene zählen mit: 4,5 x 0,7",
    "buy": "So geht es: !nachkauf Rum 6 x 0,7 11,49 (6 Packungen mit 0,7 Litern dazu, je 11,49 €)",
    "price": "So geht es: !preis Rum 0,7 12,99 (eine Packung mit 0,7 Litern kostet 12,99 €)",
}

_CALL = re.compile(r"^(?:!\s*|@?hector(?:9000)?(?::[a-z0-9.\-]+(?::\d+)?)?\s*[:,]?\s+)", re.IGNORECASE)


def split(body):
    """(command, what follows it) of a message, ("", "") for an unknown one, None if Hector was not spoken to."""
    if not isinstance(body, str) or len(body) > 200:
        return None
    call = _CALL.match(body.strip())
    if not call:
        return None
    said = unicodedata.normalize("NFC", body.strip()[call.end():]).split()     # "ü" can be two characters
    words = " ".join(said).lower().rstrip("!.?")
    if not words:
        return None
    if words in COMMANDS:
        return COMMANDS[words], ""
    for n in (2, 1):
        command = ARGUMENTS.get(" ".join(said[:n]).lower().rstrip("!.?:")) if len(said) >= n else None
        if command:
            return command, " ".join(said[n:])
    return "", ""


def parse(body):
    """The command in a message, "" for an unknown one, None if Hector was not spoken to."""
    found = split(body)
    return found and found[0]


def fold(text):
    """What people type or dictate for a bottle: "Wodka", "vodka " and "VODKA." are the same."""
    text = unicodedata.normalize("NFKD", str(text).lower().replace("ß", "ss"))
    return "".join(c for c in text if c.isalnum()).replace("w", "v")


def find_bottle(said, names):
    """names: code -> name of what is connected. Returns (code, None) or (None, why not)."""
    wanted = fold(said)
    known = ", ".join(sorted(names.values())) or "nichts"
    if not wanted:
        return None, "Welche Flasche? Angeschlossen: %s" % known
    exact = [c for c, n in names.items() if wanted in (fold(c), fold(n))]
    close = exact or [c for c, n in names.items() if fold(n).startswith(wanted) or fold(c).startswith(wanted)]
    if len(close) == 1:
        return close[0], None
    if close:
        return None, "Das passt auf mehrere: %s" % ", ".join(sorted(names[c] for c in close))
    return None, "Die Flasche kenne ich nicht. Angeschlossen: %s" % known


def clean_text(said):
    """What may stand on the display for everybody to see: (text, None) or (None, why not).
    One short line of visible characters, nothing that steers a text (direction, joiners) and no address.
    The display writes it as text, never as HTML."""
    text = " ".join("".join(" " if c.isspace() else c for c in str(said)
                            if c.isspace() or unicodedata.category(c)[0] != "C").split())
    if not text:
        return None, "Schreib den Text dahinter, zum Beispiel: !text Hallo 40C3"
    if len(text) > TEXT_MAX:
        return None, "Das ist zu lang: höchstens %d Zeichen, das sind %d." % (TEXT_MAX, len(text))
    if re.search(r"://|www\.|\w\.(de|com|org|net|io|eu)\b", text, re.IGNORECASE):
        return None, "Adressen zeige ich nicht an."
    return text, None


def clock_time(seconds):
    """The congress is in Germany, whatever the clock of the Pi thinks where it is."""
    try:
        from zoneinfo import ZoneInfo
        zone = ZoneInfo("Europe/Berlin")
    except Exception:                 # no time zone data on this machine
        zone = timezone(timedelta(hours=1))
    return datetime.fromtimestamp(seconds, zone).strftime("%H:%M")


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
        found = split(content.get("body"))
        if found is None or not self._allowed(sender):
            return
        said = self.answer(found[0], sender, found[1])
        self.reply(*(said if isinstance(said, tuple) else (said,)))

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

    def _may_control(self, sender, command=""):
        mode = os.environ.get("HECTOR_MATRIX_CONTROL", "all").strip().lower()
        if mode != "moderators" and (mode == "open" or command not in MODERATED):
            return True               # everybody who can write in the room
        room = "rooms/%s/state/" % self._quote(self.backend.room)
        create = self.backend.api("GET", room + "m.room.create", query={"format": "event"})
        return may_control(sender, create, self.backend.api("GET", room + "m.room.power_levels"))

    def answer(self, command, sender, said=""):
        """The text, or (text, HTML)"""
        if command == "help":
            return HELP
        if command == "":
            return "Das kenne ich nicht. !hilfe zeigt, was ich kann."
        if command in PUBLIC:
            return getattr(self, "_" + command)()
        try:
            allowed = self._may_control(sender, command)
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
        if command == "bell":
            return self._do("bell", "🔔")
        return getattr(self, "_" + command)(said)

    # ---------------------------------------------------- more to control ---
    def _busy(self):
        return self.app.recorder.live.get("state") == "dosing"

    def _send(self, topic, payload, event):
        self.app.publish(topic, payload, False)
        self.app.store.add_event(self.clock(), "chat", event)

    def _wait(self, done):
        for _ in range(ANSWER_WAIT_S * 5):
            if done():
                return True
            self.sleep(0.2)
        return done()

    def _ask_mqtt(self, topic, payload):
        """The answer on topic/return as text, None if nobody answers."""
        back = topic + "/return"
        self.app.answers.pop(back, None)
        self.app.publish(topic, payload, False)
        self._wait(lambda: back in self.app.answers)
        return self.app.answers.get(back)

    def _abort(self, said):
        if not self._busy():          # an abort without a drink could stop the next one
            return "Ich mixe gerade nichts."
        drink = self.app.recorder.live.get("drink") or "Der Drink"
        self._send(TOPIC_ABORT, "1", "abort")
        if self._wait(lambda: not self._busy()):
            return "%s ist abgebrochen. Was schon im Becher ist, bleibt drin." % drink
        return "Der Abbruch ist gesendet, aber meine Steuerung hat ihn noch nicht bestätigt. !status zeigt, wie es steht."

    def _bottle_empty(self, said):
        code, why = find_bottle(said, self.app.bottle_names())
        if not code:
            return why
        name = self.app.bottle_names()[code]
        if code in self.app.empty:
            return "%s steht schon als leer drin." % name
        self._send(TOPIC_BOTTLE_EMPTY, code, "bottle_empty " + code)
        if self._wait(lambda: code in self.app.empty):
            return "%s ist als leer gemeldet. Drinks damit gibt es erst wieder nach !voll %s." % (name, name)
        return "Meine Steuerung hat das nicht bestätigt. !flaschen zeigt, wie es steht."

    def _bottle_full(self, said):
        code, why = find_bottle(said, self.app.bottle_names())
        if not code:
            return why
        name = self.app.bottle_names()[code]
        was_empty = code in self.app.empty
        done = self._do("refill", None, {"code": code})
        if done:
            return done
        if was_empty and not self._wait(lambda: code not in self.app.empty):
            return "Meine Steuerung hat das nicht bestätigt. !flaschen zeigt, wie es steht."
        return "%s ist wieder voll." % name + (" Gesperrt ist die Flasche aber noch." if code in self.app.locked else "")

    def _lock_bottle(self, said, locked):
        code, why = find_bottle(said, self.app.bottle_names())
        if not code:
            return why
        name = self.app.bottle_names()[code]
        if (code in self.app.locked) == locked:
            return "%s ist schon %s." % (name, "gesperrt" if locked else "frei")
        self._send(TOPIC_BOTTLE_LOCK, json.dumps({"code": code, "locked": locked}),
                   "bottle_%s %s" % ("lock" if locked else "unlock", code))
        if not self._wait(lambda: (code in self.app.locked) == locked):
            return "Meine Steuerung hat das nicht bestätigt. !flaschen zeigt, wie es steht."
        if locked:
            return "%s ist gesperrt: Drinks damit sind von der Karte, bis jemand !flasche frei %s schreibt." % (name, name)
        return "%s ist wieder frei." % name + (" Leer ist die Flasche aber noch." if code in self.app.empty else "")

    def _bottle_lock(self, said):
        return self._lock_bottle(said, True)

    def _bottle_unlock(self, said):
        return self._lock_bottle(said, False)

    def _bottle(self):
        return "So geht es: !flasche sperren Rum oder !flasche frei Rum. !flaschen zeigt, was angeschlossen ist."

    def _set_alcohol(self, locked):
        told = self._ask_mqtt(Events.TOPIC_NO_ALCOHOL, "1" if locked else "0")
        if told not in ("0", "1"):
            return "Das Display hat nicht geantwortet, es ist also nichts geändert."
        self.app.store.add_event(self.clock(), "chat", "alcohol " + ("off" if locked else "on"))
        return ALCOHOL_TEXT[told]

    def _alcohol_off(self, said):
        return self._set_alcohol(True)

    def _alcohol_on(self, said):
        return self._set_alcohol(False)

    def _alcohol(self):
        return ALCOHOL_TEXT.get(self._ask_mqtt(Events.TOPIC_NO_ALCOHOL, "?"),
                                "Das Display antwortet nicht, ich weiß es gerade nicht.")

    def _stock(self, kind, said):
        known = self.app.bottle_names()
        found = Inventory.parse_entry(kind, said) if kind != "undo" else (said, {})
        if not found:
            return STOCK_USAGE[kind]
        code, why = find_bottle(found[0], known)
        if not code:
            return why
        answer = self.app.stock_entry({"undo": code} if kind == "undo" else dict(found[1], code=code), self.clock(), "chat")
        if not answer["ok"]:
            return "%s: %s" % (known[code], answer["error"])
        now = "jetzt %s l" % Inventory.liters(answer["stock_ml"]) if answer["stock_ml"] is not None else "der Bestand fehlt noch"
        if kind == "undo":
            return "%s: letzte Eingabe zurückgenommen, %s." % (known[code], now)
        before = "" if kind != "count" or answer["before_ml"] is None else " (gerechnet waren %s l)" % Inventory.liters(answer["before_ml"])
        row = next((r for r in self.app.inventory.report(self.clock())["rows"] if r["code"] == code), {})
        price = "%s € je %s" % (Inventory.euro(row["cents"]), Inventory.size(row["pack_ml"])) if row.get("cents") is not None else "Preis fehlt noch"
        return "%s: %s%s, %s. Falsch? !rückgängig %s" % (known[code], now, before, price, known[code])

    def _stock_count(self, said):
        return self._stock("count", said)

    def _stock_buy(self, said):
        return self._stock("buy", said)

    def _stock_price(self, said):
        return self._stock("price", said)

    def _stock_undo(self, said):
        return self._stock("undo", said)

    def _settings(self, said):
        """Nobody at the bar can watch the password being typed. The display closes the menu again by itself."""
        told = self._ask_mqtt(Events.TOPIC_OPEN_SETTINGS, "1")
        if told == "open":
            self.app.store.add_event(self.clock(), "chat", "open_settings")
            return "Das Menü ist offen. Wenn es niemand antippt, geht es nach einer Minute wieder zu."
        if told == "busy":
            return "Gerade ist ein Drink auf dem Display. Gleich noch einmal versuchen."
        if told == "update":
            return "Gerade wird ein Update eingespielt. Danach noch einmal versuchen."
        return "Das Display hat nicht geantwortet."

    def _text(self, said):
        if said.strip().lower() in ("aus", "weg", "off", "löschen"):
            self.app.show_text(None, self.clock())
            return "Der Text ist weg."
        text, why = clean_text(said)
        if not text:
            return why
        self.app.show_text(text, self.clock(), TEXT_S)
        self.app.store.add_event(self.clock(), "chat", "text " + text)
        return "Steht %d Minuten lang im Leerlauf unten auf dem Display: %s" % (TEXT_S // 60, text)

    def _notice(self, said):
        """The page "technical maintenance" covers the display until somebody presses "Enter" there."""
        word = said.strip().lower().rstrip("!.?")
        if word.startswith("level "):
            word = word[6:].strip()
        if word in ("aus", "weg", "ende", "fertig", "off"):
            if not self.app.notice:
                return "Auf dem Display ist gerade keine Wartungsseite."
            self.app.notice = None
            self.app.publish(Events.TOPIC_NOTICE, "", True)
            self.app.store.add_event(self.clock(), "chat", "notice off")
            return "Die Wartungsseite ist weg, das Display ist wieder frei."
        if word not in ("", "1", "2", "3"):
            return "So geht es: !wichtig 1, !wichtig 2 oder !wichtig 3. Zurück mit Enter am Display oder !wichtig aus."
        level = int(word or 0)
        event = Events.notice_event(level, self.clock())
        self.app.notice = Events.clean_notice(json.loads(event))
        self.app.publish(Events.TOPIC_NOTICE, event, True)
        self.app.store.add_event(self.clock(), "chat", "notice %d" % level)
        text = "🛠️ Wartungsseite%s fürs Display: „Das Gerät braucht gerade technische Wartung, ein Techniker ist bereits " \
               "auf dem Weg.“ Sie bleibt, bis dort jemand Enter drückt, oder bis !wichtig aus." % (
                   " mit Support Level %d" % level if level else "")
        if self.app.service == "off":
            return text + " Das Display ist gerade aus, zu sehen ist sie erst nach !an oder einer Berührung."
        if self._busy():
            return text + " Der Drink, den ich gerade mixe, wird vorher noch fertig."
        return text

    def _light(self, said):
        word = said.strip().lower().rstrip("!.?")
        if word in ("aus", "off", "normal"):
            self.app.publish(TOPIC_LED + "deselect", "1", False)
            return "Die LEDs machen wieder ihr Programm."
        if word not in COLORS:
            return "Farben: %s. Zum Beispiel !licht rot, zurück mit !licht aus." % COLOR_NAMES
        if self.app.service == "off":
            return "Ich bin ausgeschaltet, die LEDs bleiben dunkel."
        if self._busy():              # the strip shows how far the drink is
            return "Ich mixe gerade, da zeigen die LEDs den Drink. Gleich noch einmal versuchen."
        self._send(TOPIC_LED + "select", COLORS[word], "light " + word)
        return "Die LEDs leuchten eine Minute lang %s." % word

    def _do(self, name, text, args=None):
        body = json.loads(self.app.action(name, args or {}, source="chat")[2].decode("utf-8"))
        return text if body.get("ok") else "Geht nicht: %s" % body.get("error")

    def _defect(self, said):
        """The reason goes into this room and the list of errors, never on the display."""
        if self.app.fault:
            return "Ich bin schon %s." % self._fault()
        reason = ""
        if said.strip():
            reason, why = clean_text(said)
            if not reason:
                return why
        busy = self._busy()
        done = self._do("fault", None, {"reason": reason})
        if done:
            return done
        if busy:
            return "Der Drink, den ich gerade mixe, wird noch fertig. Danach bin ich außer Betrieb. Sofort stoppen: !abbrechen (nur Moderatoren)."
        for _ in range(STATE_WAIT_S * 5):
            if self.app.fault:
                return "🚨 Ich bin jetzt außer Betrieb und gesperrt. Auf dem Display steht „Out of order“. Wenn alles wieder geht: !entsperren"
            self.sleep(0.2)
        return "Meine Steuerung hat das nicht bestätigt. !status zeigt, wie es steht."

    def _fault(self):
        fault = self.app.fault
        return "außer Betrieb 🚨 seit %s%s" % (clock_time(fault["ts"]), fault["reason"] and " (%s)" % fault["reason"][:160])

    def _set_service(self, state):
        if self.app.service == state:
            if self.app.fault:
                return "Ich bin %s und %s. Wenn alles wieder geht: !entsperren" % (self._fault(), SERVICE_TEXT[state])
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
        if self.app.fault:
            lines.append("Ich bin %s. Wenn alles wieder geht: !entsperren" % self._fault())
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
        names = self.app.bottle_names()
        for title, codes in (("Leer", self.app.empty), ("Gesperrt", self.app.locked)):
            if codes:
                lines.append("%s: %s" % (title, ", ".join(sorted(names.get(c, c) for c in codes))))
        if self.app.chat_text:
            lines.append("Text am Display: " + self.app.chat_text[0])
        if self.app.notice:
            level = self.app.notice["level"]
            lines.append("Wartungsseite am Display%s, bis dort jemand Enter drückt (oder !wichtig aus)" % (
                " mit Support Level %d" % level if level else ""))
        versions = ["%s %s" % (title, str(v["rev"])[:7]) for title, v in (
            (title, (self.app.versions or {}).get(key)) for key, title in (("backend", "Maschine"), ("webui", "Display")))
            if isinstance(v, dict) and v.get("rev")]
        if versions:
            lines.append("Version: " + ", ".join(versions))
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
        lines += self._money()
        if recent["since_last_s"] is not None:
            lines.append("Letzter Drink vor " + duration(recent["since_last_s"]))
        return "\n".join(lines)

    def _money(self):
        money = self.app.money(self.clock())
        if not money:
            return []
        lines = ["Erwartete Spenden (4 € mit, 2 € ohne Alkohol): heute %s €, insgesamt %s €" % (
            number(money["income_today_cents"] / 100.0), number(money["income_cents"] / 100.0))]
        if not money["priced"]:
            return lines + ["Warenwert: noch keine Einkaufspreise eingetragen"]
        lines.append("Warenwert: verbraucht heute %s €, insgesamt %s €, auf Lager %s €" % tuple(
            number(money[k] / 100.0, 2) for k in ("used_today_cents", "used_cents", "stock_cents")))
        if money["unpriced"]:
            lines.append("Ohne Preis, nicht mitgerechnet: " + ", ".join(money["unpriced"]))
        return lines

    def _shopping(self):
        return Inventory.chat_message(self.app.inventory.report(self.clock()))

    def _bottles(self):
        known = self.app.bottle_names()
        lines = []
        for b in self.app.store.bottle_levels(self.clock(), known):
            if b["code"] not in known:
                continue              # not connected any more
            left = b["remaining_ml"]
            locked = ", gesperrt 🔒" if b["code"] in self.app.locked else ""
            if b["code"] in self.app.empty:
                lines.append("%s: leer, bitte wechseln%s" % (b["name"], locked))
                continue
            lines.append("%s: %s%s" % (b["name"], "unbekannt" if left is None else "ca. %d ml von %d ml" % (
                left, b["capacity_ml"]), locked))
        return "\n".join(lines) or "Ich weiß gerade nicht, was angeschlossen ist."

    def _menu(self):
        back = Events.TOPIC_DRINKS + "/return"
        before = self.app.answers.get(back)
        # the controller answers only after the drink it is making: then what it told the display last
        raw = before if self._busy() else self._ask_mqtt(Events.TOPIC_DRINKS, "true") or before
        try:
            drinks = [d for d in json.loads(raw)["drinks"] if isinstance(d, dict) and isinstance(d.get("name"), str)]
        except (TypeError, ValueError, KeyError):
            return "Meine Steuerung antwortet gerade nicht, ich kenne die Karte nicht."
        missing = self.app.missing
        there = [d for d in drinks if str(d.get("id")) not in missing]
        lines = []
        for title, alcohol in (("Mit Alkohol", True), ("Ohne Alkohol", False)):
            names = [d["name"][:40] for d in there if (d.get("alcohol") is not False) == alcohol]
            if names:
                lines.append("%s: %s" % (title, ", ".join(names[:40])))
        gone = ["%s (%s fehlt)" % (d["name"][:40], ", ".join(missing[str(d.get("id"))][:4]) or "etwas")
                for d in drinks if str(d.get("id")) in missing]
        if gone:
            lines.append("Geht gerade nicht: " + ", ".join(gone[:40]))
        return "\n".join(lines) or "Auf der Karte steht gerade nichts."

    def _talks(self):
        now, talks = self.clock(), self.app.talks.get("talks")
        coming = [t for t in (talks if isinstance(talks, list) else []) if isinstance(t, dict)
                  and isinstance(t.get("start"), (int, float)) and t["start"] > now and t.get("title")][:5]
        if not coming:
            return "Ich kenne gerade keine kommenden Talks."
        return "\n".join("%s %s: %s" % (clock_time(t["start"]), str(t.get("room") or "")[:30], str(t["title"])[:80])
                         for t in coming)

    def _recent(self):
        words = {"ok": "", "partial": " (unvollständig)", "failed": " (fehlgeschlagen)", "aborted": " (abgebrochen)",
                 "running": " (läuft)"}
        lines = ["%s %s%s" % (clock_time(d["ts"]), str(d["drink"])[:40], words.get(d.get("status"), ""))
                 for d in self.app.store.recent_doses(5)]
        return "\n".join(lines) or "Ich habe noch nichts gemixt."

    def _faults(self):
        lines = ["%s %s" % (clock_time(e["ts"]), str(e["message"])[:160]) for e in self.app.store.recent_errors(5)]
        return "\n".join(lines) or "Keine Fehler bisher. 🎉"

    def _scale(self):
        if self._busy():              # the hardware answers only after the drink
            return "Ich mixe gerade, die Waage ist beschäftigt. Gleich noch einmal versuchen."
        told = self._ask_mqtt(Events.TOPIC_SCALE, "true")
        try:
            grams = float(told)
        except (TypeError, ValueError):
            grams = float("nan")
        if told is None:
            return "Die Hardware antwortet nicht."
        if grams != grams or abs(grams) > 100000:
            return "Die Waage liefert keinen Wert (wackelt etwas, oder sie ist nicht angeschlossen)."
        return "Die Waage zeigt %s g." % number(grams)

    def reply(self, text, markup=None):
        """m.notice: other bots do not answer it. The empty m.mentions keeps names in the text from ringing anybody."""
        self._txn += 1
        path = "rooms/%s/send/m.room.message/hbot-%d-%d" % (
            self._quote(self.backend.room), int(self.clock() * 1000), self._txn)
        content = {"msgtype": "m.notice", "body": text, "m.mentions": {}}
        if markup:
            content.update(format="org.matrix.custom.html", formatted_body=markup)
        for last in (False, True):
            try:
                self.backend.api("PUT", path, content)
                return
            except TemporaryError as e:
                if last or (e.retry_after or 0) > 15:
                    raise
                self.sleep(e.retry_after or 2)
