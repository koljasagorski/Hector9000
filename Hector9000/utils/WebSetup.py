#!/usr/bin/env python3
# -*- coding: utf8 -*-
##
#   WebSetup.py     the settings of the display in the web interface (/admin): drinks, bottles, switches
#
#   Nothing is stored here. The controller keeps the drinks, bottles and switches, the display keeps the lock of
#   alcohol, the flags and the colours; both are asked and told over MQTT, exactly as the settings on the display do it. So
#   the web interface and the display always show the same. Whatever moves the hardware is not in here.
#

import json
import threading

from Hector9000.utils import Events

P = Events.PREFIX
TOPIC_SETUP = P + "get_setup"
TOPIC_LED = P + "LEDStrip/ambient"
TOPIC_THEME = P + "LEDStrip/theme"
ANSWER_S = 4
MAX_SETUP = 200000              # characters
CUP_STOPS = (0, 10, 20, 40)         # as HectorController.CUP_STOPS
THEMES = ("dark", "light", "pink", "green", "teal", "autumn", "yellow", "lilac")    # as in the WebUI

REASONS = {
    "taken": "Diesen Namen gibt es schon.", "full": "Es sind schon zu viele.", "gone": "Den gibt es nicht mehr.",
    "last": "Das ist der letzte sichtbare Cocktail, einer muss bleiben.", "storage": "Hector konnte es nicht speichern.",
    "used": "Diese Zutat ist angeschlossen oder steckt in einem eigenen Cocktail.", "invalid": "Das passt so nicht.",
}
BUSY = "Es wird gerade ein Drink zubereitet. Gleich noch einmal versuchen."
SILENT = "Hectors Steuerung antwortet nicht. Bitte nachsehen, ob die Änderung angekommen ist."
NO_DISPLAY = "Das Display antwortet nicht. Dort ist diese Einstellung gespeichert."

# answered by the controller: action -> (topic, fields of the order)
ORDERS = {
    "set_position": ("set_position", ("position", "code")),
    "drink_alcohol": ("set_alcohol", ("name", "ml")),
    "save_drink": ("save_own_drink", ("id", "name", "ingredients")),
    "delete_drink": ("delete_own_drink", ("id",)),
    "hide_drink": ("set_hidden", ("id", "hidden")),
    "save_ingredient": ("save_ingredient", ("name", "alcohol")),
    "delete_ingredient": ("delete_ingredient", ("code",)),
}
ACTIONS = tuple(ORDERS) + ("bottle_empty", "bottle_lock", "glass_check", "cup_stop", "alcohol", "flags", "theme")


class WebSetup:

    def __init__(self, app, wait_s=ANSWER_S):
        self.app, self.wait_s = app, wait_s
        self._news = threading.Condition()
        self._waiting = []              # [topic, fits, answer]
        self._orders = threading.Lock()     # one order at a time: the answers carry no number
        self.setup = None               # the last answer to get_setup
        self.glass = {}                 # Events.TOPIC_GLASS
        self.no_alcohol = None          # True or False as the display said, None = not known
        self.flags = None               # the same for the flags behind the languages
        self.led = self.theme = None

    # ---------------------------------------------------------------- mqtt --
    def on_mqtt(self, topic, payload, retained=False):
        text = payload.decode("utf-8", "replace") if isinstance(payload, bytes) else str(payload)
        with self._news:
            if topic == Events.TOPIC_GLASS:
                self.glass = Events.parse(payload) or {}
            elif topic == Events.TOPIC_NO_ALCOHOL + "/return" and not retained and text in ("0", "1"):
                self.no_alcohol = text == "1"
            elif topic == Events.TOPIC_FLAGS + "/return" and not retained and text in ("0", "1"):
                self.flags = text == "1"
            elif topic == TOPIC_LED:
                self.led = text[:20]
            elif topic == TOPIC_THEME:
                self.theme = text[:20]
            elif topic not in (Events.TOPIC_BOTTLES, Events.TOPIC_NO_ALCOHOL + "/return") and not topic.endswith("/return"):
                return
            if not retained:
                for w in self._waiting:
                    if w[0] == topic and w[2] is None and w[1](text):
                        w[2] = text
            self._news.notify_all()

    def _ask(self, *questions):
        """[(topic, payload, fits, answers on)]: the answers as text, None for those that did not come in time"""
        mine = [[back, fits, None] for _, _, fits, back in questions]
        with self._news:
            self._waiting += mine
        try:
            for topic, payload, _, _ in questions:
                self.app.publish(topic, payload, False)
            with self._news:
                self._news.wait_for(lambda: all(w[2] is not None for w in mine), self.wait_s)
        finally:
            with self._news:
                self._waiting = [w for w in self._waiting if not any(w is m for m in mine)]
        return [w[2] for w in mine]

    # ---------------------------------------------------------------- read --
    def switches(self):
        app = self.app
        return {"service": app.service, "fault": app.fault, "empty": sorted(app.empty), "locked": sorted(app.locked),
                "missing": app.missing, "glass_check": self.glass.get("check"), "cup_stop": self.glass.get("jump"),
                "no_alcohol": self.no_alcohol, "flags": self.flags, "led": self.led, "theme": self.theme}

    @staticmethod
    def _setup(text):
        """Events.parse() takes only short messages, this one is long."""
        try:
            data = json.loads(text) if len(text) <= MAX_SETUP else None
        except (ValueError, RecursionError):
            return None
        return data if isinstance(data, dict) and all(isinstance(data.get(k), list) for k in ("positions", "ingredients", "drinks")) \
            and isinstance(data.get("limits"), dict) else None

    def read(self, busy):
        """setup: None if the controller never answered. fresh: it is as of now."""
        questions = [(topic, "?", lambda text: text in ("0", "1"), topic + "/return") for topic in (Events.TOPIC_NO_ALCOHOL, Events.TOPIC_FLAGS)]
        if not busy:        # the controller answers only after the drink
            questions.append((TOPIC_SETUP, "true", lambda text: self._setup(text) is not None, TOPIC_SETUP + "/return"))
        answers = self._ask(*questions)
        if answers[0] is None:
            self.no_alcohol = None
        if answers[1] is None:
            self.flags = None
        fresh = len(answers) > 2 and answers[2] is not None
        if fresh:
            self.setup = self._setup(answers[2])
        return {"setup": self.setup, "fresh": fresh, "switches": self.switches()}

    # -------------------------------------------------------------- change --
    @staticmethod
    def detail(args):
        """for the list of events"""
        return " ".join("%s=%s" % (k, v) for k, v in args.items() if isinstance(v, (str, int, bool)))[:100]

    def action(self, name, args, busy):
        """(answer, HTTP status)"""
        with self._orders:
            if name in ORDERS:
                return self._order(name, args, busy)
            if name in ("alcohol", "flags", "glass_check", "bottle_lock") and type(args.get("on")) is not bool:
                return self._no("an oder aus?")
            if name in ("alcohol", "flags"):        # the display keeps a lock of alcohol, so "on" is 0 there
                topic = Events.TOPIC_FLAGS if name == "flags" else Events.TOPIC_NO_ALCOHOL
                want = "1" if args["on"] == (name == "flags") else "0"
                answer = self._ask((topic, want, lambda text: text == want, topic + "/return"))
                return ({"ok": True}, 200) if answer[0] else self._no(NO_DISPLAY, 504)
            if name == "theme":
                if args.get("theme") not in THEMES:
                    return self._no("unbekannte Farbe")
                self.app.publish(TOPIC_THEME, args["theme"], True)
                return {"ok": True}, 200
            if name in ("glass_check", "cup_stop"):
                value = args.get("on") if name == "glass_check" else args.get("grams")
                if name == "cup_stop" and (type(value) is not int or value not in CUP_STOPS):
                    return self._no("unbekannter Wert")
                field = "check" if name == "glass_check" else "jump"
                return self._tell("set_" + name, str(int(value)), busy, Events.TOPIC_GLASS,
                                  lambda text: (Events.parse(text) or {}).get(field) == value)
            code = args.get("code")
            if not isinstance(code, str) or code not in self.app.bottle_names():
                return self._no("Diese Flasche ist nicht angeschlossen.")
            if name == "bottle_empty":
                return self._bottle(name, code, code, busy, "empty", True)
            return self._bottle(name, code, json.dumps({"code": code, "locked": args["on"]}), busy, "locked", args["on"])

    @staticmethod
    def _no(text, status=400):
        return {"ok": False, "error": text}, status

    def _bottle(self, topic, code, payload, busy, field, want):
        if (code in getattr(self.app, field)) == want:
            return {"ok": True}, 200        # then the controller says nothing
        return self._tell(topic, payload, busy, Events.TOPIC_BOTTLES,
                          lambda text: (code in ((Events.parse(text) or {}).get(field) or [])) == want)

    def _tell(self, topic, payload, busy, event, fits):
        """An order that is answered by an event. While a drink is made it waits in the queue of the controller."""
        if busy:
            self.app.publish(P + topic, payload, False)
            return {"ok": True, "later": True}, 200
        answer = self._ask((P + topic, payload, fits, event))
        return ({"ok": True}, 200) if answer[0] else self._no(SILENT, 504)

    def _order(self, name, args, busy):
        if busy:
            return self._no(BUSY, 409)
        topic, fields = ORDERS[name]
        order = {k: args[k] for k in fields if args.get(k) is not None}
        same = {"set_position": "position", "drink_alcohol": "name"}.get(name)

        def fits(text):
            data = Events.parse(text)
            return isinstance(data, dict) and "ok" in data and (not same or data.get(same) in (None, order.get(same)))

        answer = self._ask((P + topic, json.dumps(order, ensure_ascii=False), fits, P + topic + "/return"))[0]
        if answer is None:
            return self._no(SILENT, 504)
        data = Events.parse(answer)
        if data["ok"]:
            return {"ok": True, "id": data.get("id"), "code": data.get("code")}, 200
        return self._no(REASONS.get(data.get("reason"), REASONS["invalid"]))
