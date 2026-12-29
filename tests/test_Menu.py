"""The menu follows the bottles: which recipe is taken when something is not connected."""
from Hector9000.conf import drinks

HERE = ["gren", "rum", "vodka", "gin", "tequila", "", "lemon", "tonic", "mate", "gga", "", "oj"]
BEFORE = ["gren", "rum", "vodka", "gin", "tequila", "gibe", "lime", "tonic", "mate", "gga", "pine", "oj"]


def codes(drink):
    return [s[1] for s in drink["recipe"] if s[0] == "ingr"]


def test_the_connected_bottles_are_the_default():
    assert drinks.available_ingredients == HERE and drinks.available_drinks == drinks.menu(HERE)


def test_all_twenty_drinks_can_be_made_from_what_is_there():
    menu = drinks.menu(HERE)
    assert len(menu) == 20 and len({d["name"] for d in menu}) == 20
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


def test_a_substitute_changes_the_alcohol_not_at_all_and_the_size_hardly():
    for old, new in zip(drinks.menu(BEFORE), drinks.menu(HERE)):
        assert drinks.alcoholic(old) == drinks.alcoholic(new) and old["color"] == new["color"]
        assert abs(size(old["recipe"]) - size(new["recipe"])) <= 5


def size(recipe):
    return sum(s[2] for s in recipe if s[0] == "ingr")


def test_every_drink_has_170_to_200_ml():
    assert {d["name"]: size(d["recipe"]) for d in drinks.drink_list if not 170 <= size(d["recipe"]) <= 200} == {}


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


def test_one_empty_bottle_leaves_enough_to_choose_from():
    """Empty or locked: the bottle stays connected, every drink whose recipe has it is crossed out."""
    for sour in ("lemon", "pine"):
        here = [sour if code == "lemon" else code for code in HERE]
        for empty in filter(None, here):
            left = [d for d in drinks.menu(here) if empty not in codes(d)]
            soft = [d["name"] for d in left if not drinks.alcoholic(d)]
            assert len(left) >= 10 and len(soft) >= 3, (sour, empty, len(left), soft)


def test_the_drinks_for_an_empty_bottle_need_neither_grenadine_nor_orange_juice():
    for sour in ("lemon", "pine"):
        left = {d["name"] for d in drinks.menu([sour if c == "lemon" else c for c in HERE if c not in ("gren", "oj")])}
        assert {"Vodka Mate", "Gin Buck", "TNT", "Virgin Mule", "Virgin Tschunk", "Sunny Tonic"} - left <= \
            ({"Sunny Tonic"} if sour == "lemon" else set())
