#!/usr/bin/env python3
# -*- coding: utf8 -*-
##
#   Events.py     Structured events that Hector publishes on MQTT
#
#   The statistics service (StatsServer.py) and the notifier (Matrix bot)
#   listen to these topics. Payloads are small JSON objects so that they can
#   be read by anything (mosquitto_sub, a dashboard, a bot).
#
#     Hector9000/event/dose        a drink starts (id, name, ingredients in ml)
#     Hector9000/event/step        what is being done right now (see step_event)
#     Hector9000/event/dose_done   a drink ended (ok / partial / failed / aborted)
#     Hector9000/event/bottles     retained: which bottles are empty, which drinks miss something
#     Hector9000/event/refilled    an empty bottle was changed (code)
#     Hector9000/event/glass       retained: is the check for an empty glass switched on, which jump of the weight stops
#     Hector9000/event/service     retained: is Hector open, locked or switched off, and is it out of order
#     Hector9000/event/facts       retained, from the statistics: numbers for the idle screen
#     Hector9000/event/talks       retained, from the statistics: next talks for the idle screen (utils/Schedule.py)
#     Hector9000/event/chat_text   retained, from the statistics: a line a moderator wrote in the chat (see chat_text_event)
#     Hector9000/event/notice      retained, from the chat: the page "technical maintenance" of the display (see notice_event)
#     Hector9000/get_stats         question of the display, answered on get_stats/return (see stats_answer)
#     Hector9000/get_inventory     the same with what is in stock (utils/Inventory.py); save_inventory: an entry of the team
#     Hector9000/event/error       something went wrong (source, message)
#     Hector9000/event/doom        the Doom easter egg was closed (seconds)
#     Hector9000/status/<service>  retained "online" / "offline" (last will)
#

import json
import math
import time

PREFIX = "Hector9000/"

TOPIC_DOSE = PREFIX + "event/dose"
TOPIC_STEP = PREFIX + "event/step"
TOPIC_DOSE_DONE = PREFIX + "event/dose_done"
TOPIC_BOTTLES = PREFIX + "event/bottles"
TOPIC_REFILLED = PREFIX + "event/refilled"
TOPIC_GLASS = PREFIX + "event/glass"
TOPIC_SERVICE = PREFIX + "event/service"
TOPIC_SET_FAULT = PREFIX + "set_fault"
TOPIC_FACTS = PREFIX + "event/facts"
TOPIC_TALKS = PREFIX + "event/talks"
TOPIC_CHAT_TEXT = PREFIX + "event/chat_text"
TOPIC_NOTICE = PREFIX + "event/notice"
TOPIC_GET_STATS = PREFIX + "get_stats"
TOPIC_GET_INVENTORY = PREFIX + "get_inventory"
TOPIC_SAVE_INVENTORY = PREFIX + "save_inventory"    # {"code", "kind", "packs", "pack_ml", "price", "ref"} or {"undo": code, "id"}
# asked by the statistics (chat), answered on /return: by the display, the hardware and the controller
TOPIC_NO_ALCOHOL = PREFIX + "set_no_alcohol"        # "1", "0" or "?": the display tells "1" or "0"
TOPIC_FLAGS = PREFIX + "set_flags"                  # the same for the flags behind the languages
TOPIC_OPEN_SETTINGS = PREFIX + "open_settings"      # the display opens its settings once without the password: "open", "busy", "update"
TOPIC_SCALE = PREFIX + "Hardware/scale_readout"
TOPIC_DRINKS = PREFIX + "get_drinks"
TOPIC_ERROR = PREFIX + "event/error"
TOPIC_DOOM = PREFIX + "event/doom"
TOPIC_STATUS = PREFIX + "status/"

LEVELS = ("info", "warning", "error", "critical")
PHASES = ("arm_out", "glass", "pour", "poured", "refill", "cup", "aborted", "arm_in", "end")
SERVICE_STATES = ("open", "locked", "off")
FAULT_BY = ("auto", "watchdog", "display", "chat")     # who found out that Hector is out of order
STATUSES = ("ok", "partial", "failed", "aborted")

# nobody should be able to flood the database through MQTT
MAX_TEXT = 300


def _text(value, limit=MAX_TEXT):
    return str(value)[:limit]


def dose_started(drink_id, name, alcohol, cup_ml, plan, now=None):
    """plan: list of dicts (code, name, ml, alcohol) in dosing order."""
    return json.dumps({
        "drink_id": int(drink_id),
        "drink": _text(name),
        "alcohol": bool(alcohol),
        "cup_ml": int(cup_ml),
        "ingredients": [
            {"code": _text(p["code"], 50), "name": _text(p["name"], 100),
             "ml": int(p["ml"]), "alcohol": bool(p.get("alcohol", False))}
            for p in plan],
        "ts": time.time() if now is None else now,
    })


def step_event(phase, drink_id, drink, steps, step=0, ing=None, dosed=None, status=None, had=0, glass=None,
               now=None):
    """One phase of a drink, in this order: arm_out, (pour, poured) per ingredient, [aborted,]
    arm_in, end. ing: entry of the plan (pour, poured), dosed: HectorAPI.dose_result (poured),
    status: how the drink ended (end). A bottle that runs empty: poured, refill (repeated while the
    machine waits), then pour and poured again for the rest; had: ml that were in the glass before.
    The weight jumps: poured (result jump), cup (repeated while the machine waits; had as above), then as above.
    No empty glass: arm_out, glass (repeated while the machine waits; glass: "none", "full": the last
    drink is still there, or "heavy": ice or a rest in the cup leaves no room for this drink), then
    arm_out again or aborted."""
    if phase not in PHASES:
        raise ValueError("unknown phase %r" % phase)
    data = {"phase": phase, "drink_id": int(drink_id), "drink": _text(drink),
            "step": int(step), "steps": int(steps)}
    if ing:
        data.update(code=_text(ing["code"], 50), name=_text(ing["name"], 100),
                    valve=int(ing["valve"]), ml=int(ing["ml"]))
    if had:
        data["had"] = int(had)
    if dosed:
        data.update(poured_ml=dosed["ml"], duration_s=dosed["s"], first_s=dosed["first_s"],
                    result=dosed["result"])
    if glass:
        data["glass"] = glass
    if status:
        data["status"] = status
    data["ts"] = time.time() if now is None else now
    return json.dumps(data, ensure_ascii=False, separators=(",", ":"))


def dose_finished(drink_id, status, duration_s, failed=None, now=None):
    """status: ok (everything dosed), partial (some ingredients failed), failed, aborted."""
    if status not in STATUSES:
        raise ValueError("unknown dose status %r" % status)
    return json.dumps({
        "drink_id": int(drink_id),
        "status": status,
        "duration_s": round(float(duration_s), 2),
        "failed": [_text(f, 50) for f in (failed or [])],
        "ts": time.time() if now is None else now,
    })


# In the text of a dosing error: this bottle is already reported by event/bottles.
BOTTLE_TIMEOUT = "wurde nicht (vollständig) dosiert - Flasche leer oder Ventil klemmt?"


def bottles_event(empty, missing, locked=()):
    """empty, locked: codes, missing: drink id -> names of its empty or locked ingredients (only drinks that miss one)."""
    return json.dumps({"empty": sorted(empty), "locked": sorted(locked), "drinks": {str(i): names for i, names in missing.items()}},
                      ensure_ascii=False, separators=(",", ":"))


def refilled_event(code, now=None):
    return json.dumps({"code": _text(code, 50), "ts": time.time() if now is None else now})


def glass_event(on, jump, ref=None):
    """jump: grams, 0 = a jump of the weight stops nothing. calibrated: the scale, on this machine"""
    return json.dumps({"check": bool(on), "jump": int(jump), "calibrated": bool(ref)}, separators=(",", ":"))


# Begins the entry in the list of errors. The chat learns it from event/service (StatsApp.fault_changed()).
OUT_OF_ORDER = "Außer Betrieb"


def service_event(state, fault=None):
    """state: one of SERVICE_STATES, or None as long as nobody has ever decided: then the display tells
    what it had stored itself (before there was this event).
    fault: {"reason", "by" (FAULT_BY), "ts"} while Hector is out of order. It is locked then, so a display
    that does not know this shows at least the lock."""
    data = {"state": state}
    if fault:
        data["fault"] = fault
    return json.dumps(data, ensure_ascii=False, separators=(",", ":"))


def fault_order(reason, by):
    return json.dumps({"reason": _text(reason), "by": by}, ensure_ascii=False)


def clean_fault(data, now=None):
    """The fault in an order or an event as a new dict, None if it is none."""
    if not isinstance(data, dict) or data.get("by") not in FAULT_BY:
        return None
    ts = data.get("ts") if now is None else now
    if isinstance(ts, bool) or not isinstance(ts, (int, float)):
        return None
    return {"reason": " ".join(_text(data.get("reason") or "").split()), "by": data["by"], "ts": int(ts)}


def chat_text_event(text, seconds):
    """One line for the idle screen, shown for so many seconds at most. No text: an empty payload,
    which also takes the retained one away."""
    return json.dumps({"text": _text(text, 100), "s": int(seconds)}, ensure_ascii=False, separators=(",", ":")) if text else ""


def notice_event(level, now):
    """The page "technical maintenance" with the support level 1, 2 or 3 chosen, 0 = none. The broker keeps it, and
    the display takes it away with an empty payload when somebody presses "Enter" there. id: which one that was."""
    return json.dumps({"id": int(now * 1000), "level": level}, separators=(",", ":"))


def clean_notice(data):
    """{"id", "level"} of an event, None if there is no such page."""
    if not isinstance(data, dict) or isinstance(data.get("id"), bool) or not isinstance(data.get("id"), int):
        return None
    return {"id": data["id"], "level": data.get("level") if data.get("level") in (1, 2, 3) else 0}


def facts_event(stats):
    """What the idle screen tells, from StatsStore.public_stats()."""
    top = stats["records"]["most_popular"]
    return json.dumps({"today": stats["recent"]["today"], "today_ml": round(stats["recent"]["today_ml"]),
                       "total": stats["totals"]["served"], "favorite": top and top["name"]},
                      ensure_ascii=False, separators=(",", ":"))


def stats_answer(stats, top=5, money=None):
    """What the display shows under settings, statistics, from StatsStore.public_stats().
    money: Inventory.money(), only for the team: neither the public page nor the shared copy has it."""
    recent, totals = stats["recent"], stats["totals"]
    best = stats["records"]["best_day"]
    return json.dumps({
        "today": recent["today"], "today_ml": round(recent["today_ml"]), "yesterday": recent["yesterday"],
        "last_hour": recent["last_hour"], "since_last_s": recent["since_last_s"],
        "total": totals["served"], "total_ml": round(totals["volume_ml"]), "alcoholic": totals["alcoholic"],
        "best_day": best and {"date": best["date"], "count": best["count"]},
        "drinks": [{"name": _text(d["name"], 100), "count": d["count"]} for d in stats["by_drink"][:top]],
        "ingredients": [{"name": _text(i["name"], 100), "ml": round(i["ml"])} for i in stats["by_ingredient"][:top]],
        "money": money,
    }, ensure_ascii=False, separators=(",", ":"))


def error_event(source, message, level="error", now=None):
    if level not in LEVELS:
        level = "error"
    return json.dumps({
        "source": _text(source, 50),
        "level": level,
        "message": _text(message),
        "ts": time.time() if now is None else now,
    })


def doom_event(seconds, now=None):
    return json.dumps({
        "seconds": max(0, int(seconds)),
        "ts": time.time() if now is None else now,
    })


def _storable(obj):
    """Text that survives UTF-8 and only finite numbers (JSON knows 1e999 and NaN)."""
    def clean(v):
        if isinstance(v, str):
            return v.encode("utf-8", "replace").decode("utf-8")
        if isinstance(v, float) and not math.isfinite(v):
            return None
        return [clean(i) for i in v] if isinstance(v, list) else v
    return {clean(k): clean(v) for k, v in obj.items()}


def parse(payload):
    """Decode an event payload; returns a dict or None for anything else."""
    try:
        if isinstance(payload, bytes):
            payload = payload.decode("utf-8", "replace")
        if len(payload) > 4096:
            return None
        # "\\ud800" is valid JSON but cannot be stored or sent as UTF-8 again
        data = json.loads(payload, object_hook=_storable)
    except (ValueError, RecursionError):
        return None
    return data if isinstance(data, dict) else None
