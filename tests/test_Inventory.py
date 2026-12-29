import json
from datetime import datetime

import pytest

from Hector9000 import StatsServer as SS
from Hector9000.utils import Events
from Hector9000.utils import Inventory as I
from Hector9000.utils import MatrixBot as M
from Hector9000.utils.Notifier import Notifier
from Hector9000.utils.StatsRecorder import StatsRecorder
from Hector9000.utils.StatsStore import StatsStore

NAMES = {"rum": "Rum", "mate": "Mate", "oj": "Orange Juice"}


def at(day, hour=20, minute=0):
    return datetime(2026, 12, day, hour, minute, tzinfo=I.ZONE).timestamp()


def drink(store, ts, items, alcohol=True, status="ok"):
    dose = store.start_dose(ts, 1, "Tschunk", alcohol, 400, [
        {"code": c, "name": NAMES[c], "ml": ml, "alcohol": c == "rum"} for c, ml in items.items()])
    for step, (code, ml) in enumerate(items.items(), 1):
        store.add_pour(dose, ts + step, step, code, NAMES[code], "ok" if status == "ok" else status, ml=ml, target_ml=ml)
    store.finish_dose(dose, ts + 30, status)


@pytest.fixture
def store():
    return StatsStore(":memory:")


@pytest.fixture
def inv(store):
    return I.Inventory(store, lambda: dict(NAMES))


def enter(inv, code, kind, packs=None, pack_ml=None, price=None, ts=None, **more):
    answer = inv.save(dict(more, code=code, kind=kind, packs=packs, pack_ml=pack_ml, price=price), ts or at(27))
    assert answer["ok"], answer
    return answer


def row(inv, code, ts):
    return next(r for r in inv.report(ts)["rows"] if r["code"] == code)


def test_stock_goes_down_with_every_drink_and_up_with_purchases(store, inv):
    drink(store, at(27, 12), {"rum": 500})                     # before anybody counted
    assert enter(inv, "rum", "count", 4, 700, "12,99")["stock_ml"] == 2800
    drink(store, at(27, 21), {"rum": 40, "mate": 150})
    drink(store, at(27, 22), {"rum": 25}, status="aborted")     # what came out is gone as well
    answer = enter(inv, "rum", "buy", 6, 700, 11.49)
    assert (answer["before_ml"], answer["stock_ml"]) == (2735, 6935)
    assert enter(inv, "rum", "count", "2,5")["stock_ml"] == 1750          # counted again: size as before
    r = row(inv, "rum", at(27, 23))
    assert r["start_ml"] == 2800 and r["used_ml"][-1] == 565 and r["stock_ml"] == 1750 and not r["recount"]
    assert row(inv, "mate", at(27, 23))["stock_ml"] is None                 # nobody counted: no number


def test_order_survives_a_wrong_clock(store, inv):
    enter(inv, "rum", "count", 1, 700, ts=at(28))
    drink(store, at(20), {"rum": 100})             # the clock went back, but this came afterwards
    assert inv.stock("rum") == 600


def test_never_below_zero_and_says_so(store, inv):
    enter(inv, "rum", "count", 1, 100, 1)
    drink(store, at(27, 21), {"rum": 140})
    assert row(inv, "rum", at(27, 22))["stock_ml"] == 0 and row(inv, "rum", at(27, 22))["recount"]
    enter(inv, "rum", "buy", 1, ts=at(27, 23))
    assert inv.stock("rum") == 100


def test_worth_is_a_moving_average(store, inv):
    drink(store, at(27, 12), {"rum": 100})                                    # counts with the first price
    enter(inv, "rum", "count", 1, 1000, 10)
    drink(store, at(27, 21), {"rum": 500})
    enter(inv, "rum", "buy", 1, 500, 10)                                        # 5 € + 10 € for one litre
    money = inv.money(at(27, 22))
    assert (money["stock_cents"], money["used_cents"], money["used_today_cents"], money["unpriced"]) == (1500, 600, 600, [])
    drink(store, at(27, 23), {"rum": 100, "mate": 200})
    money = inv.money(at(28, 1))
    assert money["used_cents"] == 750 and money["stock_cents"] == 1350 and money["unpriced"] == ["Mate"]
    assert money["used_today_cents"] == 0                                      # calendar day, like "today" next to it
    enter(inv, "rum", "count", 1, 500, 10, ts=at(28, 2))                        # the last price again: average stays
    assert inv.money(at(28, 2))["stock_cents"] == 750
    enter(inv, "rum", "price", None, 500, 20, ts=at(28, 3))
    assert inv.money(at(28, 3))["stock_cents"] == 2000


def test_income_is_drinks_times_suggestion(store, inv):
    drink(store, at(27, 23), {"rum": 40})
    drink(store, at(28, 1), {"mate": 200}, alcohol=False)
    drink(store, at(28, 2), {"rum": 40}, status="aborted")
    money = inv.money(at(28, 3))
    assert (money["income_cents"], money["income_today_cents"]) == (600, 200) and not money["priced"]


def test_night_belongs_to_the_evening_before(store, inv):
    enter(inv, "rum", "count", 10, 1000, ts=at(27, 10))
    drink(store, at(27, 23), {"rum": 300})
    drink(store, at(28, 5, 50), {"rum": 200})
    drink(store, at(28, 6, 10), {"rum": 50})
    report = inv.report(at(28, 7))
    r = report["rows"][-1]
    assert report["days"] == ["2026-12-25", "2026-12-26", "2026-12-27", "2026-12-28"] and report["tomorrow"] == "2026-12-29"
    assert r["used_ml"] == [0, 0, 500, 50] and r["evening_ml"] == [None, None, 9500, 9450]
    assert inv.report(at(30, 7))["rows"][-1]["evening_ml"] == [9500, 9450, 9450, 9450]


def test_shopping_list_covers_the_rest_of_today_and_tomorrow(store, inv):
    enter(inv, "rum", "count", 3, 700, 10, ts=at(26, 10))
    drink(store, at(27, 21), {"rum": 1000})
    drink(store, at(28, 21), {"rum": 400})
    r = row(inv, "rum", at(28, 22))                       # 700 there, 600 more today, 1000 tomorrow
    assert (r["stock_ml"], r["estimate_ml"], r["need_ml"], r["buy_packs"], r["buy_cents"]) == (700, 1000, 900, 2, 2000)
    enter(inv, "rum", "buy", 2, 700, 10, ts=at(28, 23))
    assert row(inv, "rum", at(28, 23))["buy_packs"] == 0
    assert row(inv, "mate", at(28, 23))["buy_packs"] is None


@pytest.mark.parametrize("data,reason", [
    ({"code": "gold"}, "code"), ({"code": None}, "code"), ({"code": ["rum"]}, "code"), ({"kind": "steal"}, "kind"), ({"packs": None}, "packs"),
    ({"packs": -1}, "packs"), ({"packs": "abc"}, "packs"), ({"packs": float("nan")}, "packs"), ({"packs": True}, "packs"), ({"packs": 1001}, "packs"),
    ({"pack_ml": None}, "size"), ({"pack_ml": 0}, "size"), ({"pack_ml": "0,7"}, "size"), ({"price": -1}, "price"),
    ({"price": "zwölf"}, "price"), ({"kind": "price", "price": None}, "price"), ({"kind": "buy"}, "first"), ({"kind": "buy", "packs": 0}, "packs")])
def test_bad_entries_change_nothing(inv, data, reason):
    answer = inv.save(dict({"code": "rum", "kind": "count", "packs": 1, "pack_ml": 700, "price": 1}, **data), at(27))
    assert answer == {"ok": False, "reason": reason, "error": I.ERRORS[reason]} and not inv.history()


def test_sent_twice_counts_once_and_undo(store, inv):
    enter(inv, "rum", "count", 1, 700)
    for _ in range(2):
        assert enter(inv, "rum", "buy", 1, ref="abc")["stock_ml"] == 1400
    seen = row(inv, "rum", at(27))["last"]["id"]
    assert inv.undo("rum", at(27), seen)["stock_ml"] == 700
    assert inv.undo("rum", at(27), seen)["reason"] == "nothing"             # double tap
    assert inv.undo("rum", at(27))["stock_ml"] is None and not inv.undo("rum", at(27))["ok"]


def test_survives_a_restart(tmp_path):
    path = str(tmp_path / "stats.db")
    first = StatsStore(path)
    enter(I.Inventory(first, lambda: NAMES), "rum", "count", 1, 700, 9)
    drink(first, at(27, 21), {"rum": 100})
    first.close()
    again = StatsStore(path)
    assert I.Inventory(again, lambda: NAMES).stock("rum") == 600


@pytest.mark.parametrize("kind,said,expected", [
    ("buy", "Rum 6 x 0,7 11,49", ("Rum", "6", 700, "11,49")), ("buy", "Orange Juice 6x1l zu 1,99€", ("Orange Juice", "6", 1000, "1,99")),
    ("count", "Rum 2,5 x 700 ml", ("Rum", "2,5", 700, None)), ("count", "43er Likör 2", ("43er Likör", "2", None, None)),
    ("price", "Rum 0,7 12,99", ("Rum", None, 700, "12,99")), ("price", "Rum 12,99 €", ("Rum", None, None, "12,99")),
    ("count", "Rum", None), ("count", "", None), ("buy", "Rum viele", None)])
def test_what_is_written_in_the_chat(kind, said, expected):
    found = I.parse_entry(kind, said)
    assert (found and (found[0], found[1].get("packs"), found[1].get("pack_ml"), found[1]["price"])) == expected


# ------------------------------------------------- service, chat, export --
class App:
    def __init__(self):
        self.now, self.published = at(28, 21), []
        store = StatsStore(":memory:")
        self.app = SS.StatsApp(store, StatsRecorder(store), Notifier([]), lambda t, p, r=False: self.published.append((t, p, r)),
                               "s3cret", health=lambda: {}, clock=lambda: self.now, bottle_names=lambda: dict(NAMES), env={})
        self.bot = M.MatrixBot(self.app, clock=lambda: self.now, sleep=lambda s: None, log=lambda t: None)
        self.bot._may_control = lambda sender, command="": sender == "@boss:x" or command not in M.MODERATED

    def mqtt(self, topic, data, retained=False):
        self.published.clear()
        self.app.on_mqtt(topic, json.dumps(data).encode(), self.now, retained)
        return [(t, json.loads(p)) for t, p, _ in self.published]

    def say(self, text, sender="@boss:x"):
        command, said = M.split(text)
        return self.bot.answer(command, sender, said)


@pytest.fixture
def machine():
    return App()


def test_display_asks_and_enters(machine):
    save = {"code": "rum", "kind": "count", "packs": 2, "pack_ml": 700, "price": 10, "ref": "r1"}
    [(topic, answer)] = machine.mqtt(Events.TOPIC_SAVE_INVENTORY, save)
    assert topic == "Hector9000/save_inventory/return" and answer["ok"] and answer["stock_ml"] == 1400 and answer["ref"] == "r1"
    assert machine.mqtt(Events.TOPIC_SAVE_INVENTORY, save, retained=True) == []
    assert machine.mqtt(Events.TOPIC_SAVE_INVENTORY, "nonsense")[0][1]["reason"] == "code"
    [(_, report)] = machine.mqtt(Events.TOPIC_GET_INVENTORY, "true")
    assert {r["code"] for r in report["rows"]} == set(NAMES)
    [(_, stats)] = machine.mqtt(Events.TOPIC_GET_STATS, "true")
    assert stats["money"]["stock_cents"] == 2000
    [(_, back)] = machine.mqtt(Events.TOPIC_SAVE_INVENTORY, {"undo": "rum"})
    assert back["ok"] and back["stock_ml"] is None


def test_statistics_go_on_if_the_inventory_breaks(machine):
    machine.app.inventory.report = lambda now: 1 / 0
    [(_, stats)] = machine.mqtt(Events.TOPIC_GET_STATS, "true")
    assert stats["money"] is None and stats["total"] == 0
    assert machine.mqtt(Events.TOPIC_GET_INVENTORY, "true")[0][1]["ok"] is False
    assert machine.app.overview()["inventory"] is None
    assert "Heute: 0 Drinks" in machine.say("!statistik")


def test_prices_are_not_public(machine):
    machine.app.action("stock", {"code": "rum", "kind": "count", "packs": 2, "pack_ml": 700, "price": 10})
    assert "cents" not in machine.app.route("GET", "/api/stats", {})[2].decode()
    assert machine.app.route("GET", "/api/admin/export?table=inventory", {})[0] == 401


def test_dashboard_enters_and_exports(machine):
    status, _, body = machine.app.action("stock", {"code": "rum", "kind": "buy", "packs": 2, "pack_ml": 700})
    assert status == 400 and "Ist-Bestand" in json.loads(body)["error"]
    assert machine.app.action("stock", {"code": "rum", "kind": "count", "packs": 2, "pack_ml": 700, "price": "12,99"})[0] == 200
    text = machine.app.export_csv("inventory")[2].decode("utf-8")
    assert "Restbestand 28.12.2026 21:00 (l)" in text and "Rum;28.12.2026 21:00;1,400;0,700;12,99" in text
    assert machine.app.overview()["stock_history"][0]["name"] == "Rum"


def test_chat_table_and_entries(machine):
    assert "nur Moderatoren" in machine.say("!bestand Rum 4 x 0,7 12,99", "@guest:x")
    assert machine.say("!bestand Rum 4 x 0,7 12,99") == "Rum: jetzt 2,80 l, 12,99 € je 0,7 l. Falsch? !rückgängig Rum"
    assert machine.say("!nachkauf rum 6 x 0,7 11,49").startswith("Rum: jetzt 7,00 l, 11,49 €")
    assert "gerechnet waren 7,00 l" in machine.say("!bestand Rum 9,5")
    assert machine.say("!rückgängig Rum") == "Rum: letzte Eingabe zurückgenommen, jetzt 7,00 l."
    assert "So geht es" in machine.say("!nachkauf Rum") and "zuerst den Ist-Bestand" in machine.say("!nachkauf Mate 3 x 0,5 1")
    drink(machine.app.store, machine.now, {"rum": 6000, "oj": 12340})
    text, markup = machine.say("!einkauf", "@guest:x")
    assert "Stand 28.12.2026, 21:00 Uhr" in text and "EINKAUF für 29.12." in text and "Bestand fehlt noch: Mate, Orange Juice" in text
    assert all(len(line) <= 34 for part in I.tables(machine.app.inventory.report(machine.now)) for line in part.splitlines())
    assert markup.count("<pre>") == 4 and "12,3" in text
    stats = machine.say("!statistik")
    assert "heute 4 €, insgesamt 4 €" in stats and "Ohne Preis, nicht mitgerechnet: Orange Juice" in stats
