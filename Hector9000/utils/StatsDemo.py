#!/usr/bin/env python3
# -*- coding: utf8 -*-
##
#   StatsDemo.py     Believable fake data for `StatsServer.py --demo` and the tests
#

import math
import random
from datetime import datetime, timedelta

# name, alcoholic, [(code, name, ml, alcohol)], popularity
DRINKS = [
    ("Kiew Mule", True, [("vodka", "Vodka", 60, True), ("lime", "Lime Juice", 10, False),
                           ("gibe", "Ginger Beer", 180, False)], 9),
    ("Gin & Tonic", True, [("gin", "Gin", 40, True), ("tonic", "Tonic Water", 120, False)], 8),
    ("Tschunk", True, [("rum", "Rum", 40, True), ("mate", "Club Mate", 120, False)], 10),
    ("Caipirinha", True, [("rum", "Rum", 40, True), ("gga", "Gomme/Limette", 120, False)], 5),
    ("Screwdriver", True, [("vodka", "Vodka", 40, True), ("oj", "Orange Juice", 120, False)], 6),
    ("Tequila Sunrise", True, [("tequila", "Tequila", 50, True), ("oj", "Orange Juice", 150, False),
                               ("gren", "Grenadine", 15, False)], 4),
    ("Margarita", True, [("tequila", "Tequila", 50, True), ("lime", "Lime Juice", 20, False)], 3),
    ("Extra Schuss Mate", False, [("mate", "Club Mate", 250, False)], 7),
    ("Virgin Sunrise", False, [("oj", "Orange Juice", 140, False), ("gren", "Grenadine", 15, False)], 3),
    ("Shirley Temple", False, [("gibe", "Ginger Beer", 150, False), ("gren", "Grenadine", 15, False)], 2),
    ("Raspberry Zero", False, [("mate", "Club Mate", 100, False), ("gren", "Grenadine", 20, False)], 1),
    ("Horny Bull", True, [("vodka", "Vodka", 50, True), ("mate", "Club Mate", 100, False)], 1),
]

# position and ml per second of each bottle; grenadine is thick
VALVES = {"gren": (1, 11), "vodka": (2, 21), "gin": (3, 20), "rum": (4, 20), "tequila": (5, 19), "mate": (6, 24),
          "oj": (7, 17), "tonic": (8, 25), "gibe": (9, 24), "lime": (10, 16), "gga": (11, 15)}


def seed_drink(store, rng, ts, name, alcohol, plan, status, late=False):
    """One drink with everything that is recorded about it: display, pours, amounts."""
    looked = ts - rng.uniform(4, 25)
    if rng.random() < 0.4:
        store.add_ui(looked - 3, "wake", seconds=round(rng.uniform(40, 1500), 1))
    for _ in range(rng.choice([0, 0, 1, 1, 2])):
        store.add_ui(looked - 2, "open", rng.choice(DRINKS)[0])
        store.add_ui(looked - 1, "back", seconds=round(rng.uniform(2, 12), 1))
    store.add_ui(looked, "open", name)
    store.add_ui(ts, "order", name, round(ts - looked, 1))
    dose_id = store.start_dose(ts, 1, name, alcohol, 400, [{"code": c, "name": n, "ml": ml, "alcohol": a} for c, n, ml, a in plan])
    stop = rng.randrange(len(plan)) if status == "aborted" else None
    t, first, failed, aborted = ts + rng.uniform(2.2, 3.4), None, [], None
    for step, (code, ing, ml, alc) in enumerate(plan, 1):
        first = first or round(t - ts, 1)
        valve, speed = VALVES[code]
        if late and code == "tequila":
            speed *= 0.45                                  # this bottle is nearly empty
        got, wait, result = round(ml * rng.gauss(1.02, 0.03)), rng.uniform(0.5, 1.3), "ok"
        if status == "failed" or status == "partial" and step == len(plan):
            got, wait, result = rng.choice([0, 0, 7]), None, "timeout"
            failed.append(code)
        elif stop == step - 1:
            got, result, aborted = round(got * rng.uniform(0.1, 0.8)), "aborted", code
        seconds = 30.0 if result == "timeout" else (wait or 0) + got / speed * rng.uniform(0.92, 1.08)
        t += seconds
        store.add_pour(dose_id, t, step, code, ing, result, alc, valve, ml, got, round(seconds, 1),
                       wait and round(wait, 1), first)
        if aborted:
            break
        t += 0.6
    if aborted:
        store.add_ui(t, "abort", name, round(t - ts, 1))
    store.finish_dose(dose_id, t + 2, status, round(t + 2 - ts, 1), failed, round(t - ts, 1) if aborted else None)
    return t + 2


def seed_demo(store, now, days=21, seed=42):
    rng = random.Random(seed)
    weights = [d[3] for d in DRINKS]
    today = datetime.fromtimestamp(now).replace(hour=0, minute=0, second=0, microsecond=0)
    doses = 0
    for back in range(days, -1, -1):
        day = today - timedelta(days=back)
        weekend = day.weekday() >= 4
        if rng.random() > (0.85 if weekend else 0.45):
            continue
        start = day.replace(hour=rng.choice([17, 18, 19, 20]))
        length_h = rng.uniform(3.5, 6.5)
        count = int(rng.uniform(25, 70) if weekend else rng.uniform(6, 28))
        stamps = sorted(start.timestamp() + 3600 * length_h * min(1.0, max(0.0, rng.gauss(0.55, 0.22)))
                        for _ in range(count))
        last = 0
        for ts in stamps:
            last = ts = max(ts, last + rng.uniform(60, 90))       # one glass at a time
            if ts > now - 60:
                continue
            name, alcohol, plan, _ = rng.choices(DRINKS, weights)[0]
            roll = rng.random()
            status = "ok" if roll < 0.93 else "partial" if roll < 0.97 else "failed" if roll < 0.99 else "aborted"
            end = seed_drink(store, rng, ts, name, alcohol, plan, status, late=ts > now - 2 * 86400)
            if status in ("partial", "failed"):
                store.add_error(end, "dosing",
                                "error", "%s: %s (%d ml) wurde nicht dosiert - Flasche leer, Ventil klemmt "
                                "oder Arm nicht in Position?" % (name, plan[-1][1], plan[-1][2]))
            doses += 1
        end = max(stamps[-1], last) + 600 if stamps else start.timestamp()
        if end < now:
            store.add_event(end, "clean", "")
            store.add_event(end + 400, "dry", "")
        begin = start.timestamp() - 600
        if begin > now:
            continue
        store.add_event(begin, "boot", "")
        store.add_event(begin, "power_on", "")
        store.add_ui(begin + 30, "start")
        for action, choices in (("lang", ["en", "en", "de"]), ("theme", ["pink", "teal", "lilac", "dark"]),
                                ("led", ["random", "theme", "idle"]), ("calm", ["on", "off"]), ("settings", [None]),
                                ("denied", [None]), ("page", [None]), ("page", [None])):
            if rng.random() < 0.6:
                store.add_ui(min(now, begin + rng.uniform(60, 3 * 3600)), action, rng.choice(choices))
        for _ in range(rng.randint(5, 30)):
            store.count_later(begin, "ring:party")
        if rng.random() < 0.5:
            store.count_later(begin, "ring:manual")
    for k in range(4):
        store.add_event(now - rng.uniform(3600, 14 * 86400), "doom", rng.randint(40, 600))
    store.add_error(now - 5 * 3600, "service", "error", "Dienst controller ist offline")
    store.add_error(now - 2 * 86400, "controller", "error",
                    "doseDrink: list index out of range")
    store.add_event(now - 3 * 86400, "reboot", "")
    store.add_event(now - 4 * 86400, "update", "backend 1111111 -> 2222222")
    store.count(now - 6 * 86400, "restart:hector-server")
    for minute in range(24 * 60, 0, -1):
        ts = now - minute * 60
        temp = 52 + 8 * math.sin(minute / 90.0) + rng.uniform(-1.5, 1.5)
        store.add_sample(ts, round(temp, 1), round(0.3 + abs(math.sin(minute / 40.0)), 2),
                         round(38 + rng.uniform(-2, 2), 1), 41.0, 0, 86400 * 3 + (24 * 60 - minute) * 60,
                         wifi_dbm=round(-58 + 5 * math.sin(minute / 200.0) + rng.uniform(-2, 2)),
                         net_rx=rng.randint(5000, 90000), net_tx=rng.randint(5000, 60000),
                         sd_bytes=rng.randint(100000, 900000), cpu_mhz=rng.choice([600, 600, 1200]),
                         core_v=rng.choice([1.2, 1.25]), mem_free_mb=rng.randint(480, 560),
                         problems=["undervoltage"] if minute in (400, 401, 900) else [])
    for code, capacity in (("vodka", 700), ("gin", 700), ("rum", 700), ("tequila", 700),
                           ("mate", 1000), ("oj", 1000), ("tonic", 1000), ("gibe", 700),
                           ("lime", 700), ("gren", 500), ("gga", 700)):
        used = store._all("SELECT ts, ml FROM ingredient_use WHERE code=? ORDER BY ts DESC", (code,))
        since, target = now, 0.95 * capacity if code == "tequila" else rng.uniform(0.1, 0.8) * capacity
        for r in used:                                     # full again at a moment that leaves a sensible rest
            target -= r["ml"]
            if target < 0:
                break
            since = r["ts"]
        store.refill_bottle(code, since - 1, capacity)
    store.flush()
    return doses
