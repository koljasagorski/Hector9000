#!/usr/bin/env python3
# -*- coding: utf8 -*-
##
#   LEDAnimations.py      Hardware-free LED animation engine for the WS2812 strip
#
#   LEDEngine keeps the state (theme colours, ambient mode, current event)
#   and computes one frame (a list of (r, g, b) tuples) for any point in time.
#   LEDStripServer.py feeds it MQTT messages and writes frames to the strip,
#   so everything here can be tested without hardware.
#
#   Layout (see HectorConfig "ws2812"): the first `base` pixels sit under the
#   glass, the remaining pixels form the column (bottom -> top, unless
#   column_reversed is set).
#

import colorsys
import json
import math
import random

# 40C3 "Model Citizens" palette (styleguide, CC0)
CONGRESS = {
    "0": "#75B54B", "1": "#13AEA3", "2": "#999FCD", "3": "#B78FBF",
    "4": "#EB5D9D", "5": "#EB6F83", "6": "#F28931", "7": "#FAB93E",
    "8": "#7EAE83", "9": "#3B5831", "10": "#B69D93", "11": "#584744",
    "A": "#DFEED5", "B": "#031202",
}

# LED colours per WebUI theme: accent, secondary, highlight (no dark
# backgrounds - a nearly black colour is just "off" on an LED)
THEME_PALETTES = {
    "dark": ["0", "9", "A"],
    "light": ["0", "8", "A"],
    "pink": ["4", "A", "0"],
    "green": ["0", "9", "A"],
    "teal": ["1", "A", "8"],
    "autumn": ["6", "10", "7"],
    "yellow": ["7", "6", "A"],
    "lilac": ["2", "3", "A"],
}

# party: strong colours all around the colour wheel
PARTY = ["#FF0000", "#FF7000", "#FFD800", "#00FF00", "#00FFC8", "#0050FF", "#A000FF", "#FF0090"]

AMBIENT_MODES = ("theme", "random", "idle", "off")

MAX_PAYLOAD = 1024   # longer messages are ignored (anonymous broker)

# how long one-shot events stay before falling back to the ambient mode
EVENT_SECONDS = {
    "select": 60.0,
    "dosing": 300.0,     # ended by progress "end" / drinkfinish
    "finish": 20.0,      # party: the drink is ready
    "aborted": 4.0,      # solid red
    "alarm": 4.0,        # the joke cocktail of the WebUI, which shows its picture just as long
    "police": 4.0,       # the joke question of the WebUI in Pirate
    "clean": 900.0,      # no end message from the controller
    "valves": 8.0,
    "shutdown": 1e9,
}

FLASH_SECONDS = 0.8    # "LEDStrip/alarm" with "once": somebody taps on the locked display
CUP_SECONDS = 25.0     # the controller repeats the phase "cup" every 10 s; red ends without it


def hex_to_rgb(value):
    value = str(value).strip().lstrip("#")
    if len(value) != 6:
        raise ValueError("bad colour %r" % value)
    return tuple(int(value[i:i + 2], 16) for i in (0, 2, 4))


def palette_from_keys(keys):
    return [hex_to_rgb(CONGRESS[k]) for k in keys]


def scale(color, f):
    f = max(0.0, min(1.0, f))
    return tuple(int(round(c * f)) for c in color)


def mix(a, b, t):
    t = max(0.0, min(1.0, t))
    return tuple(int(round(a[i] + (b[i] - a[i]) * t)) for i in range(3))


def palette_at(palette, x):
    """Smoothly interpolate the palette as a loop, x in [0, 1)."""
    n = len(palette)
    pos = (x % 1.0) * n
    i = int(pos)
    return mix(palette[i % n], palette[(i + 1) % n], pos - i)


def _hash01(*parts):
    """Deterministic pseudo random number in [0, 1) without state."""
    h = 2166136261
    for p in parts:
        for ch in str(p):
            h = ((h ^ ord(ch)) * 16777619) & 0xFFFFFFFF
    return h / 4294967296.0


# ---------------------------------------------------------------- effects --
# Every effect: (t seconds, n pixels, palette) -> list of n colours.

def fx_wave(t, n, palette, speed=0.08):
    return [palette_at(palette, i / max(n, 1) * 0.6 + t * speed) for i in range(n)]


def fx_breathe(t, n, palette, period=6.0, low=0.15, high=1.0):
    level = low + (high - low) * (0.5 - 0.5 * math.cos(2 * math.pi * t / period))
    color = palette_at(palette, t / (period * len(palette)))
    return [scale(color, level)] * n


def fx_chase(t, n, palette, speed=8.0, tail=4):
    head = (t * speed) % n
    out = []
    for i in range(n):
        d = (head - i) % n
        level = max(0.0, 1.0 - d / tail) if d < tail else 0.0
        color = palette[int(t * speed / n) % len(palette)]
        out.append(scale(color, level))
    return out


def fx_sparkle(t, n, palette, rate=6.0):
    slot = int(t * rate)
    frac = t * rate - slot
    out = []
    for i in range(n):
        r = _hash01("s", i, slot)
        if r < 0.35:
            color = palette[int(_hash01("c", i, slot) * len(palette)) % len(palette)]
            out.append(scale(color, 1.0 - frac))
        else:
            out.append(scale(palette[0], 0.08))
    return out


def fx_palette_cycle(t, n, palette, speed=0.25):
    return [palette_at(palette, t * speed + i / max(n, 1)) for i in range(n)]


def fx_flash(t, n, palette, rate=2.5):
    """Alternating blocks. At most 2.5 changes per second: faster full-area flashing (3 per
    second and more) can trigger seizures in people with photosensitive epilepsy."""
    slot = int(t * rate)
    return [palette[(slot + i * 6 // max(n, 1)) % len(palette)] for i in range(n)]


def fx_alarm(t, n, rate=5.0):
    """Wild red blinking of all pixels. 5 changes per second are 2.5 flashes per pixel, below the
    limit of 3 (see fx_flash: seizures, and red is the worst colour). Neighbouring blocks take
    turns, so the strip never flashes as a whole; the size of the blocks changes every second."""
    slot = int(t * rate + 1e-6)
    size = (1, 3, 2, 4)[slot // int(rate) % 4]
    return [(255, 0, 0) if (slot + i // size) % 2 else (0, 0, 0) for i in range(n)]


def fx_police(t, n, rate=5.0):
    """Blue and white blocks take turns, as rarely as in fx_alarm and for the same reason."""
    slot = int(t * rate + 1e-6)
    size = max(2, n // 6)
    return [(0, 0, 255) if (slot + i // size) % 2 else (255, 255, 255) for i in range(n)]


def fx_scanner(t, n, palette, period=2.4):
    """One bright spot runs up and down and drags a tail."""
    pos = (1.0 - abs((t / period * 2) % 2 - 1.0)) * (n - 1)
    color = palette_at(palette, t * 0.3)
    return [scale(color, max(0.0, 1.0 - abs(i - pos) / max(3.0, n / 6.0)) ** 1.5) for i in range(n)]


def fx_comets(t, n, palette):
    """Three comets of different colours and speeds, one of them against the others."""
    out = [(0, 0, 0)] * n
    tail = max(4, n // 5)
    for k, speed in enumerate((0.55, 0.8, -0.65)):
        head = (t * speed * n + k * n / 3.0) % n
        for d in range(tail):
            i = int(head - d if speed > 0 else head + d) % n
            glow = scale(palette[k * 2 % len(palette)], (1.0 - d / tail) ** 2)
            out[i] = tuple(min(255, a + b) for a, b in zip(out[i], glow))
    return out


def fx_fire(t, n, palette):
    """Flames from the bottom to the top. Fire is red, whatever the palette says."""
    out = []
    for i in range(n):
        slot, frac = divmod(t * 5.0 - i * 0.35, 1.0)
        a, b = _hash01("f", i // 2, int(slot)), _hash01("f", i // 2, int(slot) + 1)
        heat = (a + (b - a) * frac) * (1.15 - 0.75 * i / max(n, 1))
        out.append((min(255, int(420 * heat)), min(255, int(170 * heat * heat)), int(20 * heat ** 3)))
    return out


def fx_rocket(t, n, palette, period=3.0):
    """A rocket climbs, bursts and fades."""
    shot, x = divmod(t, period)
    color = palette[int(shot) % len(palette)]
    if x < 1.2:
        pos = (x / 1.2) ** 1.5 * (n - 1)
        return [scale((255, 220, 160), max(0.0, 1.0 - (pos - i) / 5.0)) if i <= pos else (0, 0, 0) for i in range(n)]
    fade = 1.0 - (x - 1.2) / (period - 1.2)
    return [scale(color, fade * (0.35 + 0.65 * _hash01("r", i, int(shot)))) for i in range(n)]


RANDOM_EFFECTS = {
    "wave": fx_wave,
    "breathe": fx_breathe,
    "chase": fx_chase,
    "sparkle": fx_sparkle,
    "cycle": fx_palette_cycle,
}


PARTY_EFFECTS = {
    "wave": lambda t, n, p: fx_wave(t, n, p, speed=0.3),
    "chase": lambda t, n, p: fx_chase(t, n, p, speed=n * 0.9, tail=max(4, n // 4)),
    "sparkle": lambda t, n, p: fx_sparkle(t, n, p, rate=8.0),
    "cycle": lambda t, n, p: fx_palette_cycle(t, n, p, speed=0.4),
    "flash": fx_flash,
    "scanner": fx_scanner,
    "comets": fx_comets,
    "fire": fx_fire,
    "rocket": fx_rocket,
}

# these flicker, so the party never plays them faster than they are (see fx_flash)
FULL_SPEED = ("flash", "sparkle", "fire")

# without any blinking or flicker: colours only drift
CALM_EFFECTS = {
    "wave": lambda t, n, p: fx_wave(t, n, p, speed=0.05),
    "cycle": lambda t, n, p: fx_palette_cycle(t, n, p, speed=0.04),
}


class LEDEngine:

    def __init__(self, count=15, base=5, brightness=0.5, idle_after=300.0,
                 column_reversed=False, rng=None, now=0.0, party_after=0.0,
                 bell_seconds=None, bell_hours=2.0):
        self.count = int(count)
        self.base = max(0, min(int(base), self.count))
        self.brightness = max(0.0, min(1.0, float(brightness)))
        self.idle_after = float(idle_after)      # dim after this time without a touch, 0 = never
        self.party_after = float(party_after)    # random party after this time, 0 = never
        self.bell_seconds = sorted(float(s) for s in bell_seconds or ())  # [min, max], empty = never
        self.bell_hours = float(bell_hours)      # silent this long after the last touch
        self._bell_at = None
        self.calm = False                        # no blinking, no bell
        self.standby = False
        self.off = False                         # Hector is switched off: dark and silent, whatever the display says
        self.column_reversed = bool(column_reversed)
        self.rng = rng or random.Random()
        self.theme = "dark"
        self.palette = palette_from_keys(THEME_PALETTES["dark"])
        self.ambient = "theme"
        self.last_activity = now
        self.event = None          # dict(name, start, until, ...)
        self._cup_start = 0.0
        self._cup_until = -1.0     # "Is the cup in the right place?": red over the drink, which goes on below it
        self._flash_until = -1.0   # red until then, lies over everything but real work
        self.no_party = False      # this drink was aborted or failed: its "end" is no reason to celebrate
        self._random_until = -1.0
        self._random_fx = "wave"
        self._random_palette = self.palette
        self._party_until = -1.0
        self._party_fx = "wave"
        self._party_top = None     # another effect for the column, None = one for all pixels
        self._party_speed = 1.0
        self._party_mirrored = False
        self._party_palette = self.palette

    # ------------------------------------------------------------ input --
    def activity(self, now):
        self.last_activity = now
        self.standby = False

    def set_theme(self, payload, now):
        """payload: theme id ("pink") or JSON {"id": .., "colors": [hex, ..]}."""
        theme, colors = str(payload).strip(), None
        if theme.startswith("{"):
            data = json.loads(theme)
            if not isinstance(data, dict):
                raise ValueError("theme JSON must be an object")
            theme = str(data.get("id", ""))
            colors = data.get("colors")
            if colors is not None and not isinstance(colors, list):
                raise ValueError("colors must be a list")
        if colors:
            self.palette = [hex_to_rgb(c) for c in colors[:6]]
        elif theme in THEME_PALETTES:
            self.palette = palette_from_keys(THEME_PALETTES[theme])
        else:
            raise ValueError("unknown theme %r" % theme)
        self.theme = theme
        self.activity(now)

    def set_ambient(self, payload, now):
        mode = str(payload).strip().lower()
        if mode not in AMBIENT_MODES:
            raise ValueError("unknown ambient mode %r" % mode)
        self.ambient = mode
        self._random_until = -1.0
        self.activity(now)

    def start_event(self, name, now, **data):
        self.event = dict(name=name, start=now, until=now + EVENT_SECONDS[name], **data)
        self.activity(now)

    def clear_event(self, now):
        if self.event and self.event["name"] not in ("shutdown", "aborted"):
            self.event = None
        self.activity(now)

    def _event_color(self):
        """The colour of the drink stays from picking it to the party at the end."""
        return self.event.get("color") if self.event else None

    def handle(self, topic, payload, now):
        """Apply one MQTT message. Unknown or broken messages are ignored."""
        if isinstance(payload, bytes):
            payload = payload.decode("utf-8", "replace")
        payload = str(payload)
        if len(payload) > MAX_PAYLOAD:
            return
        t = topic.split("Hector9000/", 1)[-1]
        try:
            if t == "LEDStrip/theme":
                self.set_theme(payload, now)
            elif t == "LEDStrip/ambient":
                self.set_ambient(payload, now)
            elif t == "LEDStrip/activity":
                self.activity(now)
            elif t == "LEDStrip/select":
                # the UI sends the colour of the drink ("#RRGGBB"), older ones its id
                color = hex_to_rgb(payload) if payload.strip().startswith("#") else None
                self.start_event("select", now, color=color)
            elif t == "LEDStrip/calm":
                self.calm = payload.strip().lower() in ("1", "true", "on")
                self._random_until = self._party_until = -1.0
                self.activity(now)
            elif t == "LEDStrip/alarm":
                if payload.strip() == "once":
                    self._flash_until = now + FLASH_SECONDS
                    self.activity(now)
                elif not self.event or self.event["name"] in ("select", "finish"):   # never hides real work
                    self.start_event("alarm", now)
            elif t == "LEDStrip/police":
                if not self.event or self.event["name"] in ("select", "finish", "alarm"):   # never hides real work
                    self.start_event("police", now)
            elif t in ("LEDStrip/deselect", "LEDStrip/standart"):
                self.clear_event(now)
            elif t == "LEDStrip/standby":
                self.standby = True                             # until somebody touches it
                self.event = None
            elif t == "LEDStrip/dosedrink":
                parts = payload.split(",")
                color = None
                if len(parts) >= 3:
                    color = tuple(max(0, min(255, int(float(p)))) for p in parts[:3])
                self.no_party = False
                self.start_event("dosing", now, progress=0.0, color=color or self._event_color())
            elif t == "abort":
                self._cup_until = -1.0
                if self.event and self.event["name"] == "dosing":     # the UI repeats it: once is enough
                    self.no_party = True
                    self.start_event("aborted", now)
            elif t == "event/service":
                self.off = json.loads(payload).get("state") == "off"
            elif t == "event/step":
                step = json.loads(payload)
                if step.get("phase") == "cup":                  # repeated while the machine waits
                    if now > self._cup_until:
                        self._cup_start = now
                    self._cup_until = now + CUP_SECONDS
                    self.activity(now)
                else:
                    self._cup_until = -1.0
                if step.get("phase") == "arm_out":
                    self.no_party = False
                elif step.get("phase") == "aborted":
                    self.handle("Hector9000/abort", "", now)
                    self.no_party = True
                elif step.get("status") == "failed":
                    self.no_party = True
            elif t == "doseDrink/progress":
                if self.no_party:
                    if self.event and self.event["name"] == "dosing":
                        self.event = None
                    return
                if payload.strip().lower() == "end":
                    self.start_event("finish", now, color=self._event_color())
                    return
                progress = float(payload.split()[0]) / 100.0
                if not self.event or self.event["name"] != "dosing":
                    self.start_event("dosing", now, progress=0.0, color=self._event_color())
                self.event["progress"] = max(0.0, min(1.0, progress))
                self.event["until"] = now + EVENT_SECONDS["dosing"]
                self.activity(now)
            elif t == "LEDStrip/drinkfinish":
                self.start_event("finish", now, color=self._event_color())
            elif t in ("cleanMe", "dryMe"):
                self.start_event("clean", now)
            elif t in ("openAllValves", "closeAllValves"):
                self.start_event("valves", now)
            elif t == "system/reboot":
                self.start_event("shutdown", now)
        except Exception:
            # a broken or hostile message must never stop the LED server
            pass

    # ----------------------------------------------------------- output --
    def is_idle(self, now):
        return self.ambient == "idle" or self.standby or (
            self.idle_after > 0 and now - self.last_activity > self.idle_after)

    def is_party(self, now):
        """Nobody has touched the display for a while: attract people."""
        return self.party_after > 0 and self.ambient != "off" and not self.is_idle(now) \
            and now - self.last_activity > self.party_after

    def bell_due(self, now):
        """True when the bell should ring: now and then during the party, never during a drink
        or cleaning, and at most bell_hours after the last touch (0 = all night long)."""
        if not self.bell_seconds or self.bell_seconds[0] <= 0 or self.event or self.calm or self.off \
                or not self.is_party(now) \
                or 0 < self.bell_hours * 3600 < now - self.last_activity:
            self._bell_at = None
            return False
        due = self._bell_at is not None and now >= self._bell_at
        if due or self._bell_at is None:
            # now and then it rings again right away
            again = due and self.rng.random() < 0.3
            self._bell_at = now + (self.rng.uniform(2.0, 8.0) if again else
                                   self.rng.uniform(self.bell_seconds[0], self.bell_seconds[-1]))
        if due:
            self._party_fx, self._party_top, self._party_until = "flash", None, now + 4.0
        return due

    def _party_frame(self, now):
        effects = CALM_EFFECTS if self.calm else PARTY_EFFECTS
        if now >= self._party_until or self._party_fx not in effects:
            others = [fx for fx in sorted(effects) if fx != self._party_fx]
            self._party_fx = self.rng.choice(others)
            self._party_top = self.rng.choice(others) if not self.calm and self.rng.random() < 0.35 else None
            self._party_speed = 1.0 if self.calm else self.rng.uniform(0.5, 1.4)
            self._party_mirrored = self.rng.random() < 0.5
            self._party_palette = self._random_colours()
            self._party_until = now + self.rng.uniform(3.0, 14.0)

        def play(fx, n):
            speed = min(self._party_speed, 1.0) if fx in FULL_SPEED else self._party_speed
            frame = effects[fx](now * speed, n, self._party_palette)
            return frame[::-1] if self._party_mirrored and fx not in ("fire", "rocket") else frame

        if self._party_top in effects and 0 < self.base < self.count:
            return play(self._party_fx, self.base) + play(self._party_top, self.count - self.base)
        return play(self._party_fx, self.count)

    def _random_colours(self):
        kind = self.rng.random()
        if kind < 0.35:
            return [hex_to_rgb(c) for c in PARTY]
        if kind < 0.65:
            return [hex_to_rgb(c) for c in self.rng.sample(PARTY, self.rng.randint(2, 4))]
        return [tuple(int(255 * v) for v in colorsys.hsv_to_rgb(self.rng.random(), self.rng.uniform(0.75, 1.0), 1.0))
                for _ in range(self.rng.randint(2, 5))]

    def _column(self):
        idx = list(range(self.base, self.count))
        return idx[::-1] if self.column_reversed else idx

    def _ambient_frame(self, now):
        n = self.count
        if self.ambient == "off":
            return [(0, 0, 0)] * n
        if self.is_idle(now):
            return fx_breathe(now, n, self.palette[:1], period=8.0, low=0.04, high=0.25)
        if self.is_party(now):
            return self._party_frame(now)
        if self.ambient == "random":
            effects = CALM_EFFECTS if self.calm else RANDOM_EFFECTS
            if now >= self._random_until:
                self._random_fx = self.rng.choice(sorted(effects))
                keys = [k for k in CONGRESS if k != "B"]
                self._random_palette = palette_from_keys(self.rng.sample(keys, 3))
                self._random_until = now + self.rng.uniform(20.0, 40.0)
            return effects[self._random_fx](now, n, self._random_palette)
        return fx_wave(now, n, self.palette, speed=0.05)

    def _event_frame(self, now):
        ev, n = self.event, self.count
        dt = now - ev["start"]
        accent = self.palette[0]
        color = ev.get("color") or accent
        if ev["name"] == "select":
            if self.calm:
                return [color] * n
            return fx_breathe(dt, n, [color], period=1.6, low=0.35, high=1.0)
        if ev["name"] == "dosing":
            frame = [(0, 0, 0)] * n
            pulse = 1.0 if self.calm else 0.4 + 0.6 * (0.5 + 0.5 * math.sin(dt * 6.0))
            for i in range(self.base):
                frame[i] = scale(color, pulse)
            col = self._column()
            level = ev["progress"] * len(col)
            for k, i in enumerate(col):
                frame[i] = scale(color, max(0.0, min(1.0, level - k)))
            return frame
        if ev["name"] == "finish":
            rainbow = [hex_to_rgb(c) for c in PARTY]
            if self.calm:
                return fx_wave(dt, n, [color] + rainbow, speed=0.08)
            white = (255, 255, 255)
            show = [("rocket", [color]), ("flash", [color, white] + rainbow),
                    ("comets", rainbow), ("sparkle", rainbow), ("chase", [color, white])]
            fx, palette = show[int(dt / 4.0) % len(show)]
            return PARTY_EFFECTS[fx](dt, n, palette)
        if ev["name"] == "alarm" and not self.calm:
            return fx_alarm(dt, n)
        if ev["name"] == "police":
            return [(0, 0, 255)] * n if self.calm else fx_police(dt, n)
        if ev["name"] in ("aborted", "alarm"):
            return [(255, 0, 0)] * n
        if ev["name"] == "clean":
            return fx_wave(dt, n, palette_from_keys(["1", "A", "2"]), speed=0.08 if self.calm else 0.4)
        if ev["name"] == "valves":
            if self.calm:
                return fx_wave(dt, n, palette_from_keys(["7", "6"]), speed=0.08)
            return fx_chase(dt, n, palette_from_keys(["7", "6"]), speed=12.0)
        if ev["name"] == "shutdown":
            # fade out before the reboot
            return [scale(accent, max(0.0, 1.0 - dt / 3.0))] * n
        return self._ambient_frame(now)

    def frame(self, now):
        if self.event and now > self.event["until"]:
            self.event = None
        if now < self._cup_until:                   # also with the strip off: the drink is waiting for somebody
            raw = [(255, 0, 0)] * self.count if self.calm else fx_alarm(now - self._cup_start, self.count)
        elif self.off and (not self.event or self.event["name"] in ("select", "finish", "alarm", "police")):
            raw = [(0, 0, 0)] * self.count          # only real work (cleaning, a reboot) still shows
        elif now < self._flash_until and (not self.event or self.event["name"] in ("select", "finish")):
            # one flash, so also in calm mode and with the strip switched off
            raw = [(255, 0, 0)] * self.count
        else:
            raw = self._event_frame(now) if self.event else self._ambient_frame(now)
        return [scale(c, self.brightness) for c in raw]
