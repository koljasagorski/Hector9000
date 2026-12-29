# drinks_more_recipes.py
#
# "color" (optional) is what the LED strip shows for the drink: "#RRGGBB" or a CSS colour name.
# Strong colours look best, a strip cannot show brown or grey.
#
# A name may stand here more than once, best recipe first: the first one whose ingredients are all
# connected (table Servos in h9k.db) is on the menu. So a substitute goes away by itself when the
# real ingredient is back.
#
# Every recipe starts from 200 ml together, for a 400 ml cup: the proportions of the published recipe (without
# ice), then 10 % less alcohol, and the rest in its own proportions fills it up.
#   Kyjiw Mule, Tequila Sunrise, Monkey Gland, Margarita: IBA
#   Gin & Tonic 1:3, Screwdriver and Horny Bull 2:5, Tschunk 4 cl rum to 20 cl mate, Gin and Sin: Difford's,
#   Virgin Sunrise 180:15, Shirley Temple 5:1
#   Caipirinha (no cachaca, lime and sugar here), Raspberry Zero and Pi: the first recipe of this machine
# Margarita, Gin and Sin and Monkey Gland are short drinks: their proportions would give 77 to 106 ml of
# spirit in 200 ml. They keep the 18, 32 and 27 ml of the long version, sour and grenadine as in the
# published recipe, orange juice fills it up.
# From these 200 ml: another 10 % less alcohol in Gin & Tonic, Screwdriver, Tequila Sunrise, Tschunk,
# Caipirinha and Horny Bull, then 15 % less orange juice, ginger ale (or beer) and mate in every drink.
# Nothing makes up for it, so a drink has 172 to 196 ml.
#
# The last six (Vodka Mate to Sunny Tonic) are there for the day a bottle is empty: none of them needs
# grenadine, and orange juice only as one of several choices, because most of the others need these two.
# Three of them are without alcohol. A bottle that is empty or locked crosses out the drinks whose recipe has it,
# no other recipe is taken then: so not all of the three may have the same juice. New drinks go to the end of the list, the numbers of the others stay.
#   Vodka Mate: like Tschunk; Gin Buck, TNT (tequila and tonic): Difford's, longer and weaker; the three without alcohol
#   and everything with pineapple or orange juice instead of lime are estimated.
import webcolors

from Hector9000.conf import database as DB
drink_list = [
    {
        "name": "Kyjiw Mule",
        "color": "#80FF20",
        "recipe": [
            ("ingr", "vodka", 46),
            ("ingr", "lime", 12),
            ("ingr", "gibe", 121)
        ]
    }, {
        "name": "Kyjiw Mule",            # without ginger beer and lime
        "color": "#80FF20",
        "recipe": [
            ("ingr", "vodka", 46),
            ("ingr", "lemon", 12),
            ("ingr", "gga", 121)
        ]
    }, {
        "name": "Kyjiw Mule",            # without anything sour: pineapple instead, more of it
        "color": "#80FF20",
        "recipe": [
            ("ingr", "vodka", 46),
            ("ingr", "pine", 35),
            ("ingr", "gga", 101)
        ]
    }, {
        "name": "Gin & Tonic",
        "color": "#60A0FF",
        "recipe": [
            ("ingr", "gin", 41),
            ("ingr", "tonic", 155),
        ]
    }, {
        "name": "Screwdriver",
        "color": "#FF7000",
        "recipe": [
            ("ingr", "vodka", 46),
            ("ingr", "oj", 127),
            ("stir", True),
        ]
    }, {
        "name": "Virgin Sunrise",
        "color": "#FF5010",
        "recipe": [
            ("ingr", "oj", 157),
            ("ingr", "gren", 15),
            ("umb", True),
        ]
    }, {
        "name": "Tequila Sunrise",
        "color": "#FF2000",
        "recipe": [
            ("ping", True),
            ("ingr", "tequila", 49),
            ("ping", True),
            ("ingr", "oj", 106),
            ("shake", True),
            ("ingr", "gren", 21),
            ("umb", True),
        ]
    },
    {
        "name": "Tschunk",
        "color": "#FF9000",
        "recipe": [
            ("ingr", "rum", 27),
            ("ingr", "mate", 145)
        ]
    }, {
        "name": "Caipirinha",
        "color": "#20FF20",
        "recipe": [
            ("ingr", "rum", 41),
            ("ingr", "gga", 132)
        ]
    }, {
        "name": "Gin and Sin",
        "color": "#FF2050",
        "recipe": [
            ("ingr", "gin", 32),
            ("ingr", "lime", 27),
            ("ingr", "gren", 14),
            ("ingr", "oj", 108)
        ]
    }, {
        "name": "Gin and Sin",          # without lime
        "color": "#FF2050",
        "recipe": [
            ("ingr", "gin", 32),
            ("ingr", "lemon", 27),
            ("ingr", "gren", 14),
            ("ingr", "oj", 108)
        ]
    }, {
        "name": "Gin and Sin",          # without lime and lemon
        "color": "#FF2050",
        "recipe": [
            ("ingr", "gin", 32),
            ("ingr", "pine", 55),
            ("ingr", "gren", 14),
            ("ingr", "oj", 84)
        ]
    }, {
        "name": "Horny Bull",
        "color": "#FFD800",
        "recipe": [
            ("ingr", "tequila", 46),
            ("ingr", "oj", 127)
        ]
    }, {
        "name": "Monkey Gland",
        "color": "#FF5A46",
        "recipe": [
            ("ingr", "gin", 27),
            ("ingr", "oj", 122),
            ("ingr", "gren", 29)
        ]
    }, {
        "name": "Margarita",            # orange juice instead of triple sec
        "color": "#B0FF30",
        "recipe": [
            ("ingr", "tequila", 18),
            ("ingr", "lime", 35),
            ("ingr", "oj", 125)
        ]
    }, {
        "name": "Margarita",            # without lime
        "color": "#B0FF30",
        "recipe": [
            ("ingr", "tequila", 18),
            ("ingr", "lemon", 35),
            ("ingr", "oj", 125)
        ]
    }, {
        "name": "Margarita",            # without lime and lemon
        "color": "#B0FF30",
        "recipe": [
            ("ingr", "tequila", 18),
            ("ingr", "pine", 60),
            ("ingr", "oj", 104)
        ]
    }, {
        "name": "Shirley Temple",
        "color": "#FF1080",
        "recipe": [
            ("ingr", "gga", 142),
            ("ingr", "gren", 33)
        ]
    }, {
        "name": "Raspberry Zero",
        "color": "#FF0060",
        "recipe": [
            ("ingr", "oj", 113),
            ("ingr", "pine", 50),
            ("ingr", "gren", 17)
        ]
    }, {
        "name": "Raspberry Zero",       # without pineapple juice
        "color": "#FF0060",
        "recipe": [
            ("ingr", "oj", 139),
            ("ingr", "lemon", 20),
            ("ingr", "gren", 17)
        ]
    }, {
        "name": "Raspberry Pi",
        "color": "#E0004D",
        "recipe": [
            ("ingr", "oj", 100),
            ("ingr", "pine", 50),
            ("ingr", "gren", 17),
            ("ingr", "vodka", 15)
        ]
    }, {
        "name": "Raspberry Pi",         # without pineapple juice
        "color": "#E0004D",
        "recipe": [
            ("ingr", "oj", 126),
            ("ingr", "lemon", 20),
            ("ingr", "gren", 17),
            ("ingr", "vodka", 15)
        ]
    }, {
        "name": "Vodka Mate",
        "color": "#FFB400",
        "recipe": [
            ("ingr", "vodka", 30),
            ("ingr", "mate", 145)
        ]
    }, {
        "name": "Gin Buck",
        "color": "#00FFB0",
        "recipe": [
            ("ingr", "gin", 41),
            ("ingr", "lime", 14),
            ("ingr", "gga", 121)
        ]
    }, {
        "name": "Gin Buck",             # without lime
        "color": "#00FFB0",
        "recipe": [
            ("ingr", "gin", 41),
            ("ingr", "lemon", 14),
            ("ingr", "gga", 121)
        ]
    }, {
        "name": "Gin Buck",             # without lime and lemon
        "color": "#00FFB0",
        "recipe": [
            ("ingr", "gin", 41),
            ("ingr", "pine", 35),
            ("ingr", "gga", 100)
        ]
    }, {
        "name": "Gin Buck",             # without anything sour
        "color": "#00FFB0",
        "recipe": [
            ("ingr", "gin", 41),
            ("ingr", "gga", 135)
        ]
    }, {
        "name": "TNT",
        "color": "#0060FF",
        "recipe": [
            ("ingr", "tequila", 41),
            ("ingr", "lime", 8),
            ("ingr", "tonic", 147)
        ]
    }, {
        "name": "TNT",                  # without lime
        "color": "#0060FF",
        "recipe": [
            ("ingr", "tequila", 41),
            ("ingr", "lemon", 8),
            ("ingr", "tonic", 147)
        ]
    }, {
        "name": "TNT",                  # without lime and lemon
        "color": "#0060FF",
        "recipe": [
            ("ingr", "tequila", 41),
            ("ingr", "pine", 25),
            ("ingr", "tonic", 130)
        ]
    }, {
        "name": "TNT",                  # without anything sour
        "color": "#0060FF",
        "recipe": [
            ("ingr", "tequila", 41),
            ("ingr", "tonic", 155)
        ]
    }, {
        "name": "Virgin Mule",
        "color": "#A0FF80",
        "recipe": [
            ("ingr", "lime", 20),
            ("ingr", "gga", 155)
        ]
    }, {
        "name": "Virgin Mule",          # without lime
        "color": "#A0FF80",
        "recipe": [
            ("ingr", "lemon", 20),
            ("ingr", "gga", 155)
        ]
    }, {
        "name": "Virgin Mule",          # without lime and lemon
        "color": "#A0FF80",
        "recipe": [
            ("ingr", "pine", 60),
            ("ingr", "gga", 115)
        ]
    }, {
        "name": "Virgin Mule",          # without pineapple juice as well
        "color": "#A0FF80",
        "recipe": [
            ("ingr", "oj", 60),
            ("ingr", "gga", 115)
        ]
    }, {
        "name": "Virgin Tschunk",
        "color": "#FFE040",
        "recipe": [
            ("ingr", "lime", 15),
            ("ingr", "mate", 160)
        ]
    }, {
        "name": "Virgin Tschunk",       # without lime
        "color": "#FFE040",
        "recipe": [
            ("ingr", "lemon", 15),
            ("ingr", "mate", 160)
        ]
    }, {
        "name": "Virgin Tschunk",       # without lime and lemon
        "color": "#FFE040",
        "recipe": [
            ("ingr", "pine", 55),
            ("ingr", "mate", 120)
        ]
    }, {
        "name": "Virgin Tschunk",       # without pineapple juice as well
        "color": "#FFE040",
        "recipe": [
            ("ingr", "oj", 60),
            ("ingr", "mate", 115)
        ]
    }, {
        "name": "Sunny Tonic",
        "color": "#FFA030",
        "recipe": [
            ("ingr", "oj", 80),
            ("ingr", "tonic", 100)
        ]
    }, {
        "name": "Sunny Tonic",          # without orange juice
        "color": "#FFA030",
        "recipe": [
            ("ingr", "pine", 70),
            ("ingr", "tonic", 110)
        ]
    }
]

actions = {
    # code      text     is_automatic?
    "ingr": ("Add Ingredient", True),
    "ping": ("Ring Bell", True),
    "shake": ("Shake", False),
    "stir": ("Stir", False),
    "ice": ("Add Ice", False),
    "umb": ("Add Umbrella", False),
}


myDB = DB.Database()

available_ingredients = myDB.get_Servos_asList()     # index = position - 1, "" = nothing connected
ingredients = myDB.get_AllIngredientsAsDict()


def doable(drink, available):
    return False not in [ing in available for ing in [step[1]
                                                      for step in drink["recipe"] if step[0] == "ingr"]]


def color_of(drink):
    """LED colour of a drink as "#rrggbb", None if it has no (valid) one."""
    value = drink.get("color")
    try:
        if str(value).startswith("#"):
            return webcolors.normalize_hex(value)
        return webcolors.name_to_hex(value) if value else None
    except ValueError:
        return None


def alcoholic(drink):
    return True in [ingredients[step[1]][1]
                    for step in drink["recipe"] if step[0] == "ingr"]


def menu(available):
    """The drinks that can be made: one recipe per name, the first that is doable."""
    found = {}
    for drink in drink_list:
        if doable(drink, available):
            found.setdefault(drink["name"], drink)
    return list(found.values())


_recipes = menu(available_ingredients)      # as written above
available_drinks = list(_recipes)           # with the amounts set on the display

# Every name keeps its number, also when others leave the menu with their bottle: a display with an
# old list must not order another drink than the one it shows.
_numbers = {name: i for i, name in enumerate(dict.fromkeys(d["name"] for d in drink_list), 1)}


def set_positions(codes):
    """Other bottles are connected (index = position - 1). Call set_alcohol() after this."""
    available_ingredients[:] = codes
    _recipes[:] = menu(available_ingredients)
    available_drinks[:] = _recipes

ALCOHOL_ML = (5, 100)       # least and most of one spirit that can be set (recipes are for 400 ml)


def recipe_ml(name, code):
    """ml of an ingredient as written in the recipe, None if the drink is not on the menu or has none of it."""
    for drink in _recipes:
        if drink["name"] == name:
            for step in drink["recipe"]:
                if step[0] == "ingr" and step[1] == code:
                    return step[2]
    return None


def valid_alcohol(name, code, ml):
    """Only spirits can be changed, only where the recipe has them, only within ALCOHOL_ML."""
    return (type(ml) is int and ALCOHOL_ML[0] <= ml <= ALCOHOL_ML[1]
            and recipe_ml(name, code) is not None and bool(ingredients[code][1]))


def _filled(recipe, total):
    """The recipe with as much of everything without alcohol, in the same proportions, as makes `total` ml."""
    soft = {i: step[2] for i, step in enumerate(recipe) if step[0] == "ingr" and not ingredients[step[1]][1]}
    room = total - sum(step[2] for i, step in enumerate(recipe) if step[0] == "ingr" and i not in soft)
    if not soft or room < len(soft):
        return recipe
    ml = {i: max(1, round(old * room / sum(soft.values()))) for i, old in soft.items()}
    ml[max(soft, key=soft.get)] += room - sum(ml.values())      # what rounding has left over
    return [(step[0], step[1], ml[i]) if i in ml else step for i, step in enumerate(recipe)]


def set_alcohol(amounts):
    """Puts {drink name: {code: ml}} into the drinks on the menu. What is not valid (any more) is ignored.
    The glass stays as full as in the recipe: more or less of the other ingredients makes up for it."""
    def changed(drink):
        own = amounts.get(drink["name"])
        own = own if isinstance(own, dict) else {}
        recipe = [
            (step[0], step[1], own[step[1]]) if step[0] == "ingr" and step[1] in own
            and valid_alcohol(drink["name"], step[1], own[step[1]]) else step
            for step in drink["recipe"]]
        return dict(drink, recipe=_filled(recipe, sum(s[2] for s in drink["recipe"] if s[0] == "ingr")))
    for index, drink in enumerate(_recipes):        # every drink keeps its number
        available_drinks[index] = changed(drink)


# ------------------------------------------------ drinks made on the display --
# They are kept in the database (setting "own_drinks") and get numbers of their own that are never
# used again: a display with an old list must not order another drink than the one it shows.

OWN_FIRST = 1001            # far above the numbers of the drinks in the list above
OWN_MAX = 40                # so many of them
OWN_NAME = 24               # letters of a name, more do not fit on a button
OWN_INGREDIENTS = 6
OWN_ML = (5, 300)           # least of one ingredient, most of all together (for a 400 ml cup, like all recipes)
OWN_COLORS = ("#FF3070", "#30C0FF", "#FFB000", "#40FF60", "#B050FF", "#FF6020", "#20FFC0", "#F0FF30")

own_drinks = []             # {"id", "name", "color", "recipe"}, also those that miss a bottle right now


def own_name(value):
    """The name as it is kept, None if it cannot be one."""
    if not isinstance(value, str) or not value.replace(" ", "").isprintable():
        return None
    name = " ".join(value.split())
    return name if 0 < len(name) <= OWN_NAME else None


def own_recipe(items):
    """[{"code", "ml"}] as a recipe, None if this cannot be mixed: unknown, twice, too little or too much."""
    if not isinstance(items, list) or not 0 < len(items) <= OWN_INGREDIENTS:
        return None
    recipe = []
    for item in items:
        code, ml = (item.get("code"), item.get("ml")) if isinstance(item, dict) else (None, None)
        if not isinstance(code, str) or code not in ingredients or type(ml) is not int or ml < OWN_ML[0]:
            return None
        recipe.append(("ingr", code, ml))
    spirits = sum(ml for _, code, ml in recipe if ingredients[code][1])
    if len({code for _, code, _ in recipe}) < len(recipe) or spirits > ALCOHOL_ML[1] \
            or sum(ml for _, _, ml in recipe) > OWN_ML[1]:
        return None
    return recipe


def set_own(stored):
    """Takes the own drinks from the database. What is broken is left out."""
    found = {}
    for entry in stored if isinstance(stored, list) else []:
        entry = entry if isinstance(entry, dict) else {}
        number, name, recipe = entry.get("id"), own_name(entry.get("name")), own_recipe(entry.get("ingredients"))
        if type(number) is int and number >= OWN_FIRST and name and recipe:
            found[number] = {"id": number, "name": name, "recipe": recipe,
                             "color": OWN_COLORS[number % len(OWN_COLORS)]}
    own_drinks[:] = found.values()


def name_taken(name, number=None):
    """Is there another drink with this name? Amounts and statistics know the drinks by their names."""
    others = [d["name"] for d in drink_list] + [d["name"] for d in own_drinks if d["id"] != number]
    return name.casefold() in (other.casefold() for other in others)


hidden = set()              # hidden_key() of the drinks that the team took off the menu


def hidden_key(drink):
    """Own drinks can get another name, the others may get another number with an update."""
    return drink["id"] if "id" in drink else drink["name"]


def possible():
    """(number, drink) of everything that can be made with the bottles, also what is hidden."""
    return [(_numbers.setdefault(drink["name"], len(_numbers) + 1), drink) for drink in available_drinks] + [
        (drink["id"], drink) for drink in own_drinks if doable(drink, available_ingredients)]


def on_menu():
    """(number, drink) of everything that can be ordered."""
    return [(number, drink) for number, drink in possible() if hidden_key(drink) not in hidden]


def by_number(number, among=None):
    for known, drink in on_menu() if among is None else among:
        if known == number:
            return drink
    raise ValueError("there is no drink number %s" % number)
