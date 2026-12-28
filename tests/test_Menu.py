"""The menu follows the bottles: which recipe is taken when something is not connected."""
from Hector9000.conf import drinks

HERE = ["gren", "rum", "vodka", "gin", "tequila", "", "lemon", "tonic", "mate", "gga", "", "oj"]
BEFORE = ["gren", "rum", "vodka", "gin", "tequila", "gibe", "lime", "tonic", "mate", "gga", "pine", "oj"]


def codes(drink):
    return [s[1] for s in drink["recipe"] if s[0] == "ingr"]


def test_the_connected_bottles_are_the_default():
    assert drinks.available_ingredients == HERE and drinks.available_drinks == drinks.menu(HERE)


def test_all_fourteen_drinks_can_be_made_from_what_is_there():
    menu = drinks.menu(HERE)
    assert len(menu) == 14 and len({d["name"] for d in menu}) == 14
    assert all(code in HERE for d in menu for code in codes(d))
    by_name = {d["name"]: d for d in menu}
    assert codes(by_name["Kyjiw Mule"]) == ["vodka", "lemon", "gga"]
    assert codes(by_name["Raspberry Zero"]) == ["oj", "lemon", "gren"]


def test_the_real_recipes_come_back_with_their_bottles():
    menu = drinks.menu(BEFORE)
    assert [d["name"] for d in menu] == [d["name"] for d in drinks.menu(HERE)]     # same order, same ids
    assert not any("lemon" in codes(d) for d in menu)


def test_pineapple_juice_instead_of_lemon_juice_keeps_every_drink():
    now = drinks.menu(["pine" if code == "lemon" else code for code in HERE])
    assert [d["name"] for d in now] == [d["name"] for d in drinks.menu(HERE)]
    assert not any("lemon" in codes(d) for d in now)


def test_a_substitute_changes_neither_alcohol_nor_size():
    for old, new in zip(drinks.menu(BEFORE), drinks.menu(HERE)):
        assert drinks.alcoholic(old) == drinks.alcoholic(new) and old["color"] == new["color"]
        assert sum(s[2] for s in old["recipe"] if s[0] == "ingr") == sum(s[2] for s in new["recipe"] if s[0] == "ingr")


def size(recipe):
    return sum(s[2] for s in recipe if s[0] == "ingr")


def test_every_drink_fills_the_cup_to_220_ml():
    assert {d["name"]: size(d["recipe"]) for d in drinks.drink_list if size(d["recipe"]) != 220} == {}


def test_the_glass_stays_as_full_with_every_amount_of_alcohol():
    try:
        for ml in range(drinks.ALCOHOL_ML[0], drinks.ALCOHOL_ML[1] + 1):
            drinks.set_alcohol({d["name"]: {c: ml for c in codes(d)} for d in drinks.menu(HERE)})
            for before, now in zip(drinks.menu(HERE), drinks.available_drinks):
                assert size(now["recipe"]) == size(before["recipe"]) and min(s[2] for s in now["recipe"] if s[0] == "ingr") > 0
                assert all(s[2] == ml for s in now["recipe"] if s[0] == "ingr" and drinks.ingredients[s[1]][1])
    finally:
        drinks.set_alcohol({})
    assert [d["recipe"] for d in drinks.available_drinks] == [d["recipe"] for d in drinks.menu(HERE)]
