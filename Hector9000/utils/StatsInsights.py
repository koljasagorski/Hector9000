#!/usr/bin/env python3
# -*- coding: utf8 -*-
##
#   StatsInsights.py     What can be concluded from the recorded data
#
#   Pure functions: rows in, numbers out, no database and no clock. StatsStore.public_stats() feeds
#   them. Everything here is shown on the public page, so no personal data and no texts from errors.
#   A number that the data does not give is None, never 0 or a guess.
#
#   counters: kind -> {"n", "total", "peak", "first", "last"}, the permanent daily counters summed up
#

from collections import Counter

MILESTONES = [1, 10, 50] + [m * 10 ** e for e in range(2, 7) for m in (1, 2.5, 5)]
RECENT_POURS = 40            # per bottle, enough for a baseline and the last few
MIN_FLOW_ML = 5              # less than that says more about the scale than about the bottle
SLOW = 0.6                   # flow below this share of the usual one
FULL_ENOUGH_PCT = 30         # above this level a bottle that hardly runs is clogged, not empty


def median(values):
    ordered = sorted(values)
    if not ordered:
        return None
    mid = len(ordered) // 2
    return ordered[mid] if len(ordered) % 2 else (ordered[mid - 1] + ordered[mid]) / 2.0


def mean(values):
    return sum(values) / len(values) if values else None


def rounded(value, digits=1):
    return None if value is None else round(value, digits)


def ratio_pct(part, whole, digits=1):
    return round(100.0 * part / whole, digits) if whole else None


# -------------------------------------------------------------------- bottles --
def flow(pour):
    """ml per second while the ingredient was really running, or None if that cannot be said."""
    if pour["result"] != "ok" or not pour["duration_s"] or (pour["ml"] or 0) < MIN_FLOW_ML:
        return None
    seconds = pour["duration_s"] - (pour["first_s"] or 0)
    return pour["ml"] / seconds if seconds >= 0.3 else None


def bottle_hint(recent, refilled=None, level_pct=None):
    """None, "empty", "clogged" or "slow" (nearly empty or clogged). recent: newest pour first."""
    since = [p for p in recent if p["ts"] > (refilled or 0) and p["result"] in ("ok", "timeout")]
    if not since:
        return None
    full = level_pct is not None and level_pct > FULL_ENOUGH_PCT
    if since[0]["result"] == "timeout":
        return "clogged" if full else "empty"
    now = [f for f in map(flow, since[:3]) if f]
    usual = [f for f in map(flow, recent[3:]) if f]
    if len(now) == 3 and len(usual) >= 5 and median(now) < SLOW * median(usual):
        return "clogged" if full else "slow"
    return None


def bottle(code, totals, recent, level=None):
    """totals: rows (valve, result, n, ml, target_ml) of one ingredient, recent: its last pours, newest first."""
    level = level or {}
    n = Counter()
    for t in totals:
        n[t["result"]] += t["n"]
    good = [t for t in totals if t["result"] == "ok" and t["target_ml"]]
    ok, ml, target = (sum(t[k] for t in good) for k in ("measured", "ml", "target_ml"))
    flows = [f for f in map(flow, recent) if f]
    trend = None
    if len(flows) >= 10:
        trend = round(100.0 * median(flows[:5]) / median(flows[5:25]) - 100)
    return {
        "code": code, "name": recent[0]["name"] or code, "valve": recent[0]["valve"],
        "pours": sum(n.values()), "ml": sum(t["ml"] for t in totals),
        "flow_ml_s": rounded(median(flows[:10])), "flow_trend_pct": trend,
        "first_drop_s": rounded(median([p["first_s"] for p in recent if p["result"] == "ok" and p["first_s"] is not None])),
        "accuracy_pct": ratio_pct(ml, target), "avg_diff_ml": rounded((ml - target) / ok) if ok else None,
        "timeouts": n["timeout"], "last_ts": recent[0]["ts"],
        "hint": bottle_hint(recent, level.get("refilled"), level.get("remaining_pct"))}


def valves(totals):
    """Timeouts per position: a bottle can move, the valve stays."""
    out = {}
    for t in totals:
        if t["valve"] is None:
            continue
        v = out.setdefault(t["valve"], {"valve": t["valve"], "pours": 0, "timeouts": 0})
        v["pours"] += t["n"]
        v["timeouts"] += t["n"] if t["result"] == "timeout" else 0
    for v in out.values():
        v["timeout_pct"] = ratio_pct(v["timeouts"], v["pours"])
    return [out[k] for k in sorted(out)]


def consumption(per_day, days, levels, session_ml, session_h, names):
    """Per ingredient: ml on each of the given days and how long the bottle lasts.

    per_day: rows (day, code, n, ml); levels: code -> row of bottle_levels(); session_ml: code -> ml
    since the current round of drinks began, session_h hours ago."""
    used = {}
    for r in per_day:
        used.setdefault(r["code"], {})[r["day"]] = r
    busy_days = len({r["day"] for r in per_day})
    out = []
    for code, by_day in used.items():
        ml = sum(r["ml"] for r in by_day.values())
        uses = sum(r["n"] for r in by_day.values())
        level = levels.get(code) or {}
        left = level.get("remaining_ml")
        speed = session_ml.get(code, 0) / session_h if session_h and session_h >= 0.5 else 0
        out.append({
            "code": code, "name": names.get(code, code), "ml": round(ml),
            "by_day": [round(by_day[d]["ml"]) if d in by_day else 0 for d in days],
            "ml_per_active_day": round(ml / busy_days),
            "remaining_ml": left, "remaining_pct": level.get("remaining_pct"),
            "drinks_left": int(left / (ml / uses)) if left is not None and ml else None,
            "active_days_left": round(left / (ml / busy_days), 1) if left is not None and ml else None,
            "hours_left": round(left / speed, 1) if left is not None and speed else None})
    return sorted(out, key=lambda e: (-e["ml"], e["name"]))


# --------------------------------------------------------------------- drinks --
def drinks(rows, counters, rename):
    """Per drink: looked at, ordered, made, given up. rows: all doses, counters of the display."""
    out = {}

    def entry(name):
        return out.setdefault(name, {"opened": 0, "ordered": 0, "decide": 0.0, "made": 0, "aborted": 0, "all": 0,
                                     "durations": [], "waits": []})
    for action, key in (("open", "opened"), ("order", "ordered")):
        prefix = "ui:%s:" % action
        for kind, c in counters.items():
            if kind.startswith(prefix):
                e = entry(rename(kind[len(prefix):]))
                e[key] += c["n"]
                e["decide"] += c["total"] if action == "order" else 0
    for r in rows:
        if r["status"] == "running":
            continue
        e = entry(r["drink"])
        e["all"] += 1
        e["made"] += r["status"] in ("ok", "partial")
        e["aborted"] += r["status"] == "aborted"
        if r["status"] == "ok" and r["duration_s"]:
            e["durations"].append(r["duration_s"])
        if r["first_pour_s"] is not None:
            e["waits"].append(r["first_pour_s"])
    watched = any(kind.startswith("ui:") for kind in counters)      # an old interface reports nothing: unknown, not 0
    return sorted(({
        "name": name, "opened": e["opened"] if watched else None, "ordered": e["ordered"] if watched else None,
        "conversion_pct": min(100.0, ratio_pct(e["ordered"], e["opened"])) if e["opened"] else None,
        "decide_s": rounded(e["decide"] / e["ordered"]) if e["ordered"] and e["decide"] else None,
        "made": e["made"], "aborted": e["aborted"], "abort_pct": ratio_pct(e["aborted"], e["all"]),
        "avg_s": rounded(mean(e["durations"])), "first_pour_s": rounded(mean(e["waits"]))}
        for name, e in out.items()), key=lambda d: (-d["made"], -(d["opened"] or 0), d["name"]))


def aborts(rows, names):
    """Drinks that somebody stopped: when, and while which ingredient was running."""
    given_up = [r for r in rows if r["abort_s"] is not None]
    where = Counter(names.get(r["abort_code"], r["abort_code"]) for r in given_up)
    return {
        "by_hand": len(given_up),
        "interrupted": sum(1 for r in rows if r["status"] == "aborted" and r["abort_s"] is None),
        "avg_after_s": rounded(mean([r["abort_s"] for r in given_up])),
        # None: before the first or between two ingredients
        "while": [{"name": n, "count": c} for n, c in where.most_common(10)]}


def followers(served, gap_s, limit=12):
    """Which drink is ordered after which, inside one round of drinks."""
    pairs = Counter()
    for a, b in zip(served, served[1:]):
        if b["ts"] - a["ts"] <= gap_s:
            pairs[a["drink"], b["drink"]] += 1
    total = sum(pairs.values())
    return [{"from": a, "to": b, "count": n, "share": ratio_pct(n, total)} for (a, b), n in pairs.most_common(limit)]


def pauses(served, gap_s, now):
    """Time between two drinks (inside one round) and the longest time without any."""
    gaps = [(b["ts"] - a["ts"], a["ts"], b["ts"]) for a, b in zip(served, served[1:])]
    short = [g[0] for g in gaps if g[0] <= gap_s]
    dry = max(gaps + ([(now - served[-1]["ts"], served[-1]["ts"], None)] if served else []), default=None)
    return {"median_s": rounded(median(short), 0), "avg_s": rounded(mean(short), 0),
            "shortest_s": rounded(min(short), 0) if short else None,
            "longest_dry_s": dry and round(dry[0]), "longest_dry_from": dry and dry[1],
            "longest_dry_to": dry and dry[2]}          # None: it is still going on


def milestones(served, before=0, kept=()):
    """[{"n", "ts", "drink"}]. before: how many older drinks are no longer in the list, kept: what
    was known about those."""
    known = {m["n"]: m for m in kept}
    for n in map(int, MILESTONES):
        if before < n <= before + len(served) and n not in known:
            r = served[n - before - 1]
            known[n] = {"n": n, "ts": r["ts"], "drink": r["drink"]}
    return [known[n] for n in sorted(known)]


def next_milestone(count):
    return next((int(n) for n in MILESTONES if n > count), None)


def evenings(sessions, served, limit=12):
    """The last rounds of drinks (a pause of two hours ends one), newest first."""
    out, i = [], len(served)
    for s in reversed(sessions[-limit:]):
        i -= s["count"]
        names = Counter(r["drink"] for r in served[i:i + s["count"]])
        hours = max((s["end"] - s["start"]) / 3600.0, 1 / 60.0)
        out.append({"start": s["start"], "end": s["end"], "count": s["count"], "ml": s["ml"],
                    "per_hour": round(s["count"] / hours, 1) if s["count"] > 1 else None, "different": len(names),
                    "favourite": names.most_common(1)[0][0]})
    return out


def pouring(totals, rows):
    n = Counter()
    for t in totals:
        n[t["result"]] += t["n"]
    waits = [r["first_pour_s"] for r in rows if r["first_pour_s"] is not None]
    return {"count": sum(n.values()), "ml": sum(t["ml"] for t in totals), "results": dict(n),
            "first_pour_avg_s": rounded(mean(waits)), "first_pour_median_s": rounded(median(waits))}


# ------------------------------------------------------------ display, machine --
def display(counters):
    """How the touch screen is used, or None as long as the web UI has not reported anything."""
    def n(kind):
        return counters.get(kind, {}).get("n", 0)

    def avg(kind):
        c = counters.get(kind)
        return rounded(c["total"] / c["n"]) if c and c["n"] and c["total"] else None

    def choices(action):
        prefix = "ui:%s:" % action
        return {k[len(prefix):]: c["n"] for k, c in sorted(counters.items(), key=lambda i: -i[1]["n"]) if k.startswith(prefix)}
    seen = [c["first"] for k, c in counters.items() if k.startswith(("ui:", "ring:"))]
    if not seen:
        return None
    hours = [n("touch:%02d" % h) for h in range(24)]
    return {
        "since": min(seen), "sessions": n("ui:wake"), "avg_break_s": avg("ui:wake"), "touches": sum(hours),
        "by_hour": hours, "busiest_hour": hours.index(max(hours)) if any(hours) else None,
        "opened": n("ui:open"), "ordered": n("ui:order"), "closed": n("ui:back"),
        "conversion_pct": min(100.0, ratio_pct(n("ui:order"), n("ui:open"))) if n("ui:open") else None,
        "decide_avg_s": avg("ui:order"), "look_avg_s": avg("ui:back"), "aborts": n("ui:abort"),
        "pages": n("ui:page"), "languages": choices("lang"), "themes": choices("theme"), "led_modes": choices("led"),
        "calm": choices("calm"), "settings": n("ui:settings"), "wrong_passwords": n("ui:denied"), "starts": n("ui:start"),
        "bell_manual": n("ring:manual"), "bell_party": n("ring:party")}


def machine(counters, recent, recent_s, uncounted=()):
    """recent: the counters of the last recent_s seconds only (None: nothing was ever measured).
    uncounted: kinds that this machine cannot count, without a number they are unknown and not 0."""
    def get(source, kind, key="n", none=None):
        return source[kind][key] if kind in source else none
    up = get(recent, "up", "total")
    restarts = [c["n"] for k, c in counters.items() if k.startswith("restart:")]
    hottest = counters.get("temp")
    days = get(counters, "up", "days", 0)
    sd = get(counters, "sd", "total")
    moved = [get(counters, k, "total") for k in ("net_rx", "net_tx")]
    return {
        "uptime_pct": min(100.0, round(100.0 * up / recent_s, 1)) if up and recent_s and recent_s >= 3600 else None,
        "running_h": rounded(counters["up"]["total"] / 3600.0) if "up" in counters else None,
        "power_ons": get(counters, "event:power_on"),
        "power_problem_min": {k.split(":")[1]: c["n"] for k, c in counters.items() if k.startswith("power:")},
        "temp_peak_c": hottest and rounded(hottest["peak"]),
        "sd_written_gb": sd and round(sd / 1e9, 2), "sd_mb_per_day": round(sd / 1e6 / days) if sd and days else None,
        "net_gb": round(sum(m or 0 for m in moved) / 1e9, 2) if any(moved) else None,
        "updates": get(counters, "event:update", none=None if "event:update" in uncounted else 0),
        "service_restarts": None if "restart:" in uncounted and not restarts else sum(restarts)}
