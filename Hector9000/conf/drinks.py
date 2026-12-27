# drinks_more_recipes.py
#
# "color" (optional) is what the LED strip shows for the drink: "#RRGGBB" or a CSS colour name.
# Strong colours look best, a strip cannot show brown or grey.
#
# A name may stand here more than once, best recipe first: the first one whose ingredients are all
# connected (table Servos in h9k.db) is on the menu. So a substitute goes away by itself when the
# real ingredient is back.
import webcolors

from Hector9000.conf import database as DB
drink_list = [
    {
        "name": "Extra Schuss Mate",
        "color": "#FFC000",
        "recipe": [("ingr", "mate", 50)]
    }, {
        "name": "Kiew Mule",
        "color": "#80FF20",
        "recipe": [
            ("ingr", "vodka", 60),
            ("ingr", "lime", 10),
            ("ingr", "gibe", 180)
        ]
    }, {
        "name": "Kiew Mule",            # without ginger beer and lime
        "color": "#80FF20",
        "recipe": [
            ("ingr", "vodka", 60),
            ("ingr", "lemon", 10),
            ("ingr", "gga", 180)
        ]
    }, {
        "name": "Gin & Tonic",
        "color": "#60A0FF",
        "recipe": [
            ("ingr", "gin", 40),
            ("ingr", "tonic", 120),
        ]
    }, {
        "name": "Screwdriver",
        "color": "#FF7000",
        "recipe": [
            ("ingr", "vodka", 40),
            ("ingr", "oj", 120),
            ("stir", True),
        ]
    }, {
        "name": "Virgin Sunrise",
        "color": "#FF5010",
        "recipe": [
            ("ingr", "oj", 140),
            ("ingr", "gren", 15),
            ("umb", True),
        ]
    }, {
        "name": "Tequila Sunrise",
        "color": "#FF2000",
        "recipe": [
            ("ping", True),
            ("ingr", "tequila", 50),
            ("ping", True),
            ("ingr", "oj", 150),
            ("shake", True),
            ("ingr", "gren", 15),
            ("umb", True),
        ]
    },
    {
        "name": "Tschunk",
        "color": "#FF9000",
        "recipe": [
            ("ingr", "rum", 20),
            ("ingr", "mate", 140)
        ]
    }, {
        "name": "Caipirinha",
        "color": "#20FF20",
        "recipe": [
            ("ingr", "rum", 40),
            ("ingr", "gga", 120)
        ]
    }, {
        "name": "Gin and Sin",
        "color": "#FF2050",
        "recipe": [
            ("ingr", "gin", 35),
            ("ingr", "lime", 20),
            ("ingr", "gren", 5),
            ("ingr", "oj", 40)
        ]
    }, {
        "name": "Gin and Sin",          # without lime
        "color": "#FF2050",
        "recipe": [
            ("ingr", "gin", 35),
            ("ingr", "lemon", 20),
            ("ingr", "gren", 5),
            ("ingr", "oj", 40)
        ]
    }, {
        "name": "Horny Bull",
        "color": "#FFD800",
        "recipe": [
            ("ingr", "tequila", 20),
            ("ingr", "oj", 120)
        ]
    }, {
        "name": "Monkey Gland",
        "color": "#FF5A46",
        "recipe": [
            ("ingr", "gin", 30),
            ("ingr", "oj", 40),
            ("ingr", "gren", 5)
        ]
    }, {
        "name": "Margarita",
        "color": "#B0FF30",
        "recipe": [
            ("ingr", "vodka", 20),
            ("ingr", "oj", 120)
        ]
    }, {
        "name": "Shirley Temple",
        "color": "#FF1080",
        "recipe": [
            ("ingr", "gga", 100),
            ("ingr", "gren", 5)
        ]
    }, {
        "name": "Raspberry Zero",
        "color": "#FF0060",
        "recipe": [
            ("ingr", "oj", 160),
            ("ingr", "pine", 60),
            ("ingr", "gren", 20)
        ]
    }, {
        "name": "Raspberry Zero",       # without pineapple juice
        "color": "#FF0060",
        "recipe": [
            ("ingr", "oj", 200),
            ("ingr", "lemon", 20),
            ("ingr", "gren", 20)
        ]
    }, {
        "name": "Raspberry Pi",
        "color": "#E0004D",
        "recipe": [
            ("ingr", "oj", 140),
            ("ingr", "pine", 60),
            ("ingr", "gren", 20),
            ("ingr", "vodka", 20)
        ]
    }, {
        "name": "Raspberry Pi",         # without pineapple juice
        "color": "#E0004D",
        "recipe": [
            ("ingr", "oj", 180),
            ("ingr", "lemon", 20),
            ("ingr", "gren", 20),
            ("ingr", "vodka", 20)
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


def set_alcohol(amounts):
    """Puts {drink name: {code: ml}} into the drinks on the menu. What is not valid (any more) is ignored."""
    def changed(drink):
        own = amounts.get(drink["name"])
        own = own if isinstance(own, dict) else {}
        return dict(drink, recipe=[
            (step[0], step[1], own[step[1]]) if step[0] == "ingr" and step[1] in own
            and valid_alcohol(drink["name"], step[1], own[step[1]]) else step
            for step in drink["recipe"]])
    for index, drink in enumerate(_recipes):        # every drink keeps its number
        available_drinks[index] = changed(drink)
