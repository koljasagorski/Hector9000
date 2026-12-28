import random

from Hector9000.utils import LEDAnimations as la


def engine(**kw):
    kw.setdefault("rng", random.Random(1))
    kw.setdefault("brightness", 1.0)
    return la.LEDEngine(count=15, base=5, **kw)


def lit(frame, idx):
    return [i for i in idx if frame[i] != (0, 0, 0)]


def test_frame_has_one_colour_per_pixel_and_valid_values():
    e = engine()
    for t in (0, 1.5, 33.3):
        f = e.frame(t)
        assert len(f) == 15
        assert all(len(c) == 3 and all(0 <= v <= 255 for v in c) for c in f)


def test_brightness_caps_output():
    e = la.LEDEngine(count=15, base=5, brightness=0.25, rng=random.Random(1))
    assert max(max(c) for c in e.frame(1.0)) <= 64


def test_theme_by_id_and_by_json():
    e = engine()
    e.handle("Hector9000/LEDStrip/theme", "pink", 1)
    assert e.theme == "pink" and e.palette[0] == la.hex_to_rgb("#EB5D9D")
    e.handle("Hector9000/LEDStrip/theme", '{"id": "x", "colors": ["#010203"]}', 2)
    assert e.palette == [(1, 2, 3)]


def test_broken_messages_are_ignored():
    e = engine()
    for topic, payload in [("Hector9000/LEDStrip/theme", "nope"),
                           ("Hector9000/LEDStrip/theme", "{broken"),
                           ("Hector9000/LEDStrip/ambient", "disco"),
                           ("Hector9000/doseDrink/progress", "abc"),
                           ("Hector9000/LEDStrip/dosedrink", "a,b,c"),
                           ("Hector9000/whatever", b"\xff"),
                           ("Hector9000/LEDStrip/dosedrink", "inf,1e999,nan,0"),
                           ("Hector9000/doseDrink/progress", "inf"),
                           ("Hector9000/LEDStrip/theme", "[" * 100000 + "]" * 100000),
                           ("Hector9000/LEDStrip/theme", '{"id": "x", "colors": "#010203"}'),
                           ("Hector9000/LEDStrip/theme", '{"id": "x", "colors": [1, 2]}'),
                           ("Hector9000/LEDStrip/theme", '["pink"]'),
                           ("Hector9000/LEDStrip/theme", "{" + '"a":' * 200 + "1" + "}" * 200),
                           ("Hector9000/LEDStrip/theme", "{" + "[" * 1000),
                           ("Hector9000/LEDStrip/theme", "{" + '"a":{' * 5000 + "}" * 5001)]:
        e.handle(topic, payload, 1)
    assert e.theme == "dark" and e.ambient == "theme"
    assert len(e.frame(2)) == 15


def test_dosing_fills_column_bottom_up_with_drink_colour():
    e = engine()
    e.handle("Hector9000/LEDStrip/dosedrink", "255,0,0,0", 10)
    e.handle("Hector9000/doseDrink/progress", "50", 11)
    f = e.frame(11)
    column = list(range(5, 15))
    assert lit(f, column) == column[:5]          # lower half lit
    assert f[5] == (255, 0, 0)
    e.handle("Hector9000/doseDrink/progress", "100", 12)
    assert lit(e.frame(12), column) == column


def test_column_reversed_fills_from_the_other_end():
    e = engine(column_reversed=True)
    e.handle("Hector9000/doseDrink/progress", "30", 1)
    assert lit(e.frame(1), range(5, 15)) == [12, 13, 14]


def test_progress_end_plays_finish_then_returns_to_ambient():
    e = engine()
    e.handle("Hector9000/doseDrink/progress", "40", 1)
    e.handle("Hector9000/doseDrink/progress", "end", 2)
    assert e.event["name"] == "finish"
    e.frame(2 + la.EVENT_SECONDS["finish"] + 0.1)
    assert e.event is None


def test_select_and_deselect():
    e = engine()
    e.handle("Hector9000/LEDStrip/select", "", 1)
    assert e.event["name"] == "select"
    e.handle("Hector9000/LEDStrip/deselect", "", 2)
    assert e.event is None


def test_clean_valves_and_reboot_events():
    e = engine()
    e.handle("Hector9000/cleanMe", "true", 1)
    assert e.event["name"] == "clean"
    e.handle("Hector9000/openAllValves", "true", 2)
    assert e.event["name"] == "valves"
    e.handle("Hector9000/system/reboot", "true", 3)
    assert e.event["name"] == "shutdown"
    assert all(c == (0, 0, 0) for c in e.frame(10))   # faded out
    e.handle("Hector9000/LEDStrip/deselect", "", 11)  # cannot cancel shutdown
    assert e.event["name"] == "shutdown"


def test_idle_after_inactivity_dims_and_activity_wakes():
    e = engine(idle_after=60)
    bright = max(max(c) for c in e.frame(10))
    assert not e.is_idle(10)
    assert e.is_idle(100)
    dim = max(max(c) for t in range(100, 110) for c in e.frame(t))
    assert dim < bright
    e.handle("Hector9000/LEDStrip/activity", "", 120)
    assert not e.is_idle(121)


def test_ambient_modes():
    e = engine()
    e.handle("Hector9000/LEDStrip/ambient", "off", 1)
    assert all(c == (0, 0, 0) for c in e.frame(2))
    e.handle("Hector9000/LEDStrip/ambient", "idle", 3)
    assert e.is_idle(3)
    e.handle("Hector9000/LEDStrip/ambient", "random", 4)
    e.frame(5)
    assert 25 <= e._random_until <= 45                # next change in 20-40 s
    e.frame(46)
    assert 66 <= e._random_until <= 86                # a new pick was made
    assert e._random_fx in la.RANDOM_EFFECTS


def test_events_override_ambient_off():
    e = engine()
    e.handle("Hector9000/LEDStrip/ambient", "off", 1)
    e.handle("Hector9000/doseDrink/progress", "100", 2)
    assert any(c != (0, 0, 0) for c in e.frame(2))


def test_legacy_controller_messages():
    e = engine()
    e.handle("Hector9000/LEDStrip/standart", "80,80,30,3", 1)   # sent on connect
    e.handle("Hector9000/LEDStrip/drinkfinish", "true", 2)
    assert e.event["name"] == "finish"
    e.handle("Hector9000/LEDStrip/standby", "80,80,30,0", 3)
    assert e.event is None and e.is_idle(3)


def biggest_jump(e, start, seconds, fps=30):
    """Largest change of one colour channel of one LED from one frame to the next."""
    frames = [e.frame(start + i / fps) for i in range(int(seconds * fps))]
    return max(abs(a[p][c] - b[p][c]) for a, b in zip(frames, frames[1:])
               for p in range(len(a)) for c in range(3))


def test_the_drink_colour_stays_from_picking_to_the_party():
    e = engine()
    e.handle("Hector9000/LEDStrip/select", "#FF0080", 1)
    assert e.frame(1.8)[0][0] > 200 and e.frame(1.8)[0][1] == 0
    e.handle("Hector9000/doseDrink/progress", "100", 3)
    assert e.frame(3)[14] == (255, 0, 128)
    e.handle("Hector9000/LEDStrip/drinkfinish", "true", 4)
    assert e.event["color"] == (255, 0, 128)
    assert len({c for t in range(4, 24) for c in e.frame(t + 0.3)}) > 30      # colourful
    e.handle("Hector9000/LEDStrip/select", "7", 30)                           # old UI: id only
    assert e.event["name"] == "select" and e.event["color"] is None


def test_party_after_half_a_minute_until_somebody_touches_the_display():
    e = engine(idle_after=0, party_after=30)
    assert not e.is_party(29) and e.is_party(31)
    effects = set()
    for t in range(31, 200):
        e.frame(t)
        effects.add(e._party_fx)
    assert len(effects) >= 4
    e.handle("Hector9000/LEDStrip/activity", "1", 200)
    assert not e.is_party(201)
    e.handle("Hector9000/LEDStrip/ambient", "off", 201)
    assert not e.is_party(500) and all(c == (0, 0, 0) for c in e.frame(500))


def test_alarm_once_is_one_red_flash_and_then_everything_is_as_before():
    red, off = [(255, 0, 0)] * 15, [(0, 0, 0)] * 15
    for ambient, calm in (("theme", "0"), ("off", "0"), ("off", "1")):
        e, same = engine(), engine()
        for x in (e, same):
            x.handle("Hector9000/LEDStrip/ambient", ambient, 0)
            x.handle("Hector9000/LEDStrip/calm", calm, 0)
            x.handle("Hector9000/LEDStrip/activity", "1", 10)
        e.handle("Hector9000/LEDStrip/alarm", "once", 10)
        assert all(e.frame(10 + i / 30.0) == red for i in range(24))
        assert e.frame(10.9) == same.frame(10.9) != red
        assert e.ambient == ambient and e.calm == (calm == "1")
    assert e.frame(11) == off


def test_alarm_once_never_hides_real_work_and_keeps_the_event():
    for topic, name in (("LEDStrip/dosedrink", "dosing"), ("cleanMe", "clean"), ("openAllValves", "valves"),
                        ("system/reboot", "shutdown")):
        e = engine()
        e.handle("Hector9000/" + topic, "1", 10)
        e.handle("Hector9000/LEDStrip/alarm", "once", 11)
        assert e.event["name"] == name and e.frame(11.1) != [(255, 0, 0)] * 15
    e = engine()
    e.handle("Hector9000/LEDStrip/drinkfinish", "", 10)
    e.handle("Hector9000/LEDStrip/alarm", "once", 11)
    assert e.frame(11.1) == [(255, 0, 0)] * 15 and e.event["name"] == "finish"


def test_alarm_blinks_red_everywhere_but_below_three_flashes_per_second():
    e = engine()
    before = e.frame(9.9)
    e.handle("Hector9000/LEDStrip/alarm", "1", 10)
    frames = [e.frame(10 + i / 30.0) for i in range(120)]
    assert all(c in ((255, 0, 0), (0, 0, 0)) for f in frames for c in f)
    assert all(0 < len(lit(f, range(15))) < 15 for f in frames)          # never the whole strip at once
    for pixel in range(15):
        on = [f[pixel] != (0, 0, 0) for f in frames]
        flashes = [i for i in range(1, 120) if on[i] and not on[i - 1]]
        assert len(flashes) >= 6
        assert max(sum(s <= i < s + 30 for i in flashes) for s in range(91)) <= 3
        assert min(b - a for a, b in zip(flashes, flashes[1:])) >= 11     # frames, 10 would be 3 per second
    assert e.frame(14.1) != frames[-1] and e.event is None and len(before) == 15
    assert e.ambient == "theme"


def test_alarm_is_steady_when_calm_and_never_hides_real_work():
    e = engine()
    e.handle("Hector9000/LEDStrip/calm", "1", 0)
    e.handle("Hector9000/LEDStrip/alarm", "1", 1)
    assert all(e.frame(1 + i / 30.0) == [(255, 0, 0)] * 15 for i in range(110))
    for topic, name in (("LEDStrip/dosedrink", "dosing"), ("cleanMe", "clean"), ("system/reboot", "shutdown")):
        e.handle("Hector9000/" + topic, "1", 10)
        e.handle("Hector9000/LEDStrip/alarm", "1", 11)
        assert e.event["name"] == name


def step(e, phase, now):
    e.handle("Hector9000/event/step", '{"phase": "%s"}' % phase, now)


def test_everything_blinks_red_while_the_cup_is_in_question():
    red, black = (255, 0, 0), (0, 0, 0)
    e = engine()
    e.handle("Hector9000/LEDStrip/dosedrink", "0,255,0", 1)
    e.handle("Hector9000/doseDrink/progress", "40", 2)
    for now in (10, 20, 30):                                             # repeated while it waits
        step(e, "cup", now)
        e.handle("Hector9000/doseDrink/progress", "40", now + 1)
    frames = [e.frame(30 + i / 30.0) for i in range(120)]
    assert all(set(f) == {red, black} for f in frames)
    for pixel in range(15):
        flashes = [i for i in range(1, 120) if frames[i][pixel] == red != frames[i - 1][pixel]]
        assert len(flashes) >= 6 and min(b - a for a, b in zip(flashes, flashes[1:])) >= 11
    step(e, "pour", 40)                                                  # "Yes, go on": the drink as before
    assert e.event["name"] == "dosing" and e.event["progress"] == 0.4
    assert all(r == b == 0 for r, g, b in e.frame(40.1))


def test_cup_is_steady_when_calm_shows_with_the_strip_off_and_always_ends():
    e = engine()
    e.handle("Hector9000/LEDStrip/calm", "1", 0)
    e.handle("Hector9000/event/service", '{"state": "off"}', 0)
    step(e, "cup", 1)
    assert all(e.frame(1 + i / 30.0) == [(255, 0, 0)] * 15 for i in range(110))
    assert e.frame(30) == [(0, 0, 0)] * 15                               # the controller is gone
    for end in ("aborted", "arm_in", "end"):
        step(e, "cup", 40)
        assert e.frame(40.1) == [(255, 0, 0)] * 15
        step(e, end, 41)
        assert e.frame(50) == [(0, 0, 0)] * 15
    step(e, "cup", 60)
    e.handle("Hector9000/abort", "", 61)
    assert e.frame(70) == [(0, 0, 0)] * 15


def test_police_is_blue_and_white_but_below_three_flashes_per_second():
    blue, white = (0, 0, 255), (255, 255, 255)
    e = engine()
    e.handle("Hector9000/LEDStrip/police", "1", 10)
    frames = [e.frame(10 + i / 30.0) for i in range(120)]
    assert all(set(f) == {blue, white} for f in frames)                  # never the whole strip at once
    for pixel in range(15):
        flashes = [i for i in range(1, 120) if frames[i][pixel] == white != frames[i - 1][pixel]]
        assert len(flashes) >= 6
        assert min(b - a for a, b in zip(flashes, flashes[1:])) >= 11     # frames, 10 would be 3 per second
    e.frame(14.1)
    assert e.event is None and e.ambient == "theme"


def test_police_is_steady_when_calm_dark_when_off_and_never_hides_real_work():
    e = engine()
    e.handle("Hector9000/LEDStrip/calm", "1", 0)
    e.handle("Hector9000/LEDStrip/police", "1", 1)
    assert all(e.frame(1 + i / 30.0) == [(0, 0, 255)] * 15 for i in range(110))
    e.handle("Hector9000/event/service", '{"state": "off"}', 2)
    assert e.frame(2) == [(0, 0, 0)] * 15
    for topic, name in (("LEDStrip/dosedrink", "dosing"), ("cleanMe", "clean"), ("system/reboot", "shutdown")):
        e.handle("Hector9000/" + topic, "1", 10)
        e.handle("Hector9000/LEDStrip/police", "1", 11)
        assert e.event["name"] == name


def test_calm_mode_never_blinks():
    lively, calm = engine(idle_after=0, party_after=30), engine(idle_after=0, party_after=30)
    calm.handle("Hector9000/LEDStrip/calm", "1", 0)
    for e, blinks in ((lively, True), (calm, False)):
        jumps = [biggest_jump(e, 31, 7)]
        for topic, payload in (("LEDStrip/select", "#FF0000"), ("LEDStrip/dosedrink", "255,0,0"),
                               ("LEDStrip/drinkfinish", "1"), ("cleanMe", "1"), ("openAllValves", "1")):
            e.handle("Hector9000/" + topic, payload, 100)
            jumps.append(biggest_jump(e, 100, 7))
        assert (max(jumps) > 100) == blinks, jumps
        assert blinks or max(jumps) <= 12, jumps
    calm.handle("Hector9000/LEDStrip/calm", "0", 300)
    assert not calm.calm


def test_flashing_stays_below_three_changes_per_second():
    palette = [la.hex_to_rgb(c) for c in la.PARTY]
    frames = [la.fx_flash(i / 100, 45, palette) for i in range(1000)]
    assert sum(a != b for a, b in zip(frames, frames[1:])) / 10 < 3


def rings(e, start, end, step=5):
    return [t for t in range(start, end, step) if e.frame(t) and e.bell_due(t)]


def test_the_bell_rings_now_and_then_while_nobody_is_there():
    e = engine(idle_after=0, party_after=30, bell_seconds=[300, 900], bell_hours=2)
    times = rings(e, 0, 5 * 3600)
    gaps = [b - a for a, b in zip([30] + times, times)]
    assert 8 <= len(times) <= 40 and times[-1] <= 2 * 3600
    assert all(g <= 10 or 5 * 60 <= g <= 15 * 60 + 10 for g in gaps) and len(set(gaps)) > 3
    e.handle("Hector9000/LEDStrip/activity", "1", 5 * 3600)      # somebody is back
    assert rings(e, 5 * 3600, 6 * 3600)


def test_the_shipped_bell_rings_all_night():
    from Hector9000.conf.HectorConfig import config
    cfg = config["ws2812"]
    e = engine(idle_after=0, party_after=30, bell_seconds=cfg["bell_seconds"], bell_hours=cfg["bell_hours"])
    assert len(rings(e, 11 * 3600, 12 * 3600)) > 10


def test_no_bell_when_it_would_disturb():
    for topic, payload in (("LEDStrip/calm", "1"), ("LEDStrip/ambient", "off"), ("LEDStrip/standby", "")):
        e = engine(idle_after=0, party_after=30, bell_seconds=[300, 900])
        e.handle("Hector9000/" + topic, payload, 0)
        assert not rings(e, 0, 7200), topic
    e = engine(idle_after=0, party_after=30, bell_seconds=[60, 120])
    e.handle("Hector9000/cleanMe", "true", 0)
    assert not rings(e, 0, 890) and rings(e, 890, 1800)
    for off in (None, [], [0, 0]):
        assert not rings(engine(idle_after=0, party_after=30, bell_seconds=off), 0, 3600)


def test_every_party_effect_gives_valid_colours_and_moves():
    palette = [la.hex_to_rgb(c) for c in la.PARTY]
    for name, fx in list(la.PARTY_EFFECTS.items()) + list(la.CALM_EFFECTS.items()):
        for n in (1, 2, 15, 45):
            frames = [fx(1000 + i / 30, n, p) for i in range(150) for p in (palette, palette[:1])]
            assert all(len(f) == n and all(isinstance(v, int) and 0 <= v <= 255 for c in f for v in c)
                       for f in frames), (name, n)
        assert len({tuple(fx(1000 + i / 30, 45, palette)) for i in range(150)}) > 5, name
        assert max(max(c) for i in range(150) for c in fx(1000 + i / 30, 45, palette)) > 150, name


def test_the_party_never_looks_the_same_for_long():
    e = la.LEDEngine(count=45, base=15, rng=random.Random(3), idle_after=0, party_after=30)
    shows, changes = [], []
    for i in range(20 * 1800):
        now = 31 + i / 20
        e.frame(now)
        show = (e._party_fx, e._party_top, e._party_speed, e._party_mirrored, tuple(e._party_palette))
        if not shows or shows[-1] != show:
            shows.append(show)
            changes.append(now)
    assert len(set(shows)) == len(shows) > 120
    assert max(b - a for a, b in zip(changes, changes[1:])) <= 14.1
    assert {s[0] for s in shows} == set(la.PARTY_EFFECTS) and any(s[1] for s in shows)


def test_the_shipped_bell_rings_every_30_to_240_seconds_and_sometimes_twice():
    from Hector9000.conf.HectorConfig import config
    cfg = config["ws2812"]
    assert cfg["bell_seconds"] == [30, 240]
    e = engine(idle_after=0, party_after=30, bell_seconds=cfg["bell_seconds"], bell_hours=cfg["bell_hours"])
    e.activity(0)
    times = rings(e, 0, 7200, 1)
    gaps = [b - a for a, b in zip(times, times[1:])]
    twice, normal = [g for g in gaps if g <= 9], [g for g in gaps if g > 9]
    assert len(twice) >= 5 and min(twice) >= 1
    assert len(set(normal)) > 15 and min(normal) >= 29 and max(normal) <= 242


RED = (255, 0, 0)


def test_an_abort_is_solid_red_for_four_seconds_and_no_party_follows():
    for topic, payload in (("abort", "1"), ("event/step", '{"phase": "aborted", "drink_id": 1}')):
        e = engine()
        e.handle("Hector9000/LEDStrip/dosedrink", "0,0,255", 10)
        e.handle("Hector9000/doseDrink/progress", "50", 11)
        e.handle("Hector9000/" + topic, payload, 12)
        assert e.frame(12) == [RED] * 15                              # at once
        for late in (("abort", "1"), ("doseDrink/progress", "60"), ("event/step", '{"phase": "aborted"}'),
                     ("LEDStrip/deselect", ""), ("doseDrink/progress", "end")):
            e.handle("Hector9000/" + late[0], late[1], 13)
        assert all(e.frame(12 + i / 10) == [RED] * 15 for i in range(40))    # no blinking, not longer
        e.frame(16.1)
        assert e.event is None
        e.handle("Hector9000/doseDrink/progress", "end", 17)          # the arm took its time
        assert e.event is None
        e.handle("Hector9000/LEDStrip/dosedrink", "0,0,255", 20)      # the next drink is normal again
        e.handle("Hector9000/doseDrink/progress", "end", 30)
        assert e.event["name"] == "finish"


def test_an_abort_with_nothing_to_abort_changes_nothing():
    e = engine()
    e.handle("Hector9000/abort", "1", 1)
    assert e.event is None
    e.handle("Hector9000/LEDStrip/drinkfinish", "true", 2)
    e.handle("Hector9000/abort", "1", 3)
    assert e.event["name"] == "finish"
    for payload in ("", "[]", "1", '{"phase": 7}'):
        e.handle("Hector9000/event/step", payload, 4)
    assert e.event["name"] == "finish"


def test_a_failed_drink_is_no_reason_for_a_party():
    e = engine()
    e.handle("Hector9000/LEDStrip/dosedrink", "0,0,255", 1)
    e.handle("Hector9000/event/step", '{"phase": "end", "status": "failed"}', 5)
    e.handle("Hector9000/doseDrink/progress", "end", 5)
    assert e.event is None
    e.handle("Hector9000/event/step", '{"phase": "arm_out"}', 9)
    e.handle("Hector9000/doseDrink/progress", "0", 9)
    assert e.event["name"] == "dosing"


def test_switched_off_is_dark_and_silent_but_shows_real_work():
    e = engine(idle_after=0, party_after=30, bell_seconds=(30, 30))
    dark = [(0, 0, 0)] * e.count
    e.handle("Hector9000/event/service", '{"state":"off"}', 0)
    assert all(e.frame(t) == dark for t in (1, 40, 200)) and not any(e.bell_due(t) for t in range(40, 400))
    e.handle("Hector9000/LEDStrip/ambient", "random", 401)          # the display after a restart
    e.handle("Hector9000/LEDStrip/alarm", "once", 402)
    assert e.frame(402.1) == dark
    e.handle("Hector9000/cleanMe", "true", 403)
    assert any(e.frame(403 + i / 10) != dark for i in range(20))
    e.handle("Hector9000/event/service", '{"state":"open"}', 900)
    assert e.frame(901) != dark
    e.handle("Hector9000/event/service", 'nonsense', 902)
    assert e.off is False
