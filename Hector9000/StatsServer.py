#!/usr/bin/env python3
# -*- coding: utf8 -*-
##
#   StatsServer.py     Statistics, public stats page and admin dashboard
#
#   One small service next to the Hector server/controller/LED server:
#
#     MQTT  ->  StatsRecorder  ->  stats.db (SQLite)  ->  HTTP
#                                   |
#                      Watchdog --> Notifier --> Matrix chat (optional), commands from there: MatrixBot
#
#   HTTP (default port 8080, see below for the environment):
#     /                    public statistics page, no login, read-only
#     /api/stats           the same data as JSON
#     /admin               admin dashboard (HTTP Basic login, user "admin")
#     /api/admin/...       admin API (overview, actions, CSV export)
#     /healthz             "ok" for monitoring
#     /api/film, /film.mp4 the film for "Don Hector", only for the display of this machine, see utils/Film.py
#
#   Environment (all optional):
#     HECTOR_STATE_DIR        where stats.db and admin_password live (default: .)
#     HECTOR_STATS_PORT       default 8080          HECTOR_STATS_BIND  default 0.0.0.0
#     HECTOR_ADMIN_PASSWORD   otherwise generated once and stored in the state dir
#     HECTOR_ADMIN_REMOTE     1 (default) = /admin reachable from the network, 0 = only from
#                             this machine (use an SSH tunnel; the login is plain HTTP otherwise)
#     HECTOR_MQTT_HOST        default localhost
#     HECTOR_DB               h9k.db, only read to learn the bottle names
#                             (default: $HECTOR_STATE_DIR/h9k.db, then ./h9k.db)
#     HECTOR_EXPECT_PROCESSES comma list of server,controller,led ("" = don't check)
#     HECTOR_ENV_FILE         KEY=VALUE file, default /etc/hector9000/hector.env
#     HECTOR_SHARE_URL        link to a shared Nextcloud folder that gets a live copy of the drink
#                             statistics, HECTOR_SHARE_PASSWORD if it has one, see utils/StatsShare.py
#     HECTOR_SCHEDULE_URL     schedule of the congress for the idle screen, "off" = none, see utils/Schedule.py
#     HECTOR_MATRIX_*         Matrix bot, see utils/Notifier.py and docs/matrix.md. The admin
#                             dashboard can set these too (stored in $HECTOR_STATE_DIR/notify.json,
#                             which then wins over the environment)
#
#   Usage: python3 Hector9000/StatsServer.py [--demo] [--port N]
#          --demo  fake data and no MQTT, to look at the pages
#

import argparse
import base64
import csv
import hmac
import io
import ipaddress
import json
import os
import secrets
import signal
import socket
import sqlite3
import sys
import tempfile
import threading
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

# `python3 Hector9000/StatsServer.py` puts this folder, not the repository, on the
# import path - make the package importable even if it was never pip-installed.
_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from Hector9000.utils import Events, HectorSystem, Notifier, NotifySettings, SystemHealth  # noqa: E402
from Hector9000.utils.Film import Film  # noqa: E402
from Hector9000.utils.Inventory import Inventory, to_csv  # noqa: E402
from Hector9000.utils.MatrixBot import MatrixBot  # noqa: E402
from Hector9000.utils.Schedule import URL as SCHEDULE_URL, Schedule  # noqa: E402
from Hector9000.utils.StatsRecorder import STALE_DOSE_S, StatsRecorder  # noqa: E402
from Hector9000.utils.StatsShare import StatsShare, cell  # noqa: E402
from Hector9000.utils.StatsStore import StatsStore  # noqa: E402
from Hector9000.utils.WebSetup import ACTIONS as SETUP_ACTIONS, WebSetup  # noqa: E402
from Hector9000.utils.Watchdog import PROCESS_GRACE_S, Watchdog  # noqa: E402

WEB_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "web")
REPO_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

MAX_BODY = 4096
FACTS_S = 120             # numbers for the idle screen of the display
STATS_CACHE_S = 5
LOGIN_FAILS = 5              # per minute and address, then 429
GLOBAL_LOGIN_FAILS = 20      # per minute over all addresses, then 429 for strangers
TRUST_S = 3600               # an address that logged in successfully is exempt from the global limit this long
CUP_EPISODE_S = 30                      # the step "cup" comes every few seconds while the machine waits
CUP_MESSAGES_S = 600                    # "the cup was moved" in the chat: once in this time, the rest is counted
ANSWERS = tuple(t + "/return" for t in (Events.TOPIC_NO_ALCOHOL, Events.TOPIC_OPEN_SETTINGS, Events.TOPIC_SCALE, Events.TOPIC_DRINKS))
MAX_ANSWER = 100000                     # characters: the list of the drinks is long
FAULT_MESSAGES_H = 12                   # "out of order" and "back in service" in the chat, per hour
BOTTLE_MESSAGES_H = 24                  # "is empty" and "is back" in the chat, per hour (12 bottles, both)
DONATIONS_EVERY = 25                    # drinks: so often the chat is asked to empty the donation box
DONATIONS_TEXT = "Bitte leere meine Spendenkasse."
DONATIONS_GAP_S = 600                   # drinks come from MQTT, where anybody may invent some: not more often than this
MQTT_CHECK_S = 300          # how often to look at what changes rarely: is the MQTT broker reachable on
                            # the LAN address, which versions are installed, did a service crash
MAX_CONNECTIONS = 32         # simultaneous HTTP requests, more get a 503
REQUEST_DEADLINE = 30        # seconds for one whole request, however slowly it is sent
FILM_UPLOAD = "/api/admin/film"
FILM_DEADLINE = 180          # ... and for this one: a film over a slow Wi-Fi
MIN_PASSWORD_LENGTH = 12
# "Set clock" is done by the controller (it may use sudo, this service may not): the range is
# defined once in HectorSystem and matches deploy/sudoers.d/hector9000
SET_TIME_MIN, SET_TIME_MAX = HectorSystem.SET_TIME_MIN, HectorSystem.SET_TIME_MAX
LED_MODES = ("theme", "random", "idle", "off")

CONTENT_TYPES = {
    ".html": "text/html; charset=utf-8", ".css": "text/css; charset=utf-8",
    ".js": "application/javascript; charset=utf-8", ".json": "application/json",
    ".woff2": "font/woff2", ".woff": "font/woff", ".svg": "image/svg+xml",
    ".txt": "text/plain; charset=utf-8", ".ico": "image/x-icon", ".png": "image/png",
}

PAGES = {"/": "public.html", "/admin": "admin.html"}

# admin action -> (MQTT topic, payload, retained)
MQTT_ACTIONS = {
    "reboot": ("Hector9000/system/reboot", "true", False),
    "kiosk_exit": ("Hector9000/system/kioskExit", "true", False),
    "clean": ("Hector9000/cleanMe", "true", False),
    "dry": ("Hector9000/dryMe", "true", False),
    "open_valves": ("Hector9000/openAllValves", "true", False),
    "close_valves": ("Hector9000/closeAllValves", "true", False),
    "update": ("Hector9000/system/update", "true", False),
    "bell": ("Hector9000/ring", "manual", False),
    "abort": ("Hector9000/abort", "1", False),
}
TOPIC_SET_SERVICE = "Hector9000/set_service"
TOPIC_SET_TIME = "Hector9000/system/setTime"
BUSY_BLOCKS = ("clean", "dry", "open_valves", "reboot", "set_time")   # not while a drink is being made


def log(message):
    print("StatsServer: " + str(message), flush=True)


def load_env_file(path):
    """Read KEY=VALUE lines into os.environ without overriding what is already set."""
    try:
        with open(path) as f:
            for line in f:
                line = line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                key, _, value = line.partition("=")
                os.environ.setdefault(key.strip(), value.strip().strip("'\""))
    except OSError:
        pass


def load_admin_password(state_dir, env=None):
    env = os.environ if env is None else env
    if env.get("HECTOR_ADMIN_PASSWORD"):
        if len(env["HECTOR_ADMIN_PASSWORD"]) < MIN_PASSWORD_LENGTH:
            log("WARNING: HECTOR_ADMIN_PASSWORD has fewer than %d characters - "
                "anybody on the network can try to guess it" % MIN_PASSWORD_LENGTH)
        return env["HECTOR_ADMIN_PASSWORD"]
    path = os.path.join(state_dir, "admin_password")
    try:
        with open(path) as f:
            value = f.read().strip()
        if value:
            return value
    except OSError:
        pass
    value = secrets.token_urlsafe(12)
    os.makedirs(state_dir, exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(value + "\n")
    log("admin password created and stored in %s" % path)
    return value


def read_bottle_names(db_path):
    """code -> name from the hardware DB (read only; the file belongs to the hardware setup)."""
    names = {}
    if not db_path or not os.path.exists(db_path):
        return names
    try:
        con = sqlite3.connect("file:%s?mode=ro" % urllib.parse.quote(os.path.abspath(db_path)),
                              uri=True, timeout=2)
        for code, name in con.execute(
                "SELECT s.Code, i.Name FROM Servos s LEFT JOIN Ingredients i ON i.Code = s.Code WHERE s.Code != ''"):
            names[code] = name or code
        con.close()
    except sqlite3.Error:
        pass
    return names


def find_hardware_db(env, state_dir):
    """h9k.db: explicit HECTOR_DB, else the state dir (slim OS), else the working dir (old setup)."""
    if env.get("HECTOR_DB"):
        return env["HECTOR_DB"]
    for candidate in (os.path.join(state_dir, "h9k.db"), "h9k.db"):
        if os.path.exists(candidate):
            return candidate
    return None


class StatsApp:
    """All behaviour of the service without sockets, so it can be tested directly."""

    def __init__(self, store, recorder, notifier, publish, admin_password, health=None,
                 bottle_names=None, backend_dir=REPO_DIR, webui_dir=None,
                 clock=time.time, web_dir=WEB_DIR, admin_remote=True, state_dir=None, env=None):
        self.store, self.recorder, self.notifier = store, recorder, notifier
        self.state_dir = state_dir            # where notify.json lives; None = settings not editable
        self.env = dict(os.environ if env is None else env)
        self._notify_lock = threading.Lock()
        self.publish = publish
        self.password = admin_password
        self.health = health or SystemHealth.snapshot
        self.bottle_names = bottle_names or (lambda: {})
        self.inventory = Inventory(store, self.bottle_names)
        self.backend_dir, self.webui_dir = backend_dir, webui_dir
        self.clock = clock
        self.web_dir = web_dir
        self._cache = (0, None)
        self._stats_lock = threading.Lock()
        self._stats_cost = 0.0                # seconds the last computation of the statistics took
        self._fails = {}
        self._fails_all = []
        self._trusted = {}                    # ip -> time of its last successful login
        self.admin_remote = admin_remote      # False: /admin and /api/admin only from this machine
        self.processes = None
        self.synced = None
        self.service = None               # Events.SERVICE_STATES as the controller says, None = not known
        self.fault = None                 # Events.clean_fault() while Hector is out of order
        self._fault_told = []             # when the chat was told about that
        self._opened_by_chat = float("-inf")
        self.mqtt_exposed = None          # None = not checked, [] = only local, [ports] = reachable from the network
        self._mqtt_checked = 0.0
        self.versions = None
        self.share = None                     # utils/StatsShare.py, if there is one
        self._raw = None                      # health at the last sample
        self.last_health = {}
        self.expected_processes = None
        self.watchdog = None
        self.empty = frozenset()              # codes of the bottles that the controller calls empty
        self._bottle_told = []                # when the chat was told about bottles
        self.locked = frozenset()             # codes of the bottles that the team locked
        self.missing = {}                     # drink id -> names of what it lacks, as the controller says
        self.talks = {}                       # last Events.TOPIC_TALKS
        self.answers = {}                     # topic in ANSWERS -> last answer (text), for utils/MatrixBot.py
        self.chat_text = None                 # (text, until) of !text
        self.notice = None                    # Events.clean_notice() while the display shows "technical maintenance"
        self.setup = WebSetup(self)
        self.film = Film(state_dir)
        self._donations = {"seen": None, "told": float("-inf")}
        self._cup = {"last": float("-inf"), "told": float("-inf"), "missed": 0}

    # ------------------------------------------------------------- auth ---
    def _blocked(self, ip, now):
        for key in [k for k, v in self._fails.items() if not any(now - t < 60 for t in v)]:
            del self._fails[key]                       # forget addresses that behave again
        self._fails_all = [t for t in self._fails_all if now - t < 60]
        stamps = [t for t in self._fails.get(ip, []) if now - t < 60]
        if stamps:
            self._fails[ip] = stamps
        if len(stamps) >= LOGIN_FAILS:
            return True
        if len(self._fails_all) >= GLOBAL_LOGIN_FAILS:
            # somebody is guessing from many addresses: lock out strangers, but not the admin's
            # own device (it proved the password recently) and not this machine (SSH tunnel)
            self._trusted = {k: t for k, t in self._trusted.items() if now - t < TRUST_S}
            return ip not in self._trusted and not self._is_local(ip)
        return False

    @staticmethod
    def _is_local(ip):
        try:
            addr = ipaddress.ip_address(ip)
        except ValueError:
            return False
        if getattr(addr, "ipv4_mapped", None):
            addr = addr.ipv4_mapped
        return addr.is_loopback

    def authorized(self, headers, ip):
        """True, False (wrong/missing) or None (too many attempts)."""
        now = self.clock()
        if self._blocked(ip, now):
            return None
        raw = headers.get("Authorization", "")
        if raw.startswith("Basic "):
            try:
                user, _, pw = base64.b64decode(raw[6:], validate=True).decode("utf-8").partition(":")
            except (ValueError, UnicodeDecodeError):
                user, pw = "", ""
            ok_user = hmac.compare_digest(user.encode(), b"admin")
            ok_pw = hmac.compare_digest(pw.encode(), self.password.encode())
            if ok_user and ok_pw:
                self._trusted[ip] = now
                return True
            self._fails.setdefault(ip, []).append(now)
            self._fails_all.append(now)
        return False

    # ----------------------------------------------------------- helpers --
    @staticmethod
    def _json(obj, status=200):
        body = json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        return status, {"Content-Type": "application/json; charset=utf-8"}, body

    @staticmethod
    def _text(text, status=200, ctype="text/plain; charset=utf-8", extra=None):
        headers = {"Content-Type": ctype}
        headers.update(extra or {})
        return status, headers, text.encode("utf-8") if isinstance(text, str) else text

    def _static(self, rel):
        parts = rel.split("/")
        if (not rel or any(p in ("", ".", "..") or p.startswith(".") for p in parts)
                or len(parts) > 2 or "\\" in rel):
            return self._text("not found", 404)
        path = os.path.join(self.web_dir, *parts)
        ext = os.path.splitext(path)[1]
        if ext not in CONTENT_TYPES or not os.path.isfile(path):
            return self._text("not found", 404)
        with open(path, "rb") as f:
            data = f.read()
        return 200, {"Content-Type": CONTENT_TYPES[ext],
                     "Cache-Control": "public, max-age=300"}, data

    # ------------------------------------------------------------- data ---
    def machine_public(self):
        h = self.last_health or {}
        return {"uptime_s": h.get("uptime"), "cpu_temp_c": h.get("cpu_temp"),
                "load1": h.get("load1"), "mem_pct": h.get("mem_pct"), "disk_pct": h.get("disk_pct")}

    def _cached(self, now):
        """The last statistics if they are still good. Thousands of drinks take the Pi seconds: at most
        a twentieth of its time goes into this."""
        stamp, data = self._cache
        return data if 0 <= now - stamp <= max(STATS_CACHE_S, 20 * self._stats_cost) else None

    def public_stats(self, now=None, fresh=False):
        now = self.clock() if now is None else now
        data = None if fresh else self._cached(now)
        # one computation at a time: whoever comes meanwhile gets the numbers from before
        if data is None and self._stats_lock.acquire(blocking=fresh or self._cache[1] is None):
            try:
                data = None if fresh else self._cached(now)
                if data is None:
                    begin = time.perf_counter()
                    data = self.store.public_stats(now, health=self.machine_public())
                    self._cache, self._stats_cost = (now, data), time.perf_counter() - begin
            finally:
                self._stats_lock.release()
        out = dict(data or self._cache[1])
        out["live"] = dict(self.recorder.live)
        out["clock"] = {"server_time": now, "synced": self.synced}
        return out

    def on_mqtt(self, topic, payload, now, retained=False):
        """One message from the broker. Never raises: that would end the MQTT thread."""
        try:
            self.setup.on_mqtt(topic, payload, retained)
        except Exception as e:
            log("setup failed: %r" % e)
        if topic == Events.TOPIC_GET_STATS:
            if retained:
                return
            try:
                self.publish(Events.TOPIC_GET_STATS + "/return", Events.stats_answer(
                    self.public_stats(now), money=self.money(now)))
            except Exception as e:
                log("get_stats failed: %r" % e)
            return
        if topic in (Events.TOPIC_GET_INVENTORY, Events.TOPIC_SAVE_INVENTORY):
            if not retained:
                self._inventory_asked(topic, payload, now)
            return
        if topic == Events.TOPIC_SERVICE:
            data = Events.parse(payload) or {}
            self.fault = Events.clean_fault(data.get("fault"))     # first: the bot waits for the state
            self.service = data.get("state") if data.get("state") in Events.SERVICE_STATES else None
            try:
                self.fault_changed(now)
            except Exception as e:
                log("fault failed: %r" % e)
        if topic == Events.TOPIC_BOTTLES:
            try:
                self.bottles_changed(Events.parse(payload))
            except Exception as e:
                log("bottles failed: %r" % e)
        try:
            if topic in ANSWERS and not retained:
                self.answers[topic] = (payload.decode("utf-8", "replace") if isinstance(payload, bytes)
                                       else str(payload))[:MAX_ANSWER]
            elif topic == Events.TOPIC_TALKS:
                self.talks = Events.parse(payload) or {}
            elif topic == Events.TOPIC_NOTICE:        # retained too: it outlives a restart of this service
                self.notice = Events.clean_notice(Events.parse(payload))
            elif topic == Events.TOPIC_STEP and not retained:
                self.cup_moved(Events.parse(payload), now)
        except Exception as e:
            log("%s failed: %r" % (topic, e))
        self.recorder.handle(topic, payload, now, retained)

    def _report(self, now):
        """The inventory, None if that fails: nothing else may depend on it"""
        try:
            return self.inventory.report(now)
        except Exception as e:
            log("inventory failed: %r" % e)
            return None

    def money(self, now):
        """Worth and expected income, or None"""
        report = self._report(now)
        return report and report["money"]

    def _inventory_asked(self, topic, payload, now):
        """The display wants the table or has a new entry for it."""
        try:
            if topic == Events.TOPIC_GET_INVENTORY:
                answer = self.inventory.report(now)
            else:
                data = Events.parse(payload) or {}
                answer = self.stock_entry(data, now, "display")
                answer["ref"] = data.get("ref")
        except Exception as e:
            log("inventory failed: %r" % e)
            answer = {"ok": False, "reason": "failed", "error": "Das hat nicht geklappt."}
        self.publish(topic + "/return", json.dumps(answer, ensure_ascii=False, separators=(",", ":")))

    def stock_entry(self, data, now, source):
        """An entry for the inventory, or {"undo": code}: the last one of that ingredient is taken back."""
        if data.get("undo"):
            answer = self.inventory.undo(data["undo"], now, data.get("id"))
        else:
            answer = self.inventory.save(data, now, source)
        if answer["ok"]:
            self.store.add_event(now, source, "stock %s %s" % ("undo" if data.get("undo") else data["kind"], answer["code"]))
        return answer

    def bottles_changed(self, data):
        """Tell the chat once that a bottle is empty and once that it is back. What was told is stored:
        the event is retained and comes again with every start of this service."""
        if not data or not isinstance(data.get("empty"), list):
            return
        names = self.bottle_names()
        self.empty = frozenset(c for c in data["empty"] if isinstance(c, str) and c in names)
        locked, drinks = data.get("locked"), data.get("drinks")
        self.locked = frozenset(c for c in locked if isinstance(c, str) and c in names) if isinstance(locked, list) else frozenset()
        self.missing = {str(i)[:20]: [str(n)[:100] for n in lacks[:12]] for i, lacks in list(drinks.items())[:200]
                        if isinstance(lacks, list)} if isinstance(drinks, dict) else {}
        told = set(json.loads(self.store.get_meta("told_empty", "[]")))
        after, now = set(told), self.clock()
        self._bottle_told = [t for t in self._bottle_told if 0 <= now - t < 3600]

        def may_tell():
            """The room is public and the event comes from MQTT: a limit, whatever is sent there.
            What was not told stays open and is told with the next event."""
            if len(self._bottle_told) >= BOTTLE_MESSAGES_H:
                return False
            self._bottle_told.append(now)
            return True

        for code in sorted(self.empty - told):
            if may_tell() and self.notifier.notify("error", "%s ist leer (oder das Ventil klemmt). Bitte die Flasche wechseln."
                                    % names[code], key="empty:" + code):
                after.add(code)
        for code in sorted(told - self.empty):
            if code in names:                 # otherwise it is not connected any more
                if not may_tell():
                    continue
                self.notifier.resolve("empty:" + code, "%s ist wieder da." % names[code], told=True)
            after.discard(code)
        if after != told:
            self.store.set_meta("told_empty", json.dumps(sorted(after)))

    def fault_changed(self, now):
        """"Technician informed": tell the chat once that Hector is out of order, and once that it is back. What
        was told is stored, as for the bottles. Whoever wrote it in the chat has the answer of the bot."""
        told = self.store.get_meta("told_fault", "")
        stamp = str(self.fault["ts"]) if self.fault else ""
        if stamp == told or self.service is None:
            return
        self._fault_told = [t for t in self._fault_told if 0 <= now - t < 3600]
        quiet = self.fault["by"] == "chat" if self.fault else 0 <= now - self._opened_by_chat < 60
        if not quiet:
            if len(self._fault_told) >= FAULT_MESSAGES_H:
                return
            if not self.fault:
                self.notifier.resolve("fault:" + told, "Wieder in Betrieb.", told=True)
            elif not self.notifier.notify("critical", "%s! %s. Das Display ist gesperrt. Wenn alles wieder geht: "
                                          "!entsperren oder am Display in den Einstellungen „Gerät entsperren“." % (
                                              Events.OUT_OF_ORDER, self.fault["reason"].rstrip(".")
                                              or "Von Hand gemeldet"), key="fault:" + stamp):
                return
            self._fault_told.append(now)
        self.store.set_meta("told_fault", stamp)

    def server_gone(self, now):
        """The watchdog misses the hardware server: nothing can be poured, whoever orders."""
        since = self.watchdog.missing_since.get("server")
        if since is not None and now - since >= PROCESS_GRACE_S and not self.fault:
            self.publish(Events.TOPIC_SET_FAULT, Events.fault_order("Der Hardware-Dienst läuft nicht", "watchdog"), False)

    def cup_moved(self, step, now):
        """Tell the chat that a drink waits because the cup was moved or lifted. Guests do that often:
        once per wait, and at most one message in CUP_MESSAGES_S, which tells how many there were since."""
        if not step or step.get("phase") != "cup":
            return
        cup = self._cup
        again, cup["last"] = now - cup["last"] < CUP_EPISODE_S, now
        if again:
            return
        if now - cup["told"] < CUP_MESSAGES_S:
            cup["missed"] += 1
            return
        more = " Seit der letzten Meldung ist das noch %d-mal passiert." % cup["missed"] if cup["missed"] else ""
        if self.notifier.notify("warning", "Becher bewegt oder hochgehoben bei %s: ich habe gestoppt und warte am Display "
                                "auf „Ja, weiter“.%s" % (str(step.get("drink") or "einem Drink")[:60], more),
                                key="cup:%d" % now, source="cup", untrusted=True):
            cup["told"], cup["missed"] = now, 0

    def donations_tick(self, now):
        """Ask the chat to empty the donation box whenever the number of all drinks ever served passes a multiple
        of DONATIONS_EVERY. What was told is stored, so a restart neither forgets nor repeats it."""
        state = self.store.dose_state()[0]
        if state == self._donations["seen"]:
            return
        self._donations["seen"] = state
        rounds = self.store.served_count() // DONATIONS_EVERY
        told = self.store.get_meta("told_donations")
        if told is not None and rounds > int(told):
            if not self.notifier.enabled or 0 <= now - self._donations["told"] < DONATIONS_GAP_S:
                return                        # stays open until the next drink
            self._donations["told"] = now
            self.store.set_meta("told_donations", rounds)      # first: better lost than twice
            self.notifier.announce(DONATIONS_TEXT)
        elif told is None or rounds < int(told):               # first start with this function, or new statistics
            self.store.set_meta("told_donations", rounds)

    def show_text(self, text, now, seconds=0):
        """A line for the idle screen of the display, None takes it away."""
        self.chat_text = (text, now + seconds) if text else None
        self.publish(Events.TOPIC_CHAT_TEXT, Events.chat_text_event(text, seconds), True)

    def text_tick(self, now):
        if self.chat_text and now >= self.chat_text[1]:
            self.show_text(None, now)

    def overview(self, now=None):
        now = self.clock() if now is None else now
        h = self.last_health or {}
        samples = self.store.samples_since(now - 6 * 3600)
        if len(samples) > 360:
            step = len(samples) / 360.0
            samples = [samples[int(i * step)] for i in range(360)]
        known = self.bottle_names()
        return {
            "stats": self.public_stats(now),
            "live": dict(self.recorder.live),
            "services": self.recorder.services,
            "processes": self.processes,
            "health": dict(h, throttle_reasons=SystemHealth.throttle_reasons(h.get("throttled"))),
            "ips": SystemHealth.ip_addresses(),
            "mqtt_exposed": self.mqtt_exposed,
            "versions": self.versions or self._check_versions(now),
            "share": self.share and self.share.status(),
            "clock": {"server_time": now, "synced": self.synced},
            "errors": self.store.recent_errors(100),
            "events": self.store.recent_events(100),
            "doses": self.store.recent_doses(50),
            "pours": self.store.recent_pours(60),
            "ui": self.store.recent_ui(60),
            "bottles": self.store.bottle_levels(now, known),
            "inventory": self._report(now),
            "stock_history": self.inventory.history(),
            "samples": samples,
            "switches": self.setup.switches(),
            "film": self.film.info(),
            "notifier": self.notifier.status(),
            "notify_config": self.notify_config(),
            "messages": self.recorder.messages,
            "actions": sorted(list(MQTT_ACTIONS) + list(SETUP_ACTIONS) + [
                "led_mode", "service", "fault", "refill", "set_bottle", "stock", "ack_errors", "test_notification", "set_time",
                "save_notify", "reset_notify", "join_matrix", "film_offset", "film_delete"]),
        }

    # ---------------------------------------------------------- actions ---
    def action(self, name, args, now=None, source="admin"):
        """source: "admin" (dashboard) or "chat" (utils/MatrixBot.py), for the list of events"""
        now = self.clock() if now is None else now
        busy = self.recorder.live.get("state") == "dosing"
        if name in BUSY_BLOCKS and busy:
            return self._json({"ok": False, "error": "Es wird gerade ein Drink zubereitet."}, 409)
        if name == "abort" and not busy:        # an abort without a drink could stop the next one
            return self._json({"ok": False, "error": "Es wird gerade kein Drink gemacht."}, 409)
        if name in SETUP_ACTIONS:
            answer, status = self.setup.action(name, args, busy)
            if answer["ok"]:
                self.store.add_event(now, source, "%s %s" % (name, self.setup.detail(args)))
            return self._json(answer, status)
        if name in MQTT_ACTIONS:
            topic, payload, retained = MQTT_ACTIONS[name]
            self.publish(topic, payload, retained)
            self.store.add_event(now, source, name)
            return self._json({"ok": True})
        if name == "service":
            state = str(args.get("state", ""))
            if state not in Events.SERVICE_STATES:
                return self._json({"ok": False, "error": "unbekannter Zustand"}, 400)
            if source == "chat" and state == "open":
                self._opened_by_chat = now
            self.publish(TOPIC_SET_SERVICE, state, False)
            self.store.add_event(now, source, "service " + state)
            return self._json({"ok": True})
        if name == "fault":
            self.publish(Events.TOPIC_SET_FAULT, Events.fault_order(
                str(args.get("reason") or ""), "chat" if source == "chat" else "display"), False)
            self.store.add_event(now, source, "fault")
            return self._json({"ok": True})
        if name == "led_mode":
            mode = str(args.get("mode", ""))
            if mode not in LED_MODES:
                return self._json({"ok": False, "error": "unbekannter Modus"}, 400)
            self.publish("Hector9000/LEDStrip/ambient", mode, True)
            self.store.add_event(now, "admin", "led_mode " + mode)
            return self._json({"ok": True})
        if name in ("refill", "set_bottle"):
            code = str(args.get("code", ""))[:50]
            if not code:
                return self._json({"ok": False, "error": "code fehlt"}, 400)
            try:
                capacity = int(args["capacity_ml"]) if args.get("capacity_ml") not in (None, "") else None
            except (TypeError, ValueError):
                return self._json({"ok": False, "error": "capacity_ml ungültig"}, 400)
            if capacity is not None and not 50 <= capacity <= 5000:
                return self._json({"ok": False, "error": "capacity_ml muss 50..5000 sein"}, 400)
            name_arg = args.get("name")
            if name == "refill":
                self.store.refill_bottle(code, now, capacity)
                self.publish("Hector9000/bottle_refilled", code, False)     # the display offers its drinks again
            else:
                self.store.set_bottle(code, capacity, name_arg and str(name_arg)[:100])
            self.store.add_event(now, source, "%s %s" % (name, code))
            return self._json({"ok": True})
        if name == "stock":
            answer = self.stock_entry(args, now, source)
            return self._json(answer, 200 if answer["ok"] else 400)
        if name == "ack_errors":
            ids = args.get("ids")
            self.store.ack_errors([int(i) for i in ids][:200] if isinstance(ids, list) else None)
            return self._json({"ok": True})
        if name == "test_notification":
            return self._json({"ok": self.notifier.test_message(),
                               "error": None if self.notifier.enabled else "Matrix ist nicht konfiguriert"})
        if name == "film_offset":
            if not self.film.set_offset(args.get("ms")):
                return self._json({"ok": False, "error": "ungültiger Wert"}, 400)
            return self._json({"ok": True})
        if name == "film_delete":
            self.film.delete()
            self.store.add_event(now, source, "film_delete")
            return self._json({"ok": True})
        if name == "set_time":
            return self._set_time(args, now)
        if name in ("save_notify", "reset_notify", "join_matrix"):
            return self._notify_action(name, args, now)
        return self._json({"ok": False, "error": "unbekannte Aktion"}, 404)

    # ------------------------------------------------- notification settings --
    def notify_config(self):
        """The Matrix settings for the dashboard. The token is never part of it."""
        cfg = NotifySettings.describe(
            NotifySettings.load(self.state_dir) if self.state_dir else None, self.env)
        cfg["editable"] = bool(self.state_dir)
        return cfg

    def _build_notify(self, settings):
        """The backends and level for these settings (None = environment only).
        Raises ValueError if they cannot be built. Nothing is changed yet."""
        merged = NotifySettings.merge_env(self.env, settings)
        return Notifier.backends_from_env(merged), merged.get("HECTOR_NOTIFY_LEVEL", "warning")

    def _notify_action(self, name, args, now):
        if not self.state_dir:
            return self._json({"ok": False, "error": "Einstellungen sind hier nicht speicherbar"}, 400)
        with self._notify_lock:
            if name == "join_matrix":
                backend = next((b for b in self.notifier.backends if hasattr(b, "join")), None)
                if backend is None:
                    return self._json({"ok": False, "error": "Matrix ist nicht eingerichtet"}, 400)
                try:
                    backend.join()
                except (Notifier.PermanentError, Notifier.TemporaryError) as e:
                    return self._json({"ok": False, "error": str(e)}, 502)
                self.store.add_event(now, "admin", "join_matrix")
                return self._json({"ok": True})
            try:
                if name == "reset_notify":
                    backends, level = self._build_notify(None)      # may refuse: nothing has changed yet
                    NotifySettings.delete(self.state_dir)
                    self.notifier.reconfigure(backends, level)
                    self.store.add_event(now, "admin", "reset_notify")
                    return self._json({"ok": True, "config": self.notify_config()})
                current = dict(NotifySettings.load(self.state_dir) or {})
                if not current.get("token"):          # set up in hector.env so far: that token and its server
                    current["token"] = self.env.get("HECTOR_MATRIX_TOKEN", "")
                    current["homeserver"] = self.env.get("HECTOR_MATRIX_HOMESERVER", "")
                clean, error = NotifySettings.validate(
                    args, current, allow_http=self.env.get("HECTOR_MATRIX_ALLOW_HTTP") == "1")
                if error:
                    return self._json({"ok": False, "error": error}, 400)
                backends, level = self._build_notify(clean)        # 1. can it be built at all?
                NotifySettings.save(self.state_dir, clean)         # 2. persist (a failed write changes nothing)
                self.notifier.reconfigure(backends, level)         # 3. only now switch over
            except ValueError as e:
                return self._json({"ok": False, "error": str(e)}, 400)
            except OSError as e:
                return self._json({"ok": False, "error": "Konnte nicht speichern: %s" % e}, 500)
            self.store.add_event(now, "admin", "save_notify")     # never the token
            return self._json({"ok": True, "config": self.notify_config()})

    def _set_time(self, args, now):
        try:
            epoch = int(args["epoch"])
        except (KeyError, TypeError, ValueError):
            return self._json({"ok": False, "error": "epoch fehlt"}, 400)
        if not SET_TIME_MIN <= epoch <= SET_TIME_MAX:
            return self._json({"ok": False, "error": "unplausible Uhrzeit"}, 400)
        # this service has no sudo (and no NoNewPrivileges exception): the controller does it
        self.publish(TOPIC_SET_TIME, str(epoch), False)
        self.store.add_event(epoch, "admin", "set_time (war %d s daneben)" % int(epoch - now))
        return self._json({"ok": True})

    def export_csv(self, table):
        if table == "inventory":
            now = self.clock()
            return self._text(to_csv(self.inventory.report(now), cell), 200, "text/csv; charset=utf-8", {
                "Content-Disposition": 'attachment; filename="hector-einkauf-%s.csv"' % time.strftime("%Y-%m-%d-%H%M", time.localtime(now))})
        try:
            rows = self.store.export_rows(table)
        except ValueError:
            return self._text("unknown table", 404)
        out = io.StringIO()
        if rows:
            w = csv.DictWriter(out, fieldnames=list(rows[0].keys()))
            w.writeheader()
            for r in rows:
                w.writerow({k: cell(v) for k, v in r.items()})
        return self._text(out.getvalue(), 200, "text/csv; charset=utf-8",
                          {"Content-Disposition": 'attachment; filename="hector-%s.csv"' % table})

    # ----------------------------------------------------------- routing --
    def route(self, method, raw_path, headers, body=b"", ip="-", upload=None):
        """Returns (status, headers, body bytes). Never raises.
        upload: (stream, length) instead of the body, read only after the login"""
        try:
            status, hdrs, data = self._route(method, raw_path, headers, body, ip, upload)
        except Exception as e:      # pragma: no cover - last line of defence
            log("request failed: %r" % e)
            status, hdrs, data = self._json({"error": "internal error"}, 500)
        hdrs = dict(hdrs)
        hdrs.setdefault("Cache-Control", "no-store")
        hdrs["X-Content-Type-Options"] = "nosniff"
        hdrs["X-Frame-Options"] = "DENY"
        hdrs["Referrer-Policy"] = "no-referrer"
        hdrs["Content-Security-Policy"] = (
            "default-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; "
            "frame-ancestors 'none'; base-uri 'none'; form-action 'none'")
        return status, hdrs, data

    def _route(self, method, raw_path, headers, body, ip, upload=None):
        parsed = urllib.parse.urlparse(raw_path)
        path, query = parsed.path, urllib.parse.parse_qs(parsed.query)
        if method not in ("GET", "POST"):
            return self._text("method not allowed", 405)
        is_admin = path == "/admin" or path.startswith("/api/admin/")
        if is_admin:
            if not self.admin_remote and not self._is_local(ip):
                return self._text("Admin nur von diesem Gerät aus (HECTOR_ADMIN_REMOTE=0)", 403)
            auth = self.authorized(headers, ip)
            if auth is None:
                return self._text("Zu viele Versuche - bitte eine Minute warten.", 429,
                                  extra={"Retry-After": "60"})
            if not auth:
                return self._text("Anmeldung erforderlich", 401,
                                  extra={"WWW-Authenticate": 'Basic realm="Hector9000 Admin", charset="UTF-8"'})
        if method == "GET":
            if path in PAGES:
                status, hdrs, data = self._static(PAGES[path])
                return status, dict(hdrs, **{"Cache-Control": "no-store"}), data
            if path.startswith("/static/"):
                return self._static(path[len("/static/"):])
            if path == "/api/stats":
                return self._json(self.public_stats())
            if path in ("/api/film", "/film.mp4") and self._is_local(ip):
                if path == "/api/film":     # the page of the display comes from another port
                    status, hdrs, data = self._json(self.film.info())
                    return status, dict(hdrs, **{"Access-Control-Allow-Origin": "*"}), data
                data = self.film.read()
                if data is not None:
                    return 200, {"Content-Type": "video/mp4"}, data
            if path == "/healthz":
                return self._text("ok")
            if path == "/api/admin/overview":
                return self._json(self.overview())
            if path == "/api/admin/setup":
                return self._json(self.setup.read(self.recorder.live.get("state") == "dosing"))
            if path == "/api/admin/export":
                return self.export_csv((query.get("table") or [""])[0])
            return self._text("not found", 404)
        # POST: only the admin action endpoint and the film
        if path not in ("/api/admin/action", FILM_UPLOAD):
            return self._text("not found", 404)
        wanted = "video/mp4" if path == FILM_UPLOAD else "application/json"
        if headers.get("X-Hector-Admin") != "1" or \
                wanted not in headers.get("Content-Type", ""):
            return self._text("forbidden", 403)
        origin, host = headers.get("Origin"), headers.get("Host", "")
        if origin and urllib.parse.urlparse(origin).netloc != host:
            return self._text("forbidden", 403)
        if path == FILM_UPLOAD:
            problem = self.film.save(*(upload or (io.BytesIO(body), len(body))))
            if problem:
                return self._json({"ok": False, "error": problem}, 400)
            self.store.add_event(self.clock(), "admin", "film")
            return self._json({"ok": True})
        if len(body) > MAX_BODY:
            return self._text("too large", 413)
        try:
            args = json.loads(body.decode("utf-8") or "{}")
            if not isinstance(args, dict):
                raise ValueError
        except (ValueError, UnicodeDecodeError, RecursionError):
            return self._json({"ok": False, "error": "ungültiges JSON"}, 400)
        return self.action(str(args.pop("action", "")), args)

    # ----------------------------------------------------------- upkeep ---
    def sample_health(self, now):
        """Once a minute: read vitals, store them, run the watchdog."""
        h = self.health()
        self.last_health = h
        self.synced = SystemHealth.clock_synced()
        self.processes = SystemHealth.running_processes() if self.expected_processes else None
        booted = self._new_boot(h.get("boot_id"), now)
        if now - self._mqtt_checked >= MQTT_CHECK_S:
            self._mqtt_checked = now
            self.mqtt_exposed = SystemHealth.mqtt_exposure()
            self._check_versions(now)
            self._check_restarts(now, booted)
        # the kernel counts since the boot, stored is what came since the last sample
        before = self._raw or ({"net_rx": 0, "net_tx": 0, "sd_bytes": 0, "throttled": 0} if booted else {})
        self._raw = h
        moved = {}
        for key in ("net_rx", "net_tx", "sd_bytes"):
            new, old = h.get(key), before.get(key)
            moved[key] = None if new is None or old is None else new - old if new >= old else new
        self.store.add_sample(now, h.get("cpu_temp"), h.get("load1"), h.get("mem_pct"),
                              h.get("disk_pct"), h.get("throttled"), h.get("uptime"), wifi_dbm=h.get("wifi_dbm"),
                              cpu_mhz=h.get("cpu_mhz"), core_v=h.get("core_v"), mem_free_mb=h.get("mem_free_mb"),
                              problems=SystemHealth.throttle_problems(h.get("throttled"), before.get("throttled")), **moved)
        if self.watchdog:
            self.watchdog.check(h, self.processes,
                                self.store.bottle_levels(now, self.bottle_names()), now)
            self.server_gone(now)

    def _new_boot(self, boot_id, now):
        if not boot_id or boot_id == self.store.get_meta("boot_id"):
            return False
        with self.store.tx():
            self.store.add_event(now, "power_on")
            self.store.set_meta("boot_id", boot_id)
        return True

    def _check_versions(self, now):
        """Which commits are running and since when; a change is an event."""
        self.versions = {}
        for name, path in (("backend", self.backend_dir), ("webui", self.webui_dir)):
            found = SystemHealth.git_revision(path)
            if found:
                rev, _, since = self.store.get_meta("version_" + name, "").partition(" ")
                if rev != found["rev"]:
                    with self.store.tx():
                        self.store.set_meta("version_" + name, "%s %d" % (found["rev"], now))
                        if rev:
                            self.store.add_event(now, "update", "%s %s -> %s" % (name, rev, found["rev"]))
                    since = str(int(now))
                found["since"] = int(since)
            self.versions[name] = found
        return self.versions

    def _check_restarts(self, now, booted):
        found = SystemHealth.unit_restarts()
        if found is None:
            return
        known = json.loads(self.store.get_meta("unit_restarts", "null"))
        if known == found:
            return
        for unit, n in found.items() if known is not None or booted else ():
            before = 0 if booted else known.get(unit, 0)
            new = n - before if n >= before else n         # started by hand in between: counts from 0 again
            if new:
                self.store.count(now, "restart:" + unit, new)
        self.store.set_meta("unit_restarts", json.dumps(found))


class LimitedHTTPServer(ThreadingHTTPServer):
    """ThreadingHTTPServer with a cap on simultaneous requests (one thread each), so a
    flood of slow or idle connections from the Wi-Fi cannot eat the Pi's memory."""
    daemon_threads = True

    def __init__(self, address, handler, max_connections=MAX_CONNECTIONS):
        super().__init__(address, handler)
        self._slots = threading.BoundedSemaphore(max_connections)

    def process_request(self, request, client_address):
        if not self._slots.acquire(blocking=False):
            try:
                request.sendall(b"HTTP/1.1 503 Service Unavailable\r\nRetry-After: 5\r\n"
                                b"Connection: close\r\nContent-Length: 0\r\n\r\n")
            except OSError:
                pass
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, client_address)
        except BaseException:
            self._slots.release()
            raise

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self._slots.release()

    def handle_error(self, request, client_address):
        # a client that hangs up or is too slow is normal on Wi-Fi: no traceback per drop
        exc = sys.exc_info()[1]
        if isinstance(exc, (ConnectionError, TimeoutError, socket.timeout)):
            return
        log("request from %s failed: %r" % (client_address[0], exc))


class Handler(BaseHTTPRequestHandler):
    server_version = "Hector9000"
    timeout = 15              # per read; REQUEST_DEADLINE below limits the whole request

    def setup(self):
        super().setup()
        # one request per connection (HTTP/1.0), so this is the total time a client gets
        self._limit(REQUEST_DEADLINE)

    def _limit(self, seconds):
        self._deadline = threading.Timer(seconds, self._abort)
        self._deadline.daemon = True
        self._deadline.start()

    def finish(self):
        self._deadline.cancel()
        super().finish()

    def _abort(self):
        try:
            self.request.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass

    def log_message(self, fmt, *args):       # quiet: the Pi's SD card is not a log disk
        pass

    def _handle(self):
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            length = -1
        if length < 0:                      # read(-1) would read until the client stops
            self.send_error(400)
            return
        film = self.command == "POST" and self.path == FILM_UPLOAD
        if length > MAX_BODY and not film:
            self.send_error(413)
            return
        if film:                            # nothing of it is read before the login was checked
            self._deadline.cancel()
            self._limit(FILM_DEADLINE)
        body = self.rfile.read(length) if length and self.command == "POST" and not film else b""
        status, headers, data = self.server.app.route(
            self.command, self.path, self.headers, body, self.client_address[0],
            upload=(self.rfile, length) if film else None)
        self.send_response(status)
        for key, value in headers.items():
            self.send_header(key, value)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(data)

    do_GET = do_POST = _handle


def build_app(args, env=None):
    env = os.environ if env is None else env
    state_dir = env.get("HECTOR_STATE_DIR", ".")
    store = StatsStore(":memory:" if args.demo else os.path.join(state_dir, "stats.db"))
    demo_dir = tempfile.TemporaryDirectory(prefix="hector-demo-") if args.demo else None
    settings_dir = demo_dir.name if demo_dir else state_dir      # the demo must not write real settings
    stored = NotifySettings.load(settings_dir)
    merged = NotifySettings.merge_env(env, stored)
    try:
        backends = Notifier.backends_from_env(merged)
    except ValueError as e:
        log("WARNING: Matrix settings unusable, notifications are off: %s" % e)
        backends = []
    notifier = Notifier.Notifier(backends, min_level=merged.get("HECTOR_NOTIFY_LEVEL", "warning"))
    publisher = {"fn": lambda topic, payload, retained=False: log("demo publish %s=%s" % (topic, payload))}

    def publish(topic, payload, retained=False):
        publisher["fn"](topic, payload, retained)

    def on_error(level, source, message):
        # StatsApp tells these itself: bottles_changed() once per bottle, fault_changed()
        if Events.BOTTLE_TIMEOUT not in message and not message.startswith(Events.OUT_OF_ORDER + ":"):
            notifier.notify(level, message, key="err:%s:%s" % (source, message), source=source, untrusted=True)

    recorder = StatsRecorder(store, on_error=on_error)
    app = StatsApp(
        store, recorder, notifier, publish, load_admin_password(state_dir, env),
        bottle_names=lambda: read_bottle_names(find_hardware_db(env, state_dir)),
        admin_remote=env.get("HECTOR_ADMIN_REMOTE", "1").strip().lower() not in ("0", "false", "no", "off"),
        state_dir=settings_dir, env=env,
        webui_dir=env.get("HECTOR_WEBUI_DIR") or next(
            (d for d in (os.path.join(os.path.dirname(REPO_DIR), "Hector9000WebUI"),
                         "/opt/hector9000/webui") if os.path.isdir(d)), None))
    default_expect = "" if args.demo else "server,controller,led"
    wanted = [n for n in env.get("HECTOR_EXPECT_PROCESSES", default_expect).split(",") if n]
    app.expected_processes = wanted
    app.watchdog = Watchdog(
        notifier.notify, notifier.resolve, wanted if wanted else None)
    app._publisher = publisher
    app._demo_dir = demo_dir                  # keeps the demo's temporary folder alive
    return app


def run_mqtt(app, host):
    import paho.mqtt.client as mqtt
    # a lasting session: events of drinks made while this service restarts are delivered afterwards
    client = mqtt.Client(client_id="HectorStats", clean_session=False)

    def on_connect(c, userdata, flags, rc):
        log("connected to MQTT (rc=%s)" % rc)
        c.subscribe("Hector9000/#", qos=1)
        c.publish(Events.TOPIC_STATUS + "stats", "online", retain=True)
        if not app.chat_text:                 # the broker may still hold the line of an earlier run
            c.publish(Events.TOPIC_CHAT_TEXT, "", retain=True)

    def on_message(c, userdata, msg):
        app.on_mqtt(msg.topic, msg.payload, time.time(), bool(msg.retain))

    client.on_connect, client.on_message = on_connect, on_message
    client.will_set(Events.TOPIC_STATUS + "stats", "offline", retain=True)
    client.connect_async(host, 1883, 60)
    client.loop_start()
    app._publisher["fn"] = lambda topic, payload, retained=False: client.publish(
        topic, payload, retain=retained)
    return client


def start_share(app, env=None):
    env = os.environ if env is None else env
    link = env.get("HECTOR_SHARE_URL", "").strip()
    if not link:
        return None
    try:
        share = StatsShare(app.store, lambda: app.public_stats(fresh=True), link,
                           env.get("HECTOR_SHARE_PASSWORD", ""), log=log)
    except ValueError as e:
        log("WARNING: statistics are not uploaded: %s" % e)
        return None
    app.share = share
    threading.Thread(target=share.run, name="share", daemon=True).start()
    return share


def start_schedule(app, env=None):
    env = os.environ if env is None else env
    url = env.get("HECTOR_SCHEDULE_URL", "").strip() or SCHEDULE_URL
    if url.lower() == "off":
        app.publish(Events.TOPIC_TALKS, "{}", True)      # the broker may still hold some
        return None
    if not url.startswith(("https://", "http://")):
        log("WARNING: no schedule, HECTOR_SCHEDULE_URL must be a web address")
        return None
    schedule = Schedule(app.publish, app.state_dir, url, log=log)
    threading.Thread(target=schedule.run, name="schedule", daemon=True).start()
    return schedule


def main(argv=None):
    parser = argparse.ArgumentParser(description="Hector9000 statistics and admin dashboard")
    parser.add_argument("--demo", action="store_true", help="fake data, no MQTT")
    parser.add_argument("--port", type=int)
    args = parser.parse_args(argv)

    load_env_file(os.environ.get("HECTOR_ENV_FILE", "/etc/hector9000/hector.env"))
    app = build_app(args)
    now = time.time()
    if args.demo:
        from Hector9000.utils.StatsDemo import seed_demo
        seed_demo(app.store, now)
        app.last_health = SystemHealth.snapshot()
        log("DEMO mode: fake data (admin password: HECTOR_ADMIN_PASSWORD, or the file admin_password in the state dir)")
    else:
        app.recorder.resume(now)
        app.store.abort_running(now, older_than=now - STALE_DOSE_S)
        app.store.add_event(now, "boot", "")
        run_mqtt(app, os.environ.get("HECTOR_MQTT_HOST", "localhost"))
        app.notifier.start()
        app.notifier.notify("info", "Statistik-Dienst gestartet", key="boot", source="stats")
        start_share(app)
        start_schedule(app)
        MatrixBot(app, log=log).start()

    port = args.port or int(os.environ.get("HECTOR_STATS_PORT", "8080"))
    server = LimitedHTTPServer((os.environ.get("HECTOR_STATS_BIND", "0.0.0.0"), port), Handler)
    server.app = app
    threading.Thread(target=server.serve_forever, name="http", daemon=True).start()
    log("listening on port %d" % port)

    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    try:
        upkeep(app)
    finally:
        app.store.flush()          # taps on the display that still wait for a commit


def upkeep(app):
    last_sample = last_prune = last_facts = 0.0
    while True:
        now = time.time()
        try:
            app.recorder.tick(now)
            app.text_tick(now)
            app.donations_tick(now)
            if now - last_sample >= 60 or not last_sample:
                last_sample = now
                app.sample_health(now)
            if now - last_facts >= FACTS_S:
                last_facts = now
                app.publish(Events.TOPIC_FACTS, Events.facts_event(app.public_stats(now)), True)
            if now - last_prune >= 3600:
                last_prune = now
                app.store.prune(now)
                app.store.checkpoint()
        except Exception as e:
            log("maintenance error: %r" % e)
        time.sleep(1)


if __name__ == "__main__":
    sys.exit(main())
