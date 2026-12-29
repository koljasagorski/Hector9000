from Hector9000 import HectorRemote as remote
from Hector9000.conf import mqttTopics
import json
import math
from Hector9000.conf import drinks as drinks
from Hector9000.conf import database as db
from Hector9000.conf import HectorConfig
from Hector9000.utils import HectorSystem
from Hector9000.utils import Events
from Hector9000.utils.DrinkNames import by_new_name, drink_name
import webcolors
import paho.mqtt.client as mqtt
import time
import traceback

VERBOSE_LEVEL = 0


def debug(obj):
    if VERBOSE_LEVEL == 0:
        print("Controller: " + str(obj))


def warning(obj):
    if VERBOSE_LEVEL < 2:
        print("Controller WARNING: " + str(obj))


def error(obj):
    if VERBOSE_LEVEL < 3:
        print("Controller ERROR: " + str(obj))


# why an ingredient is missing, for the error list and the chat
RESULT_TEXT = {
    "timeout": Events.BOTTLE_TIMEOUT,
    "arm": "wurde nicht dosiert - Arm nicht in Position",
    "error": "wurde nicht dosiert - Fehler an Waage oder Ventil",
    "offline": "wurde nicht dosiert - der Hardware-Dienst antwortet nicht",
    "full": "nicht mehr dosiert - der Becher ist voll, der Drink endet hier",
}


# results of a dose that may mean: broken, not only a bottle or a cup
TROUBLE = ("arm", "error", "offline")


# settings
class HectorController:

    # The next drink starts no sooner than this after the last "end": an abort that is still under way
    # then belongs to the last drink (see HectorRemote). Nobody orders that fast by hand.
    PAUSE_S = 1.0
    ended = float("-inf")
    # An empty bottle: the drink waits so long for "go on" (repeating the step, so that the display and
    # the statistics know that it is alive), then it goes on without the rest of this ingredient.
    REFILL_S = 150
    REFILL_TELL_S = 10
    CUP_RING_S = 4          # the cup was moved: the bell rings so often until somebody answers
    # No empty glass: so long the drink waits for one (or for "anyway"), then it is off.
    GLASS_S = 90
    GLASS_TELL_S = 5
    # Does the drink still fit? The machine has no ice, people put it into the cup before they order, and
    # some come with a cup that is half full. One gram of ice or drink takes about one millilitre. Nobody
    # knows what the cup itself weighs, so this is an estimate: people can say "go", see _wait_glass().
    CUP_ML = 400            # the cups of the bar, to the brim
    CUP_SPARE_ML = 30       # stays free
    CUP_G = 60              # an empty cup is not heavier
    GLASS_STOPS = ("none", "full", "heavy")
    glass_on = True
    # The weight jumps by so many grams while a drink is poured: the pump stops and the drink waits for "go".
    # Nobody there for REFILL_S: it is off, nothing is poured without a cup. 0 = never stop.
    CUP_STOPS = (0, 10, 20, 40)
    CUP_REST_ML = 5         # less is not worth another start of the pump
    cup_stop = 20
    # Calibration of the scale: first empty, then with a known weight. The counts per gram may be so many times
    # more or less than in HectorConfig, everything else was a hand on the scale.
    SCALE_FACTOR = 4
    SCALE_TRIES = 4
    SCALE_G = (100, 2000)
    scale_ref = None        # None: never calibrated here, HectorConfig counts
    scale_empty = None
    service = None          # Events.SERVICE_STATES, None: never decided
    # Out of order: locked, and the display says so, until somebody opens Hector again. By hand (display, chat),
    # by the watchdog of the statistics, or after a drink, see _judge_drink().
    fault = None            # {"reason", "by", "ts"}
    trouble = None          # (kind, [texts]) of this drink: "silent" (no answer at the start) or one of TROUBLE
    trouble_before = False  # the last drink had trouble with arm, scale or valve
    # The hardware server answers nobody while it cleans: then no answer is no fault. Seconds, rather too long.
    MAINTENANCE_S = {"cleanMe": 1200, "dryMe": 400, "openAllValves": 60, "closeAllValves": 60, "pumpValve": 60}
    maintenance_until = float("-inf")
    locked = frozenset()    # codes of the bottles that the team does not want to be used
    empty = frozenset()     # codes of the bottles from which nothing came, until they are changed

    @staticmethod
    def get_returnTopic(topic):
        return topic + "/return"

    @staticmethod
    def get_progressTopic(topic):
        return topic + "/progress"

    def __init__(self):
        self.MQTTServer = "localhost"
        self.TopicPrefix = "Hector9000/"
        self.initDone = False
        self.client = mqtt.Client(client_id="HectorController")
        self.hector = remote.HectorRemote()
        self.LED = True
        self.db = db.Database()
        self.empty = self._load_empty()
        self.locked = self._load_empty("locked")
        self.glass_on = self._load_glass()
        self.cup_stop = self._load_cup_stop()
        self.scale_ref = self._load_scale_ref()
        self.service = self._load_service()
        self.fault = self._load_fault()
        self.alcohol = self._load_alcohol()
        drinks.set_alcohol(self.alcohol)
        drinks.set_own(self._load_own()["drinks"])
        drinks.hidden = self._load_hidden()
        self.system = HectorSystem.HectorSystem(
            commands=HectorConfig.config.get("system"), log=debug)

    # todo: When drinks are impl in DB this has to be refactored
    def available_drinks_as_JSON(self):
        return json.dumps({"drinks": HectorController._describe(drinks.on_menu())})

    @staticmethod
    def _describe(numbered):
        datalist = []
        for idOfDrink, drinkitem in numbered:
            own = "id" in drinkitem         # made on the display
            data = {
                "name": drinkitem["name"],
                "id": idOfDrink,
                "alcohol": drinks.alcoholic(drinkitem),
                "color": drinks.color_of(drinkitem),
                # what is in it: the UI picks the drinks for its cocktail wizard by this
                "ingredients": [{"code": code, "name": drinks.ingredients[code][0], "ml": ml,
                                 "alcohol": bool(drinks.ingredients[code][1]),
                                 "recipe_ml": ml if own else drinks.recipe_ml(drinkitem["name"], code)}
                                for action, code, ml in (s for s in drinkitem["recipe"] if s[0] == "ingr")]}
            if own:
                data["own"] = True
            datalist.append(data)
        return datalist

    # todo: give all Infos for stearing or ....
    def _get_drink_as_JSON(self, msg):
        drinkid = int(msg.payload)
        drink = drinks.by_number(drinkid)
        inglist = [{"name": drinks.ingredients[step[1]][0], "ammount": step[2]}
                   for step in drink["recipe"] if step[0] == "ingr"]
        data = {"id": drinkid, "name": drink["name"], "ingredients": inglist}
        debug(data)
        return json.dumps(data)

    def _get_ingredients(self, msg = None):
        debug("get_AllIngredients_asJson")
        return self.db.get_AllIngredients_asJson()

    def _get_servo(self, msg):
        debug("_get_servo: " + msg)
        servoid = int(msg.payload)
        return self.db.get_Servo(servoid)

    def _get_all_servos(self, msg = None):
        debug("get_all_servos")
        return self.db.get_Servos_asJson()

    def _set_servo(self, msg):
        debug("set_Servo")
        ing = json.loads(msg.payload)
        code = ing['code']
        servo = ing['servo']
        return self.db.set_Servo(servo, code)

    def on_connect(self, client, userdata, flags, rc):
        debug("Connected with result code " + str(rc))
        self.client.subscribe(self.TopicPrefix + "#")
        self._publish_event(Events.TOPIC_STATUS + "controller", "online", retain=True)
        self._publish_bottles()
        self._publish_glass()
        self._publish_service()
        if self.scale_ref:
            self.hector.set_scale_ref(self.scale_ref)
        if self.LED:
            self.hector.standart(type=3)

    def on_log(self, client, userdata, level, buf):
        pass  # log("LOG " + str(level) + ": " + str(userdata) + " -- " + str(buf))

    def _do_get_drinks(self, msg):
        self.client.publish(
            self.get_returnTopic(
                msg.topic),
            self.available_drinks_as_JSON())

    def _do_get_drink(self, msg):
        self.client.publish(
            self.get_returnTopic(
                msg.topic),
            self._get_drink_as_JSON(msg))

    def _do_get_ingredients(self, msg):
        self.client.publish(
            self.get_returnTopic(
                msg.topic),
            self._get_ingredients(msg))

    def _do_get_positions(self, msg):
        """The bottles exactly as dosing uses them (drinks.py reads them once at the start)."""
        positions = []
        for position, code in enumerate(drinks.available_ingredients, 1):
            if not code:
                continue        # nothing connected
            name, alcohol = drinks.ingredients.get(code, (code, False))[:2]
            positions.append({"position": position, "code": code, "name": name, "alcohol": bool(alcohol)})
        # what could be connected instead (set_position)
        choices = [{"code": code, "name": value[0], "alcohol": bool(value[1])}
                   for code, value in drinks.ingredients.items() if code not in drinks.available_ingredients]
        self.client.publish(self.TopicPrefix + mqttTopics.APITopics.get_positions + "/return", json.dumps(
            {"positions": positions, "choices": choices}, ensure_ascii=False, separators=(",", ":")))

    def _do_set_position(self, msg):
        """{"position", "code"}: another bottle is there now, "" = none. The menu follows at once."""
        position, ok = None, False
        try:
            data = json.loads(msg.payload.decode("utf-8"))
            position, code = data["position"], data["code"]
            ok = not getattr(msg, "retain", False) and self._can_connect(position, code)
        except (ValueError, KeyError, TypeError, AttributeError) as e:
            warning("set_position not understood: %s" % e)
        if ok:
            try:
                self._connect_bottle(position, code)
            except Exception as e:
                ok = False
                self.report_error("controller", "Belegung nicht gespeichert: %s" % e)
        self.client.publish(self.get_returnTopic(msg.topic), json.dumps(
            {"position": position if type(position) is int else None, "ok": ok}), qos=1)
        self._do_get_positions(msg)

    @staticmethod
    def _can_connect(position, code):
        """A bottle can be on one position only: dosing looks for the first one with this code."""
        here = drinks.available_ingredients
        if type(position) is not int or not 1 <= position <= len(here) or not isinstance(code, str):
            return False
        return code == "" or (code in drinks.ingredients and code not in here[:position - 1] + here[position:])

    def _connect_bottle(self, position, code):
        here = list(drinks.available_ingredients)
        old, here[position - 1] = here[position - 1], code
        self.db.set_Servo(position, code)       # first: the statistics read there what is connected
        drinks.set_positions(here)
        drinks.set_alcohol(self.alcohol)
        for changed in {old, code} - {""}:      # one is gone, the other one is a new bottle
            self._set_empty(changed, False)
            self._set_locked(changed, False)
        self._publish_bottles()                 # other drinks may need an empty bottle now
        self.client.publish(self.TopicPrefix + mqttTopics.APITopics.get_drinks + "/return",
                            self.available_drinks_as_JSON())

    def _load_empty(self, setting="empty"):
        try:
            return frozenset(map(str, json.loads(self.db.load_Setting(setting, "[]"))))
        except Exception as e:
            warning("%s bottles not loaded: %s" % (setting, e))
            return frozenset()

    def _load_glass(self):
        try:
            return self.db.load_Setting("glass_check", "1") != "0"
        except Exception as e:
            warning("glass check not loaded: %s" % e)
            return True

    def _publish_glass(self):
        self._publish_event(Events.TOPIC_GLASS, Events.glass_event(self.glass_on, self.cup_stop, self.scale_ref), retain=True)

    def _load_scale_ref(self):
        try:
            ref = float(self.db.load_Setting("scale_ref", "0"))
            return ref if self._ref_ok(ref) else None
        except Exception as e:
            warning("calibration not loaded: %s" % e)
            return None

    def _ref_ok(self, ref):
        usual = HectorConfig.config["hx711"]["ref"]
        return usual / self.SCALE_FACTOR <= ref <= usual * self.SCALE_FACTOR

    def _do_scale_calibrate(self, msg):
        if getattr(msg, "retain", False):
            warning("ignored a retained scale_calibrate")
            return
        self.client.publish(self.get_returnTopic(msg.topic), json.dumps(self._calibrate(msg.payload)), qos=1)

    def _calibrate(self, payload):
        """step: "empty" (now put the weight there), "done" (shown: grams before the calibration) or "failed" (reason)."""
        grams = 0
        if payload != b"empty":
            grams = int(payload) if payload.isdigit() else -1
            if not self.SCALE_G[0] <= grams <= self.SCALE_G[1]:
                return {"step": "failed", "reason": "weight"}
            if self.scale_empty is None:
                return {"step": "failed", "reason": "order"}
        for _ in range(self.SCALE_TRIES):
            raw = self.hector.scale_raw()
            if raw is None:
                return {"step": "failed", "reason": "offline"}
            if math.isfinite(raw):
                break
        else:
            return {"step": "failed", "reason": "moving"}
        if not grams:
            self.scale_empty = raw
            return {"step": "empty"}
        ref = (raw - self.scale_empty) / grams
        shown = round((raw - self.scale_empty) / (self.scale_ref or HectorConfig.config["hx711"]["ref"]))
        if not self._ref_ok(ref):
            return {"step": "failed", "reason": "weight", "shown": shown}
        self.scale_ref, self.scale_empty = ref, None
        self.hector.set_scale_ref(ref)
        try:
            self.db.save_Setting("scale_ref", "%.2f" % ref)
        except Exception as e:      # it counts until the next start
            self.report_error("controller", "Eichung nicht gespeichert: %s" % e)
        return {"step": "done", "grams": grams, "shown": shown, "ref": round(ref)}

    def _load_cup_stop(self):
        try:
            grams = int(self.db.load_Setting("cup_stop", str(self.cup_stop)))
            return grams if grams in self.CUP_STOPS else self.cup_stop
        except Exception as e:
            warning("cup stop not loaded: %s" % e)
            return self.cup_stop

    def _do_set_cup_stop(self, msg):
        if getattr(msg, "retain", False) or msg.payload not in [b"%d" % g for g in self.CUP_STOPS]:
            warning("ignored set_cup_stop")
        else:
            self.cup_stop = int(msg.payload)
            try:
                self.db.save_Setting("cup_stop", str(self.cup_stop))
            except Exception as e:      # it counts until the next start
                self.report_error("controller", "Becher-Stopp nicht gespeichert: %s" % e)
        self._publish_glass()

    def _do_set_glass_check(self, msg):
        if getattr(msg, "retain", False) or msg.payload not in (b"0", b"1"):
            warning("ignored set_glass_check")
        else:
            self.glass_on = msg.payload == b"1"
            try:
                self.db.save_Setting("glass_check", "1" if self.glass_on else "0")
            except Exception as e:      # it counts until the next start
                self.report_error("controller", "Glasprüfung nicht gespeichert: %s" % e)
        self._publish_glass()

    # Open, locked or off: one state for the display, the LED strip and the chat (utils/MatrixBot.py).
    def _load_service(self):
        try:
            state = self.db.load_Setting("service", "")
        except Exception as e:
            warning("service state not loaded: %s" % e)
            return None
        return state if state in Events.SERVICE_STATES else None

    def _publish_service(self):
        self._publish_event(Events.TOPIC_SERVICE, Events.service_event(self.service, self.fault), retain=True)

    def _load_fault(self):
        try:
            return Events.clean_fault(json.loads(self.db.load_Setting("fault", "null")))
        except Exception as e:
            warning("fault not loaded: %s" % e)
            return None

    def _save_service(self):
        try:
            self.db.save_Setting("fault", json.dumps(self.fault))
            self.db.save_Setting("service", self.service)
        except Exception as e:      # it counts until the next start
            self.report_error("controller", "Sperre nicht gespeichert: %s" % e)

    def _set_fault(self, fault):
        """Out of order from now on. The first reason stays until somebody opens Hector again."""
        if not self.fault:
            self.fault, self.service = fault, "locked"
            self._save_service()
            self.report_error("controller", "%s: %s" % (Events.OUT_OF_ORDER, fault["reason"] or "von Hand gemeldet"), "critical")
        self._publish_service()

    def _do_set_fault(self, msg):
        fault = None if getattr(msg, "retain", False) else Events.clean_fault(Events.parse(msg.payload), time.time())
        if not fault:
            warning("ignored set_fault")
        elif fault["by"] == "watchdog" and self.service == "off":
            debug("switched off: the watchdog tells it again when Hector is on")
        else:
            self._set_fault(fault)

    def _do_set_service(self, msg):
        state = msg.payload.decode("utf-8", "replace")
        if getattr(msg, "retain", False) or state not in Events.SERVICE_STATES:
            warning("ignored set_service")
        else:
            self.service = state
            if state == "open":         # locked or off: still out of order
                self.fault, self.trouble_before = None, False
            self._save_service()
        self._publish_service()

    def _load_alcohol(self):
        try:
            amounts = json.loads(self.db.load_Setting("alcohol_ml", "{}"))
            return by_new_name(amounts) if isinstance(amounts, dict) else {}
        except Exception as e:
            warning("alcohol amounts not loaded: %s" % e)
            return {}

    def _do_set_alcohol(self, msg):
        """{"name": drink, "ml": {code: ml}}: how much of its spirits a drink gets from now on."""
        name, ml, ok = None, {}, False
        try:
            data = json.loads(msg.payload.decode("utf-8"))
            name, ml = data["name"], data["ml"]
            ok = (not getattr(msg, "retain", False) and bool(ml)
                  and all(drinks.valid_alcohol(name, code, amount) for code, amount in ml.items()))
        except (ValueError, KeyError, TypeError, AttributeError) as e:
            warning("set_alcohol not understood: %s" % e)
        if ok:
            # an amount as in the recipe is not kept: a later change of the recipe counts again
            own = {code: amount for code, amount in dict(self.alcohol.get(name) or {}, **ml).items()
                   if amount != drinks.recipe_ml(name, code)}
            amounts = {other: value for other, value in self.alcohol.items() if other != name}
            if own:
                amounts[name] = own
            try:
                self.db.save_Setting("alcohol_ml", json.dumps(amounts, sort_keys=True))
                self.alcohol = amounts
                drinks.set_alcohol(amounts)
            except Exception as e:
                ok = False
                self.report_error("controller", "Alkoholmenge nicht gespeichert: %s" % e)
        self.client.publish(self.get_returnTopic(msg.topic), json.dumps(
            {"name": name if isinstance(name, str) else None, "ok": ok, "ml": ml if ok else {}}), qos=1)

    # ------------------------------------------- drinks made on the display --
    def _load_own(self):
        """{"next": number of the next one, "drinks": [{"id", "name", "ingredients": [{"code", "ml"}]}]}"""
        try:
            own = json.loads(self.db.load_Setting("own_drinks", "{}"))
            stored = [d for d in own.get("drinks", []) if isinstance(d, dict) and type(d.get("id")) is int]
            return {"next": max([drinks.OWN_FIRST, int(own.get("next", 0))] + [d["id"] + 1 for d in stored]),
                    "drinks": stored}
        except Exception as e:
            warning("own drinks not loaded: %s" % e)
            return {"next": drinks.OWN_FIRST, "drinks": []}

    def _save_own(self, own):
        """None, or "storage" if it could not be saved: then everything stays as it was."""
        try:
            self.db.save_Setting("own_drinks", json.dumps(own))
        except Exception as e:
            self.report_error("controller", "Eigene Cocktails nicht gespeichert: %s" % e)
            return "storage"
        drinks.set_own(own["drinks"])
        self._publish_bottles()         # a new drink may need an empty bottle
        self.client.publish(self.TopicPrefix + mqttTopics.APITopics.get_drinks + "/return",
                            self.available_drinks_as_JSON())
        return None

    def _do_get_own_drinks(self, msg):
        """Everything the editor needs: the drinks, also those that miss a bottle, the bottles and the limits."""
        def item(code, **more):
            return dict({"code": code, "name": drinks.ingredients[code][0],
                         "alcohol": bool(drinks.ingredients[code][1])}, **more)
        here = drinks.available_ingredients
        self.client.publish(self.get_returnTopic(msg.topic), json.dumps({
            "drinks": [{"id": d["id"], "name": d["name"], "available": drinks.doable(d, here),
                        "ingredients": [item(code, ml=ml) for _, code, ml in d["recipe"]]} for d in drinks.own_drinks],
            "ingredients": [item(code) for code in dict.fromkeys(here) if code in drinks.ingredients],
            "limits": {"drinks": drinks.OWN_MAX, "name": drinks.OWN_NAME, "ingredients": drinks.OWN_INGREDIENTS,
                       "min_ml": drinks.OWN_ML[0], "max_ml": drinks.OWN_ML[1], "alcohol_ml": drinks.ALCOHOL_ML[1]}},
            ensure_ascii=False, separators=(",", ":")))

    # ------------------------------------------------- for the web interface --
    INGREDIENT_CODE = "eigene-"     # codes of the ingredients that the team made begin with this
    INGREDIENTS_MAX = 100

    def _load_hidden(self):
        try:
            stored = json.loads(self.db.load_Setting("hidden_drinks", "[]"))
            return {drink_name(key) if isinstance(key, str) else key for key in stored if type(key) in (str, int)}
        except Exception as e:
            warning("hidden drinks not loaded: %s" % e)
            return set()

    def _do_get_setup(self, msg):
        """Everything at once: also free positions, hidden drinks and own drinks that miss a bottle."""
        numbered = drinks.possible()
        there = {number for number, _ in numbered}
        numbered += [(d["id"], d) for d in drinks.own_drinks if d["id"] not in there]
        listed = self._describe(numbered)
        for data, (number, drink) in zip(listed, numbered):
            data["hidden"] = drinks.hidden_key(drink) in drinks.hidden
            data["available"] = number in there
        self.client.publish(self.get_returnTopic(msg.topic), json.dumps({
            "positions": [{"position": p, "code": code} for p, code in enumerate(drinks.available_ingredients, 1)],
            "ingredients": [{"code": code, "name": value[0], "alcohol": bool(value[1]), "custom": code.startswith(self.INGREDIENT_CODE)}
                            for code, value in drinks.ingredients.items()],
            "drinks": listed,
            "limits": {"drinks": drinks.OWN_MAX, "name": drinks.OWN_NAME, "ingredients": drinks.OWN_INGREDIENTS,
                       "min_ml": drinks.OWN_ML[0], "max_ml": drinks.OWN_ML[1], "spirit_ml": drinks.ALCOHOL_ML}},
            ensure_ascii=False, separators=(",", ":")))

    def _menu_changed(self):
        self._publish_bottles()
        self.client.publish(self.TopicPrefix + mqttTopics.APITopics.get_drinks + "/return",
                            self.available_drinks_as_JSON())

    def _do_set_hidden(self, msg):
        number, reason = None, "invalid"
        try:
            data = self._own_payload(msg)
            number, hide = data.get("id"), data.get("hidden")
            drink = dict([(d["id"], d) for d in drinks.own_drinks] + drinks.possible()).get(number)
            if drink and type(hide) is bool:
                reason = self._hide(drink, hide)
        except (ValueError, TypeError, AttributeError) as e:
            warning("set_hidden not understood: %s" % e)
        self._answer_own(msg, number, reason)

    def _hide(self, drink, hide):
        """None, or why not. One drink always stays: an empty menu looks broken, also to deploy/hector-update."""
        key = drinks.hidden_key(drink)
        hidden = drinks.hidden | {key} if hide else drinks.hidden - {key}
        if hide and all(drinks.hidden_key(d) in hidden for _, d in drinks.possible()):
            return "last"
        return self._save_hidden(hidden)

    def _save_hidden(self, hidden):
        try:
            self.db.save_Setting("hidden_drinks", json.dumps(sorted(hidden, key=str)))
        except Exception as e:
            self.report_error("controller", "Ausgeblendete Cocktails nicht gespeichert: %s" % e)
            return "storage"
        drinks.hidden = hidden
        self._menu_changed()
        return None

    def _do_save_ingredient(self, msg):
        code, reason = None, "invalid"
        try:
            data = self._own_payload(msg)
            name, alcohol = drinks.own_name(data.get("name")), data.get("alcohol")
            if name and type(alcohol) is bool:
                code, reason = self._keep_ingredient(name, alcohol)
        except (ValueError, TypeError, AttributeError) as e:
            warning("save_ingredient not understood: %s" % e)
        self._answer_ingredient(msg, code, reason)

    def _keep_ingredient(self, name, alcohol):
        """(code, None) or (code, why not)."""
        for code, value in drinks.ingredients.items():
            if value[0].casefold() == name.casefold():      # sent twice is fine
                same = code.startswith(self.INGREDIENT_CODE) and bool(value[1]) == alcohol
                return code, None if same else "taken"
        if len(drinks.ingredients) >= self.INGREDIENTS_MAX:
            return None, "full"
        try:
            # a number is never used again: the statistics and the stock know the ingredients by their codes
            number = int(self.db.load_Setting("next_ingredient", "1"))
            self.db.save_Setting("next_ingredient", str(number + 1))
            code = "%s%d" % (self.INGREDIENT_CODE, number)
            self.db.add_Ingredient(code, name, int(alcohol))
        except Exception as e:
            self.report_error("controller", "Zutat nicht gespeichert: %s" % e)
            return None, "storage"
        drinks.ingredients[code] = (name, alcohol)
        return code, None

    def _do_delete_ingredient(self, msg):
        code, reason = None, "invalid"
        try:
            code = self._own_payload(msg).get("code")
            if isinstance(code, str) and code.startswith(self.INGREDIENT_CODE):
                reason = self._drop_ingredient(code)
        except (ValueError, AttributeError) as e:
            warning("delete_ingredient not understood: %s" % e)
        self._answer_ingredient(msg, code, reason)

    def _drop_ingredient(self, code):
        if code in drinks.available_ingredients or any(step[1] == code for d in drinks.own_drinks for step in d["recipe"]):
            return "used"
        try:
            self.db.delete_Ingredient(code)
        except Exception as e:
            self.report_error("controller", "Zutat nicht gelöscht: %s" % e)
            return "storage"
        drinks.ingredients.pop(code, None)
        return None

    def _answer_ingredient(self, msg, code, reason):
        self.client.publish(self.get_returnTopic(msg.topic), json.dumps(
            {"ok": reason is None, "code": code if isinstance(code, str) else None, "reason": reason}), qos=1)

    def _own_payload(self, msg):
        data = json.loads(msg.payload.decode("utf-8"))
        if getattr(msg, "retain", False) or not isinstance(data, dict):
            raise ValueError("no order")
        return data

    def _do_save_own_drink(self, msg):
        """{"name", "ingredients": [{"code", "ml"}]}: a new drink. With "id": changes this one."""
        number, reason = None, "invalid"
        try:
            data = self._own_payload(msg)
            number, name, recipe = data.get("id"), drinks.own_name(data.get("name")), drinks.own_recipe(data.get("ingredients"))
            if name and recipe and all(step[1] in drinks.available_ingredients for step in recipe):
                number, reason = self._keep_own_drink(number, name, recipe)
        except (ValueError, TypeError, AttributeError) as e:
            warning("save_own_drink not understood: %s" % e)
        self._answer_own(msg, number, reason)

    def _keep_own_drink(self, number, name, recipe):
        """(number, None) or (number, why not)."""
        own = self._load_own()
        old = next((d for d in drinks.own_drinks if d["id"] == number), None)
        if number is not None and old is None:
            return number, "gone"
        if number is None:
            # the display repeats an order when the answer got lost: the drink is there already
            same = next((d for d in drinks.own_drinks if d["name"] == name and d["recipe"] == recipe), None)
            if same:
                return same["id"], None
        if drinks.name_taken(name, number):
            return number, "taken"
        if number is None:
            if len(own["drinks"]) >= drinks.OWN_MAX:
                return None, "full"
            number, own["next"] = own["next"], own["next"] + 1
            own["drinks"].append({"id": number})
        entry = {"id": number, "name": name, "ingredients": [{"code": code, "ml": ml} for _, code, ml in recipe]}
        own["drinks"] = [entry if d["id"] == number else d for d in own["drinks"]]
        return number, self._save_own(own)

    def _do_delete_own_drink(self, msg):
        """{"id"}. A drink that is gone already is fine."""
        number, reason = None, "invalid"
        try:
            number = self._own_payload(msg).get("id")
            if type(number) is int and number >= drinks.OWN_FIRST:
                own = self._load_own()
                reason = self._save_own(dict(own, drinks=[d for d in own["drinks"] if d["id"] != number]))
        except (ValueError, AttributeError) as e:
            warning("delete_own_drink not understood: %s" % e)
        self._answer_own(msg, number, reason)

    def _answer_own(self, msg, number, reason):
        self.client.publish(self.get_returnTopic(msg.topic), json.dumps(
            {"ok": reason is None, "id": number if type(number) is int else None, "reason": reason}), qos=1)

    def _publish_bottles(self):
        """Retained: a display that starts later knows at once which drinks cannot be made."""
        missing = {}
        for number, drink in drinks.on_menu():
            codes = [step[1] for step in drink["recipe"] if step[0] == "ingr" and step[1] in self.empty | self.locked]
            if codes:
                missing[number] = [drinks.ingredients[code][0] for code in dict.fromkeys(codes)]
        self._publish_event(Events.TOPIC_BOTTLES, Events.bottles_event(self.empty, missing, self.locked), retain=True)

    def _set_empty(self, code, empty):
        """Hector has no level sensor: a bottle is empty when the scale saw nothing (more) come out of it."""
        if (code in self.empty) == empty:
            return
        self.empty = self.empty | {code} if empty else self.empty - {code}
        try:
            self.db.save_Setting("empty", json.dumps(sorted(self.empty)))
        except Exception as e:      # must not end a drink
            warning("empty bottles not saved: %s" % e)
        self._publish_bottles()

    def _do_bottle_refilled(self, msg):
        code = msg.payload.decode("utf-8", "replace").strip()
        if getattr(msg, "retain", False) or code not in drinks.available_ingredients or not code:
            warning("ignored bottle_refilled: " + code[:50])
            return
        self._set_empty(code, False)
        self._publish_event(Events.TOPIC_REFILLED, Events.refilled_event(code))

    def _set_locked(self, code, locked):
        if (code in self.locked) == locked:
            return
        self.locked = self.locked | {code} if locked else self.locked - {code}
        try:
            self.db.save_Setting("locked", json.dumps(sorted(self.locked)))
        except Exception as e:      # it counts until the next start
            self.report_error("controller", "Gesperrte Flaschen nicht gespeichert: %s" % e)
        self._publish_bottles()

    def _do_bottle_lock(self, msg):
        """Like empty for the guests, but nobody is told to change the bottle and its level stays."""
        try:
            data = json.loads(msg.payload.decode("utf-8"))
            code, locked = data["code"], data["locked"]
        except (ValueError, KeyError, TypeError) as e:
            warning("bottle_lock not understood: %s" % e)
            return
        if getattr(msg, "retain", False) or type(locked) is not bool or not code or code not in drinks.available_ingredients:
            warning("ignored bottle_lock")
            return
        self._set_locked(code, locked)

    def _do_bottle_empty(self, msg):
        """The team sees it before a guest has to wait for a drink that cannot come."""
        code = msg.payload.decode("utf-8", "replace").strip()
        if getattr(msg, "retain", False) or code not in drinks.available_ingredients or not code:
            warning("ignored bottle_empty: " + code[:50])
            return
        self._set_empty(code, True)

    def _do_get_servo(self, msg):
        self.client.publish(
            self.get_returnTopic(
                msg.topic),
            self._get_servo(msg))

    def _do_get_all_servos(self, msg):
        self.client.publish(
            self.get_returnTopic(
                msg.topic),
            self._get_all_servos(msg))

    def _do_set_servo(self, msg):
        self.client.publish(
            self.get_returnTopic(
                msg.topic),
            self._set_servo(msg))

    def _publish_event(self, topic, payload, retain=False):
        """Events feed the statistics and the notifier; they must never break dosing."""
        try:
            # qos 1: the broker keeps it for the statistics if that service is just restarting
            self.client.publish(topic, payload, qos=1, retain=retain)
        except Exception as e:
            warning("event not published: " + str(e))

    def _flush(self):
        """Send now: inside on_message this client would send only after the whole drink."""
        while self.client.want_write():
            if self.client.loop_write():    # not connected (any more)
                break

    def report_error(self, source, message, level="error"):
        error(source + ": " + str(message))
        self._publish_event(Events.TOPIC_ERROR, Events.error_event(source, message, level))

    def _scaled_amount(self, step):
        """ml of one recipe step for the configured cup size (recipes are for 400 ml)."""
        cupsize = int(self.db.get_Setting("cupsize"))
        return round(int(step[2]) * cupsize / 400)

    def _plan_dose(self, drink):
        plan = []
        for step in drink["recipe"]:
            if step[0] == "ingr":
                code = step[1]
                name, is_alcohol = drinks.ingredients[code][0], drinks.ingredients[code][1]
                plan.append({"code": code, "name": name, "alcohol": bool(is_alcohol),
                             "valve": drinks.available_ingredients.index(code) + 1,
                             "ml": self._scaled_amount(step)})
        return plan

    def _do_dose_drink(self, msg):
        if getattr(msg, "retain", False):
            warning("ignored a retained doseDrink")     # it would pour again at every restart
            return
        drinkid = int(msg.payload)
        if self.service in ("locked", "off"):       # the display offers no drinks then, this is for all others
            warning("ignored doseDrink: Hector is " + self.service)
            self._publish_event(Events.TOPIC_STEP, Events.step_event(
                "end", drinkid, drinks.by_number(drinkid)["name"], 0, status="aborted"))
            return
        drink = dict(drinks.on_menu()).get(drinkid)
        if drink and any(step[0] == "ingr" and step[1] in self.locked for step in drink["recipe"]):
            warning("ignored doseDrink: a bottle for %s is locked" % drink["name"])     # a display with an old list
            self._publish_event(Events.TOPIC_STEP, Events.step_event("end", drinkid, drink["name"], 0, status="aborted"))
            return
        if not drink and any(number == drinkid for number, _ in drinks.possible()):
            warning("ignored doseDrink: number %d is hidden" % drinkid)
            self._publish_event(Events.TOPIC_STEP, Events.step_event(
                "end", drinkid, drinks.by_number(drinkid, drinks.possible())["name"], 0, status="aborted"))
            return
        started = time.time()
        failed = []
        status = "failed"
        try:
            status = self._dose_drink(msg, drinkid, failed)
        finally:        # on_message logs an exception and publishes the error event
            self.client.publish(self.get_progressTopic(msg.topic), "end", qos=1)
            self._publish_event(Events.TOPIC_DOSE_DONE, Events.dose_finished(
                drinkid, status, time.time() - started, failed))
            self._flush()
            self.ended = time.monotonic()
            self._judge_drink(status)

    def _dose_trouble(self, kind, message):
        """What went wrong, told after the drink: together with "out of order" it is one message in the chat."""
        error("dosing: " + message)
        self.trouble = (kind, (self.trouble[1] if self.trouble else []) + [message])

    def _judge_drink(self, status):
        """Can Hector go on? The arm is in, the display has shown the result. A single error of arm, scale or
        valve may have been a hand or a loose contact, so it takes a second sign; a server that falls silent
        in the middle of a drink does not."""
        trouble, self.trouble = self.trouble, None
        if not trouble:
            if status in ("ok", "partial"):
                self.trouble_before = False
            return
        kind, texts = trouble
        broken = self._is_broken(kind)
        if kind in ("arm", "error"):
            self.trouble_before = True
        if broken:
            self._set_fault(Events.clean_fault({"reason": texts[0], "by": "auto"}, time.time()))
            return
        for text in texts:
            self._publish_event(Events.TOPIC_ERROR, Events.error_event("dosing", text))

    def _is_broken(self, kind):
        if kind == "offline":
            return True
        if kind == "silent":            # busy or just starting? ask once more
            return time.monotonic() > self.maintenance_until and self.hector.drink_start() is False
        if self.trouble_before:
            return True                 # two drinks in a row
        # None: the server does not answer, it restarts when a valve does not close. unknown: the scale is dead
        return kind == "error" and self.hector.glass_check() in (None, "unknown")

    def _dose_drink(self, msg, drinkid, failed):
        debug("start dosing drink")
        drink = drinks.by_number(drinkid)
        plan = self._plan_dose(drink)
        self._publish_event(Events.TOPIC_DOSE, Events.dose_started(
            drinkid, drink["name"], drinks.alcoholic(drink),
            int(self.db.get_Setting("cupsize")), plan))
        # Return ID of drink to identify that drink creation starts
        self.client.publish(self.get_returnTopic(msg.topic), msg.payload)
        self.client.publish(self.get_progressTopic(msg.topic), 0)

        def step(phase, **data):
            self._publish_event(Events.TOPIC_STEP, Events.step_event(
                phase, drinkid, drink["name"], len(plan), **data))
            self._flush()

        status = "failed"
        try:
            step("arm_out")
            time.sleep(max(0.0, self.ended + self.PAUSE_S - time.monotonic()))
            status = self._pour_drink(msg, drink, plan, failed, step)
            if status == "aborted":
                step("aborted")
            elif self.LED and status != "failed":
                self.hector.drinkfinish()
        finally:
            try:
                step("arm_in")
                self.hector.arm_in()
                self.hector.light_off()
                self.hector.arm_isInOutPos()    # is answered when the arm is in
                debug("reset hardware")
            finally:
                step("end", status=status)
        if status in ("ok", "partial"):
            self.hector.ping(3, 0)
        debug("dosing drink finished: " + status)
        return status

    def _pour_drink(self, msg, drink, plan, failed, step):
        """Pours all ingredients. Returns the status of the drink."""
        if self.hector.drink_start() is False:
            self._dose_trouble("silent", "%s: der Hardware-Dienst antwortet nicht" % drink["name"])
            return "failed"
        if self.hector.is_aborted():
            return "aborted"
        if self._wait_glass(step, self._room(plan)) == "aborted":
            return "aborted"
        if self.LED:
            color = drinks.color_of(drink)
            if color:
                self.hector.dosedrink(color=tuple(webcolors.hex_to_rgb(color)))
            else:
                self.hector.dosedrink()
        self.hector.light_on()
        self.hector.arm_out()
        self.hector.arm_isInOutPos()            # is answered when the arm is out
        debug("dose drink preparation complete")
        for n, ing in enumerate(plan, 1):
            if self.hector.is_aborted():
                return "aborted"

            had, changed = 0, False     # ml in the glass from the bottle that ran empty, "go on" was pressed

            def progress(ml, seconds):
                share = min(1.0, max(0.0, (had + ml) / ing["ml"])) if ing["ml"] else 1.0
                self.client.publish(self.get_progressTopic(msg.topic),
                                    round(100.0 * (n - 1 + share) / len(plan), 1))
                self._flush()

            while True:
                rest = dict(ing, ml=ing["ml"] - had)
                step("pour", step=n, ing=rest, had=had)
                dosed = self.hector.valve_dose(index=ing["valve"] - 1, amount=rest["ml"], cback=progress,
                                               jump=self.cup_stop)
                step("poured", step=n, ing=rest, dosed=dosed, had=had)
                if dosed["result"] == "aborted":
                    return "aborted"
                if dosed["result"] == "full":      # no "go on": whatever is missing stays missing
                    if ing["ml"] - had - int(dosed["ml"] or 0) >= self.CUP_REST_ML:
                        failed.append(ing["code"])
                    failed.extend(later["code"] for later in plan[n:])
                    if failed:
                        self.report_error("dosing", "%s: %s (%d ml) %s" % (
                            drink["name"], ing["name"], rest["ml"], RESULT_TEXT["full"]), "warning")
                    time.sleep(1)
                    return "failed" if len(failed) == len(plan) else "partial" if failed else "ok"
                if dosed["result"] == "jump":
                    had = min(ing["ml"], had + max(0, int(dosed["ml"] or 0)))
                    if self._wait_people(lambda: step("cup", step=n, ing=ing, had=had), ("go",), ring=True) != "go":
                        return "aborted"        # the red button, or nobody there
                    if ing["ml"] - had < self.CUP_REST_ML:
                        dosed = dict(dosed, ok=True)
                        break
                    continue
                if dosed["result"] in ("ok", "timeout"):
                    self._set_empty(ing["code"], dosed["result"] == "timeout")
                if dosed["ok"] and changed:
                    self._publish_event(Events.TOPIC_REFILLED, Events.refilled_event(ing["code"]))
                if not dosed["ok"]:
                    text = "%s: %s (%d ml) %s" % (drink["name"], ing["name"], rest["ml"], RESULT_TEXT[dosed["result"]])
                    if dosed["result"] in TROUBLE:
                        self._dose_trouble(dosed["result"], text)
                    else:
                        self.report_error("dosing", text)
                if dosed["result"] != "timeout":
                    break
                had = min(ing["ml"] - 1, had + max(0, int(dosed["ml"] or 0)))
                answer = self._wait_people(lambda: step("refill", step=n, ing=ing, had=had), ("go", "skip"))
                if answer == "aborted":
                    return "aborted"
                if answer != "go":
                    break
                changed = True
            if not dosed["ok"]:
                failed.append(ing["code"])
                if dosed["result"] in ("offline", "error"):
                    return "failed"             # the other bottles would fail as well
            progress(ing["ml"] - had, 0)
        time.sleep(1)                           # the last drops
        if self.hector.is_aborted():
            return "aborted"
        if failed and len(failed) == len(plan):
            return "failed"
        return "partial" if failed else "ok"

    def _room(self, plan):
        """Grams that may stand on the scale before this drink, None = do not look. Only with a calibrated
        scale: grams that are no grams must not keep anybody from the drink."""
        if not self.scale_ref:
            return None
        return self.CUP_ML - self.CUP_SPARE_ML - sum(i["ml"] for i in plan) + self.CUP_G

    def _glass_state(self, room):
        """GlassWatch.check(), and "heavy": a cup is there, but with more in it than leaves room for the drink."""
        state = self.hector.glass_check()
        if room is not None and state in ("ok", "unknown"):
            over = self.hector.glass_over()
            if over is not None and over > room:
                return "heavy"
        return state

    def _wait_glass(self, step, room=None):
        """Before anything moves: is there an empty glass, with room for the drink? "aborted" or None. The
        people can say "go" when it is taken for the last drink or for too full, but not without a glass:
        HectorHardware would pour nothing then."""
        if not self.glass_on:
            return None
        for _ in range(3):
            state = self._glass_state(room)
            if state != "unsteady":
                break
        if state not in self.GLASS_STOPS:
            return None
        end, told, told_at, good, first = time.monotonic() + self.GLASS_S, None, 0.0, 0, True
        while time.monotonic() < end:
            seen = state if state in self.GLASS_STOPS else told
            if seen != told or time.monotonic() - told_at >= self.GLASS_TELL_S:
                told, told_at = seen, time.monotonic()
                step("glass", glass=told)
            answer = self.hector.wait_refill(1, first=first)
            first = False
            if answer == "aborted":
                return answer
            if answer and told in ("full", "heavy"):
                self.hector.glass_anyway()
                break
            state = self._glass_state(room)
            good = good + 1 if state not in self.GLASS_STOPS + ("unsteady",) else 0
            if good == 2:               # twice: the hand is gone
                break
        else:
            return "aborted"            # nobody there
        step("arm_out")
        return None

    def _wait_people(self, tell, answers, ring=False):
        """In the middle of a drink: pump and valve are off, the arm stays. One of the answers, "aborted" or None.
        ring: the bell rings all the time (the server rings one after the other, nothing is pumped meanwhile)."""
        every = self.CUP_RING_S if ring else self.REFILL_TELL_S
        for turn in range(self.REFILL_S // every):
            tell()
            if ring:
                self.hector.ping(3, 0)
            answer = self.hector.wait_refill(every, first=turn == 0)
            if answer == "aborted" or answer in answers:
                return answer
        return None

    def _start_maintenance(self, name):
        """An abort is latched in the server, so this begins like a drink: by clearing it."""
        if self.hector.drink_start() is False:
            self.report_error("controller", "%s: der Hardware-Dienst ist beschäftigt oder antwortet nicht" % name)
            return False
        return not self.hector.is_aborted()

    def _do_system_action(self, msg, action):
        ok = self.system.handle(action, retained=bool(getattr(msg, "retain", False)))
        self.client.publish(self.get_returnTopic(msg.topic), "ok" if ok else "error")

    def _do_set_time(self, msg):
        retained = bool(getattr(msg, "retain", False))
        ok = self.system.set_time(msg.payload, retained=retained)
        self.client.publish(self.get_returnTopic(msg.topic), "ok" if ok else "error")
        if not ok and not retained:
            self._publish_event(Events.TOPIC_ERROR, Events.error_event(
                "system", "Uhr stellen fehlgeschlagen", level="warning"))

    def on_message(self, client, userdata, msg):
        if msg.topic.endswith("/progress") or msg.topic in (
                self.TopicPrefix + mqttTopics.APITopics.abort, self.TopicPrefix + mqttTopics.APITopics.bell_stroke):
            return  # several a second: not into the log (SD card). HectorRemote takes care of the abort.
        debug("on_message: topic " + str(msg.topic) +
              ", msg: " + str(msg.payload))
        try:
            currentTopic = msg.topic
            takes_s = self.MAINTENANCE_S.get(currentTopic.replace(self.TopicPrefix, "", 1))
            if takes_s:
                self.maintenance_until = max(self.maintenance_until, time.monotonic() + takes_s)
            if ("/Hardware/" in currentTopic or "/LEDStrip/" in currentTopic
                    or "/event/" in currentTopic or "/status/" in currentTopic):
                return  # ignore own Hardware calls, LED messages and events
            elif currentTopic.endswith("/return"):
                return  # ignore our own return messages
            elif currentTopic == self.TopicPrefix + "standby":
                self.hector.standby()
            elif currentTopic == self.TopicPrefix + "standart":
                color = tuple(msg.payload.decode("utf-8").split(","))
                self.hector.standart(color=color)
            elif currentTopic == self.TopicPrefix + mqttTopics.APITopics.get_drinks:
                self._do_get_drinks(msg)
            elif currentTopic == self.TopicPrefix + mqttTopics.APITopics.get_ingredientsForDrink:
                self._do_get_drink(msg)
            elif currentTopic == self.TopicPrefix + mqttTopics.APITopics.get_ingredientsList:
                self._do_get_ingredients(msg)
            elif currentTopic == self.TopicPrefix + mqttTopics.APITopics.get_positions:
                self._do_get_positions(msg)
            elif currentTopic == self.TopicPrefix + mqttTopics.APITopics.set_position:
                self._do_set_position(msg)
            elif currentTopic == self.TopicPrefix + mqttTopics.APITopics.bottle_refilled:
                self._do_bottle_refilled(msg)
            elif currentTopic == self.TopicPrefix + mqttTopics.APITopics.bottle_lock:
                self._do_bottle_lock(msg)
            elif currentTopic == self.TopicPrefix + mqttTopics.APITopics.bottle_empty:
                self._do_bottle_empty(msg)
            elif currentTopic == self.TopicPrefix + mqttTopics.APITopics.set_glass_check:
                self._do_set_glass_check(msg)
            elif currentTopic == self.TopicPrefix + mqttTopics.APITopics.set_cup_stop:
                self._do_set_cup_stop(msg)
            elif currentTopic == self.TopicPrefix + mqttTopics.APITopics.scale_calibrate:
                self._do_scale_calibrate(msg)
            elif currentTopic == self.TopicPrefix + mqttTopics.APITopics.set_service:
                self._do_set_service(msg)
            elif currentTopic == self.TopicPrefix + mqttTopics.APITopics.set_fault:
                self._do_set_fault(msg)
            elif currentTopic == self.TopicPrefix + mqttTopics.APITopics.set_alcohol:
                self._do_set_alcohol(msg)
            elif currentTopic == self.TopicPrefix + mqttTopics.APITopics.get_own_drinks:
                self._do_get_own_drinks(msg)
            elif currentTopic == self.TopicPrefix + mqttTopics.APITopics.save_own_drink:
                self._do_save_own_drink(msg)
            elif currentTopic == self.TopicPrefix + mqttTopics.APITopics.delete_own_drink:
                self._do_delete_own_drink(msg)
            elif currentTopic == self.TopicPrefix + mqttTopics.APITopics.get_setup:
                self._do_get_setup(msg)
            elif currentTopic == self.TopicPrefix + mqttTopics.APITopics.set_hidden:
                self._do_set_hidden(msg)
            elif currentTopic == self.TopicPrefix + mqttTopics.APITopics.save_ingredient:
                self._do_save_ingredient(msg)
            elif currentTopic == self.TopicPrefix + mqttTopics.APITopics.delete_ingredient:
                self._do_delete_ingredient(msg)
            elif currentTopic == self.TopicPrefix + mqttTopics.APITopics.get_servo:
                self._do_get_servo(msg)
            elif currentTopic == self.TopicPrefix + mqttTopics.APITopics.get_allservos:
                self._do_get_all_servos(msg)
            elif currentTopic == self.TopicPrefix + mqttTopics.APITopics.set_servo:
                self._do_set_servo(msg)
            elif currentTopic == self.TopicPrefix + mqttTopics.APITopics.light_on:
                self.hector.light_on()
            elif currentTopic == self.TopicPrefix + mqttTopics.APITopics.light_off:
                self.hector.light_off()
            elif currentTopic == self.TopicPrefix + mqttTopics.APITopics.ring:
                self.hector.ping(2, 1)
            elif currentTopic == self.TopicPrefix + mqttTopics.APITopics.doseDrink:
                self._do_dose_drink(msg)
                pass
            elif currentTopic == self.TopicPrefix + mqttTopics.APITopics.cleanMe:
                # ToDo: Develop proper methode in Server
                if self._start_maintenance("Reinigen"):
                    for i in range(12):
                        self.hector.clean(i)
            elif currentTopic == self.TopicPrefix + mqttTopics.APITopics.dryMe:
                if self._start_maintenance("Trocknen"):
                    for i in range(12):
                        self.hector.dry(i)
            elif currentTopic == self.TopicPrefix + mqttTopics.APITopics.dose_resume:
                pass        # HectorRemote has it already: this loop would handle it only after the drink
            elif currentTopic == self.TopicPrefix + mqttTopics.APITopics.pumpValve:
                pass        # HectorServer takes it itself: this loop would handle it only after a drink
            elif currentTopic == self.TopicPrefix + mqttTopics.APITopics.openAllValves:
                if self._start_maintenance("Ventile öffnen"):
                    self.hector.all_valve_open()
            elif currentTopic == self.TopicPrefix + mqttTopics.APITopics.closeAllValves:
                self.hector.all_valve_close()
                pass
            elif currentTopic == self.TopicPrefix + mqttTopics.APITopics.reboot:
                self._do_system_action(msg, HectorSystem.REBOOT)
            elif currentTopic == self.TopicPrefix + mqttTopics.APITopics.update:
                self._do_system_action(msg, HectorSystem.UPDATE)
            elif currentTopic in (self.TopicPrefix + mqttTopics.APITopics.update_state,
                                  self.TopicPrefix + mqttTopics.APITopics.set_no_alcohol,
                                  self.TopicPrefix + mqttTopics.APITopics.set_flags,
                                  self.TopicPrefix + mqttTopics.APITopics.open_settings):
                pass        # for the display
            elif currentTopic == self.TopicPrefix + mqttTopics.APITopics.kioskExit:
                self._do_system_action(msg, HectorSystem.KIOSK_EXIT)
            elif currentTopic == self.TopicPrefix + mqttTopics.APITopics.setTime:
                self._do_set_time(msg)
            else:
                warning("unknown topic: " + currentTopic +
                        ", msg " + str(msg.payload))

            debug("handled message " + currentTopic + " / " + str(msg.payload))
            self._flush()

        except Exception as e:
            error(str(e) + "\n" + traceback.format_exc())
            self._publish_event(Events.TOPIC_ERROR, Events.error_event(
                "controller", "%s: %s" % (msg.topic.split("Hector9000/")[-1], e)))

    def connect(self):
        debug("starting")
        self.client.on_connect = self.on_connect
        self.client.on_message = self.on_message
        self.client.on_log = self.on_log
        self.client.will_set(Events.TOPIC_STATUS + "controller", "offline", retain=True)
        # QoS 1 messages are confirmed only after on_message, i.e. after the whole drink. From the 21st
        # on paho would hold them back (default 20) and the live status would stop.
        self.client.max_inflight_messages_set(500)
        self.client.connect(self.MQTTServer, 1883, 60)
        debug("started")
        self.client.loop_forever()      # single threaded like loop(), but reconnects when the broker restarts


def main():
    controller = HectorController()
    controller.connect()


if __name__ == "__main__":
    main()
