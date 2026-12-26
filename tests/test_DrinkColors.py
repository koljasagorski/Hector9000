"""Every drink has a colour for the LED strip, and it reaches the UI."""
import json

import webcolors

from Hector9000.conf import drinks
from Hector9000.HectorController import HectorController


def test_every_drink_has_its_own_strong_colour():
    colors = [drinks.color_of(d) for d in {d["name"]: d for d in drinks.drink_list}.values()]
    assert all(colors) and len(set(colors)) == len(colors)
    for c in colors:
        assert max(webcolors.hex_to_rgb(c)) >= 200, c


def test_names_work_and_nonsense_does_not_break_a_drink():
    assert drinks.color_of({"color": "orange"}) == "#ffa500"
    assert drinks.color_of({}) is None and drinks.color_of({"color": "beerish"}) is None
    assert drinks.color_of({"color": "#12"}) is None


def test_the_ui_gets_the_colour():
    listed = json.loads(HectorController.available_drinks_as_JSON(None))["drinks"]
    assert [d["color"] for d in listed] == [drinks.color_of(d) for d in drinks.available_drinks]
