#!/usr/bin/env python3
# -*- coding: utf8 -*-
##
#   Inventory.py     What is in stock, what was used per day, what to buy for tomorrow, what it is worth
#
#   Part of the statistics service, on top of stats.db. The machine never waits for it: a drink is poured
#   whatever is written here. What leaves the bottles comes from ingredient_use (measured by the scale, also
#   for aborted drinks). Pumping by hand, cleaning and spilling are not measured, so count again now and then.
#
#   What people enter is a list of moves (table stock_moves), nothing is overwritten:
#     count   so much is there now, everything together, also what is open in the machine
#     buy     so much came in addition
#     price   only the price of a package, from now on
#   The stock is always worked out again from the last count. A move remembers the number of the last
#   ingredient_use before it (use_id): the order stays right when the clock of the Pi was wrong.
#
#   Worth: moving average. A purchase mixes its price with that of what is still there. What was used
#   before the first price counts with the first price. Without a price there is no number, never a guess.
#
#   Days: from 6 to 6 o'clock, so a night belongs to the evening before. Only the amounts of money for the
#   statistics count calendar days, like the drinks that stand next to them.
#

import csv
import html
import io
import math
import re
import threading
from datetime import datetime, timedelta, timezone

from Hector9000.utils.StatsStore import COUNTED

DAY_STARTS_H = 6
DAYS = 4                     # days in the table, today included
ESTIMATE_DAYS = 3            # tomorrow like the strongest of these, today included
DONATION_EUR = {1: 4, 0: 2}  # suggested for a drink with and without alcohol: DONATE in js/hector9000.js of the WebUI
KINDS = ("count", "buy", "price")
MAX_PACKS, MIN_PACK_ML, MAX_PACK_ML, MAX_CENTS = 1000, 10, 50000, 100000
MAX_MOVES = 5000             # nobody enters that many by hand

SCHEMA = """
CREATE TABLE IF NOT EXISTS stock_moves(
    id INTEGER PRIMARY KEY, ts REAL NOT NULL, code TEXT NOT NULL, kind TEXT NOT NULL,
    packs REAL, pack_ml INTEGER, cents INTEGER, ml INTEGER, use_id INTEGER NOT NULL,
    source TEXT, ref TEXT UNIQUE, undone INTEGER NOT NULL DEFAULT 0);
"""

ERRORS = {
    "code": "Diese Zutat kenne ich nicht.",
    "kind": "Unbekannte Eingabe.",
    "packs": "Die Anzahl der Packungen fehlt oder passt nicht (höchstens %d)." % MAX_PACKS,
    "size": "Die Packungsgröße fehlt oder passt nicht (10 ml bis 50 Liter).",
    "price": "Der Preis fehlt oder passt nicht (höchstens 1000 €).",
    "first": "Trag zuerst den Ist-Bestand ein, danach Nachkäufe.",
    "nothing": "Da gibt es nichts rückgängig zu machen.",
    "full": "Es sind zu viele Einträge gespeichert.",
}


def _berlin():
    """The congress is in Germany, whatever the clock of the Pi thinks where it is."""
    try:
        from zoneinfo import ZoneInfo
        return ZoneInfo("Europe/Berlin")
    except Exception:                 # no time zone data on this machine
        return timezone(timedelta(hours=1))


ZONE = _berlin()


def local(ts):
    return datetime.fromtimestamp(ts, ZONE)


def shop_day(ts):
    """The day from 6 to 6 o'clock as a date"""
    return (local(ts).replace(tzinfo=None) - timedelta(hours=DAY_STARTS_H)).date()


def _number(value, low, high):
    """A plain finite number in that range (also as text "2,5"), else None"""
    if isinstance(value, str):
        text = value.strip().replace(",", ".")
        value = float(text) if re.fullmatch(r"\d{1,7}(\.\d{1,4})?", text) else None
    ok = isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value) and low <= value <= high
    return value if ok else None


def replay(moves, uses):
    """What became of one ingredient. moves, uses: rows in the order of their ids.
    stock is None as long as nobody has counted."""
    stock = per_ml = last_price = first = pack_ml = None
    closing, spent, waiting = {}, {}, {}        # day -> ml in the evening; calendar day -> value; -> ml without a price
    short, queue = False, sorted(moves, key=lambda m: (m["use_id"], m["id"]))

    def price(value):
        nonlocal per_ml
        if per_ml is None:
            for day, ml in waiting.items():
                spent[day] = spent.get(day, 0) + ml * value
            waiting.clear()
        per_ml = value

    def apply(m):
        nonlocal stock, short, last_price, first, pack_ml
        pack_ml = m["pack_ml"] or pack_ml
        offered = (m["cents"], m["pack_ml"]) if m["cents"] is not None else None
        value = m["cents"] / m["pack_ml"] if offered else None
        if m["kind"] == "count":
            # the form offers the last price again: only another one is a new price, else the average stays
            if offered and (per_ml is None or offered != last_price):
                price(value)
            stock, short, first = m["ml"], False, first or m
        elif m["kind"] == "price":
            price(value)
        else:
            if offered:
                there = stock if stock and per_ml is not None else 0
                price((there * (per_ml or 0) + m["ml"] * value) / (there + m["ml"]))
            if stock is not None:
                stock += m["ml"]
        last_price = offered or last_price
        if stock is not None:
            closing[shop_day(m["ts"])] = stock

    for u in uses:
        while queue and queue[0]["use_id"] < u["id"]:
            apply(queue.pop(0))
        if stock is not None:
            short = short or u["ml"] > stock        # more came out than there could be: somebody has to count
            stock = max(0, stock - u["ml"])
            closing[shop_day(u["ts"])] = stock
        day, into = local(u["ts"]).date(), waiting if per_ml is None else spent
        into[day] = into.get(day, 0) + u["ml"] * (1 if per_ml is None else per_ml)
    for m in queue:
        apply(m)
    return {"stock": stock, "short": short, "per_ml": per_ml, "price": last_price, "pack_ml": pack_ml, "first": first,
            "closing": closing, "spent": spent, "unpriced_ml": sum(waiting.values())}


def closing_of(closing, day):
    """The stock in the evening of that day: that of the last day before it on which something happened"""
    before = [d for d in closing if d <= day]
    return closing[max(before)] if before else None


class Inventory:

    def __init__(self, store, names):
        """names() -> {code: name} of what is connected"""
        self.store, self.names = store, names
        self._lock = threading.Lock()
        self._cache = (None, None)
        with store.lock:
            store.con.executescript(SCHEMA)

    # --------------------------------------------------------------- write --
    def _known(self):
        """code -> name of everything that is connected, was used or was entered"""
        names = {r["code"]: r["name"] or r["code"] for r in self.store._all(
            "SELECT code, MAX(name) AS name FROM ingredient_use GROUP BY code")}
        for r in self.store._all("SELECT DISTINCT code FROM stock_moves"):
            names.setdefault(r["code"], r["code"])
        names.update(self.names())
        return names

    def stock(self, code):
        return self._replay(code)["stock"]

    def _replay(self, code):
        return replay(self.store._all("SELECT * FROM stock_moves WHERE code=? AND undone=0 ORDER BY id", (code,)),
                      self.store._all("SELECT id, ts, ml FROM ingredient_use WHERE code=? ORDER BY id", (code,)))

    def save(self, data, now, source="admin"):
        """data: code, kind, packs, pack_ml, price (euro per package). Size and price may be left out when they
        are known (count, buy). ref: the same one again is the same entry, sent twice. Never raises for bad data."""
        def no(reason):
            return {"ok": False, "reason": reason, "error": ERRORS[reason]}

        code, kind = data.get("code"), data.get("kind")
        names = self._known()
        if not isinstance(code, str) or code not in names:
            return no("code")
        if kind not in KINDS:
            return no("kind")
        ref = str(data["ref"])[:60] if data.get("ref") else None
        with self.store.tx() as con:              # one lock: no drink is booked between reading and writing
            before = self._replay(code)
            if ref and self.store._one("SELECT id FROM stock_moves WHERE ref=?", (ref,)):
                return self._saved(code, names, kind, before, before)
            given = {k: data.get(k) not in (None, "") for k in ("packs", "pack_ml", "price")}
            pack_ml = _number(data.get("pack_ml"), MIN_PACK_ML, MAX_PACK_ML) if given["pack_ml"] else before["pack_ml"]
            euro = _number(data.get("price"), 0, MAX_CENTS / 100) if given["price"] else None
            packs = _number(data.get("packs"), 0, MAX_PACKS) if kind != "price" else None
            if kind != "price" and (packs is None or kind == "buy" and packs == 0):
                return no("packs")
            if pack_ml is None:
                return no("size")
            if euro is None and (given["price"] or kind == "price"):
                return no("price")
            if kind == "buy" and before["stock"] is None:
                return no("first")
            if self.store._one("SELECT COUNT(*) AS n FROM stock_moves")["n"] >= MAX_MOVES:
                return no("full")
            last = self.store._one("SELECT COALESCE(MAX(id), 0) AS id FROM ingredient_use")["id"]
            pack_ml = round(pack_ml)
            con.execute(
                "INSERT INTO stock_moves(ts, code, kind, packs, pack_ml, cents, ml, use_id, source, ref) VALUES(?,?,?,?,?,?,?,?,?,?)",
                (now, code, kind, packs, pack_ml, None if euro is None else round(euro * 100),
                 None if packs is None else round(packs * pack_ml), last, source, ref))
            after = self._replay(code)
        self.store.changes["stock_moves"] += 1
        return self._saved(code, names, kind, before, after)

    @staticmethod
    def _saved(code, names, kind, before, after):
        return {"ok": True, "code": code, "name": names[code], "kind": kind, "before_ml": before["stock"], "stock_ml": after["stock"]}

    def undo(self, code, now, last_id=None):
        """Takes back the last entry of that ingredient. last_id: the entry somebody saw, against a double tap"""
        names = self._known()
        with self.store.tx() as con:
            row = self.store._one("SELECT * FROM stock_moves WHERE code=? AND undone=0 ORDER BY id DESC LIMIT 1", (code,)) \
                if isinstance(code, str) else None
            if not row or last_id is not None and last_id != row["id"]:
                return {"ok": False, "reason": "nothing", "error": ERRORS["nothing"]}
            before = self._replay(code)
            con.execute("UPDATE stock_moves SET undone=1 WHERE id=?", (row["id"],))
            after = self._replay(code)
        self.store.changes["stock_moves"] += 1
        return self._saved(code, names, row["kind"], before, after)

    # ---------------------------------------------------------------- read --
    def report(self, now):
        """The whole table, see docs/stats.md. Amounts in ml, money in cents."""
        with self._lock:
            key = (self.store.changes["stock_moves"], self.store.changes["doses"], tuple(sorted(self.names().items())), int(now // 60))
            if self._cache[0] != key:
                self._cache = (key, self._report(now))
            return self._cache[1]

    def _report(self, now):
        today, connected, names = shop_day(now), self.names(), self._known()
        days = [today - timedelta(days=i) for i in range(DAYS - 1, -1, -1)]
        uses, moves = {}, {}
        for u in self.store._all("SELECT id, ts, code, ml FROM ingredient_use ORDER BY id"):
            uses.setdefault(u["code"], []).append(u)
        for m in self.store._all("SELECT * FROM stock_moves WHERE undone=0 ORDER BY id"):
            moves.setdefault(m["code"], []).append(m)
        rows, spent, calendar_today, unpriced = [], {}, local(now).date(), []
        stock_cents = shopping_cents = 0
        for code in sorted(names, key=lambda c: (names[c].lower(), c)):
            r = replay(moves.get(code, []), uses.get(code, []))
            used = {}
            for u in uses.get(code, []):
                day = shop_day(u["ts"])
                used[day] = used.get(day, 0) + u["ml"]
            for day, cents in r["spent"].items():
                spent[day] = spent.get(day, 0) + cents
            if r["unpriced_ml"] or r["stock"] and r["per_ml"] is None:
                unpriced.append(names[code])
            if r["stock"] and r["per_ml"] is not None:
                stock_cents += r["stock"] * r["per_ml"]
            by_day = [used.get(d, 0) for d in days]
            if code not in connected and code not in moves and not any(by_day):
                continue                      # was there once
            estimate = max(by_day[-ESTIMATE_DAYS:])
            # until tomorrow evening: what today will still take, and tomorrow
            need = None if r["stock"] is None else max(0, 2 * estimate - by_day[-1] - r["stock"]) if code in connected else 0
            packs = math.ceil(need / r["pack_ml"]) if need is not None and r["pack_ml"] else None
            cents = packs * r["price"][0] * r["pack_ml"] / r["price"][1] if packs is not None and r["price"] else None
            shopping_cents += cents or 0
            last = moves[code][-1] if code in moves else None
            rows.append({
                "code": code, "name": names[code], "connected": code in connected,
                "start_ml": r["first"] and r["first"]["ml"], "start_ts": r["first"] and r["first"]["ts"],
                "stock_ml": r["stock"], "recount": r["short"], "pack_ml": r["pack_ml"],
                "cents": r["price"] and round(r["price"][0] * r["pack_ml"] / r["price"][1]),
                "value_cents": None if r["stock"] is None or r["per_ml"] is None else round(r["stock"] * r["per_ml"]),
                "used_ml": by_day, "evening_ml": [closing_of(r["closing"], d) for d in days[:-1]] + [r["stock"]],
                "estimate_ml": estimate, "need_ml": need, "buy_packs": packs, "buy_cents": None if cents is None else round(cents),
                "last": last and {"id": last["id"], "ts": last["ts"], "kind": last["kind"], "packs": last["packs"]}})
        return {
            "at": now, "days": [d.isoformat() for d in days], "tomorrow": (today + timedelta(days=1)).isoformat(),
            "rows": rows, "shopping_cents": round(shopping_cents),
            "money": dict(self._income(calendar_today), used_today_cents=round(spent.get(calendar_today, 0)),
                          used_cents=round(sum(spent.values())), stock_cents=round(stock_cents), unpriced=unpriced,
                          priced=any(m["cents"] is not None for ms in moves.values() for m in ms))}

    def _income(self, today):
        """Expected, not real: the suggested donation for every drink that was served"""
        midnight = datetime(today.year, today.month, today.day, tzinfo=ZONE).timestamp()
        out = {}
        for key, since in (("income_cents", None), ("income_today_cents", midnight)):
            counted = self.store._all("SELECT alcohol, COUNT(*) AS n FROM doses WHERE status IN (?, ?) AND ts >= ? GROUP BY alcohol",
                                      COUNTED + (since if since is not None else -1e12,))
            out[key] = sum(100 * DONATION_EUR[1 if r["alcohol"] else 0] * r["n"] for r in counted)
        return out

    def money(self, now):
        return self.report(now)["money"]

    def history(self, limit=30):
        names = self._known()
        return [dict(r, name=names.get(r["code"], r["code"])) for r in self.store._all(
            "SELECT id, ts, code, kind, packs, pack_ml, cents, ml, source, undone FROM stock_moves ORDER BY id DESC LIMIT ?", (int(limit),))]


# ------------------------------------------------------------------- texts --
def liters(ml):
    """2450 -> 2,45 and 12040 -> 12,0"""
    return "–" if ml is None else ("%.*f" % (2 if ml < 9995 else 1, ml / 1000.0)).replace(".", ",")


def euro(cents):
    return "–" if cents is None else ("%.2f" % (cents / 100.0)).replace(".", ",")


def size(ml):
    return "–" if not ml else ("%g" % (ml / 1000.0)).replace(".", ",") + " l"


def day_text(iso):
    return "%s.%s." % (iso[8:10], iso[5:7])


def _columns(title, heads, rows, widths):
    """A table in letters of one width, at most 33 of them: that fits on a phone."""
    def line(cells):
        # only names are cut off, never a number
        return "".join([str(cells[0])[:widths[0]].ljust(widths[0])] + [(" " + str(c)).rjust(w) for c, w in zip(cells[1:], widths[1:])]).rstrip()
    return "\n".join([title] + [line(h) for h in heads] + ["-" * sum(widths)] + [line(r) for r in rows])


def tables(report):
    """The table for the chat, in parts that are narrow enough for a phone: [text]"""
    rows, days = report["rows"], report["days"][-3:]
    dates, clock = [day_text(d) for d in days], local(report["at"]).strftime("%H:%M")
    out = [
        _columns("RESTBESTAND in Liter", [["Zutat"] + dates, ["", "abends", "abends", clock]],
                 [[r["name"]] + [liters(v) for v in r["evening_ml"][-3:]] for r in rows], (11, 7, 7, 7)),
        _columns("VERBRAUCH in Liter", [["Zutat"] + dates, ["", "", "", clock]],
                 [[r["name"]] + [liters(v) for v in r["used_ml"][-3:]] for r in rows], (11, 7, 7, 7))]
    buy = [r for r in rows if r["need_ml"]]
    if buy:
        shopping = _columns("EINKAUF für %s" % day_text(report["tomorrow"]), [["Zutat", "Menge", "Größe", "ca. €"]], [
            [r["name"], "%d x" % r["buy_packs"] if r["buy_packs"] is not None else liters(r["need_ml"]) + "l", size(r["pack_ml"]),
             euro(r["buy_cents"])] for r in buy], (11, 6, 7, 8))
        out.append(shopping + "\nZusammen ca. %s €" % euro(report["shopping_cents"]) if report["shopping_cents"] else shopping)
    entered = [r for r in rows if r["start_ts"] is not None or r["cents"] is not None]
    if entered:
        out.append(_columns("ANFANG in Liter, PREISE", [["Zutat", "ab", "Liter", "Packg.", "€"]], [
            [r["name"], local(r["start_ts"]).strftime("%d.%m") if r["start_ts"] is not None else "–", liters(r["start_ml"]),
             size(r["pack_ml"]).replace(" ", ""), euro(r["cents"])] for r in entered], (9, 6, 6, 6, 6)))
    return out


def notes(report):
    rows = [r for r in report["rows"] if r["connected"]]
    lines = []
    for title, names in (("Bestand fehlt noch", [r["name"] for r in rows if r["stock_ml"] is None]),
                         ("Preis fehlt noch", [r["name"] for r in rows if r["cents"] is None]),
                         ("Bitte nachzählen (mehr verbraucht als da war)", [r["name"] for r in rows if r["recount"]])):
        if names:
            lines.append("%s: %s" % (title, ", ".join(names)))
    if rows and all(r["need_ml"] == 0 for r in rows) and any(r["estimate_ml"] for r in rows):
        lines.append("Es reicht voraussichtlich bis morgen Abend, kein Einkauf nötig.")
    if not report["rows"]:
        lines.append("Ich kenne noch keine Zutaten.")
    lines.append("Tage gehen von 6 bis 6 Uhr. Einkauf: morgen wie der stärkste der letzten drei Tage.")
    return lines


def chat_message(report):
    """(text, html) of !einkauf"""
    title = "Bestand und Einkauf, Stand %s Uhr" % local(report["at"]).strftime("%d.%m.%Y, %H:%M")
    parts, more = tables(report), notes(report)
    text = "\n\n".join([title] + parts + ["\n".join(more)])
    markup = "<p><strong>%s</strong></p>%s<p>%s</p>" % (
        html.escape(title), "".join("<pre><code>%s</code></pre>" % html.escape(p) for p in parts), "<br>".join(html.escape(m) for m in more))
    return text, markup


_NUM = r"\d{1,6}(?:[.,]\d{1,3})?"
_PRICE = r"(?:\s+(?:(?:zu|für|je|à|a)\s+)?(?P<price>" + _NUM + r")\s*(?:€|euro?)?)"
_SIZE = r"(?P<size>" + _NUM + r")\s*(?P<unit>ml|l|liter)?"
_AMOUNT = re.compile(r"(?P<name>.+?)\s+(?P<packs>" + _NUM + r")(?:\s*(?:x|×|\*|mal)\s*" + _SIZE + ")?" + _PRICE + "?", re.IGNORECASE)
_ONLY_PRICE = re.compile(r"(?P<name>.+?)(?:\s+" + _SIZE + ")?" + _PRICE, re.IGNORECASE)


def parse_entry(kind, said):
    """What stands behind !bestand, !nachkauf and !preis: (name, data for save()) or None.
    "Rum 6 x 0,7 11,49", "Rum 6 x 700 ml zu 11,49 €", "Rum 6" (size as before)."""
    found = (_ONLY_PRICE if kind == "price" else _AMOUNT).fullmatch(said.strip())
    if not found:
        return None
    part = found.groupdict()
    data = {"kind": kind, "price": part["price"]}
    if kind != "price":
        data["packs"] = part["packs"]
    if part["size"]:
        amount, unit = float(part["size"].replace(",", ".")), (part["unit"] or "").lower()
        data["pack_ml"] = amount if unit == "ml" or not unit and amount > 20 else amount * 1000
    return part["name"], data


def to_csv(report, cell):
    """The whole table for a spreadsheet (semicolons and BOM: Excel and Numbers open it directly)"""
    out, stamp = io.StringIO(), local(report["at"]).strftime("%d.%m.%Y %H:%M")
    w = csv.writer(out, delimiter=";")
    w.writerow(["Zutat", "Anfang am", "Anfang (l)", "Packung (l)", "Preis je Packung (€)"]
               + ["Verbrauch %s (l)" % day_text(d) for d in report["days"]]
               + ["Rest %s abends (l)" % day_text(d) for d in report["days"][:-1]]
               + ["Restbestand %s (l)" % stamp, "Warenwert (€)", "Einkauf für %s (Packungen)" % day_text(report["tomorrow"]), "Einkauf ca. (€)"])

    def number(value, by, digits):
        return "" if value is None else ("%.*f" % (digits, value / by)).replace(".", ",")

    for r in report["rows"]:
        w.writerow([cell(r["name"]), local(r["start_ts"]).strftime("%d.%m.%Y %H:%M") if r["start_ts"] is not None else "",
                    number(r["start_ml"], 1000.0, 3), number(r["pack_ml"], 1000.0, 3), number(r["cents"], 100.0, 2)]
                   + [number(v, 1000.0, 3) for v in r["used_ml"] + r["evening_ml"]]
                   + [number(r["value_cents"], 100.0, 2), "" if r["buy_packs"] is None else r["buy_packs"], number(r["buy_cents"], 100.0, 2)])
    return "\ufeff" + out.getvalue()
