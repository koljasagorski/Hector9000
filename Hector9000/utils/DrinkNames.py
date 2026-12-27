#!/usr/bin/env python3
# -*- coding: utf8 -*-
##
#   DrinkNames.py     drinks that got a new name
#
#   What is stored on the machine (rows of the statistics, changed amounts of alcohol) keeps the old
#   name; everything that is shown or looked up uses the new one.
#

RENAMED = {"Moscow Mule": "Kyjiw Mule", "Kiew Mule": "Kyjiw Mule"}


def drink_name(name):
    return RENAMED.get(name, name)


def renamed(text):
    """The same for a message that contains the name of a drink."""
    text = text or ""
    for old, new in RENAMED.items():
        text = text.replace(old, new)
    return text


def by_new_name(stored):
    """The same for {drink name: value}. A value that is stored under the new name counts."""
    return dict({drink_name(name): value for name, value in stored.items()},
                **{name: value for name, value in stored.items() if name not in RENAMED})
