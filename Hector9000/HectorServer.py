#!/usr/bin/env python3
# -*- coding: utf8 -*-
##
#   HectorServer.py       Hector server with MQTT interface
#
#   Two MQTT clients: "HectorServer" does one thing after the other and sits inside on_message for a
#   whole pour, so it would read an abort only afterwards. "HectorServerLive" has its own thread: it
#   takes the abort (and stops the liquid itself) and sends progress and result while the other works.
#
#   HECTOR_SIM=1 runs without hardware (HectorSimulator, HECTOR_SIM_SPEED makes it faster).
#


import json
import queue
import signal
import sys
import threading
import time
import re
import traceback
from Hector9000.conf import mqttTopics
from Hector9000.utils.GlassWatch import GlassWatch
from Hector9000.utils.HectorAPI import dose_result
import os

import paho.mqtt.client as mqtt
from Hector9000.conf import HectorConfig as HC

if os.environ.get("HECTOR_SIM") == "1":     # only exactly 1: a wrong value must never select the simulator
    print("Server: SIMULATED hardware")
    from Hector9000.HectorSimulator import HectorSimulator as Hector
else:
    from Hector9000.HectorHardware import HectorHardware as Hector


MainTopic = "Hector9000/Hardware/"
AbortTopic = "Hector9000/" + mqttTopics.APITopics.abort
StrokeTopic = "Hector9000/" + mqttTopics.APITopics.bell_stroke
PumpTopic = "Hector9000/" + mqttTopics.APITopics.pumpValve
MQTTIP = "localhost"
MQTTPORT = 1883
co = HC.config
hector = Hector(co)
valve_pattern = re.compile(r"[0-9]+,[0-9]+,[0-9]+(,[0-9]+){0,2}")
live = mqtt.Client(client_id="HectorServerLive")
abortable = threading.Event()       # the live client is subscribed (paho's is_connected() lags behind)
# "HectorServer" reads nothing while it works: 12 bottles take 15 minutes to clean. With paho's usual
# 60 s it would take the broker for dead meanwhile, reconnect and lose the messages that are waiting.
KEEPALIVE_S = 3600

VERBOSE_LEVEL = 0


def log(message):
    if VERBOSE_LEVEL == 0:
        print("Server: " + str(message))


def error(message):
    if VERBOSE_LEVEL < 3:
        print("Server ERROR: " + str(message))


def warning(message):
    if VERBOSE_LEVEL < 2:
        print("Server WARNING: " + str(message))


# low-level functions

def do_get_config():
    log("get configuration")
    return hector.getConfig()


def do_light_on():
    log("turn on light")
    hector.light_on()


def do_light_off():
    log("turn off light")
    hector.light_off()


def do_arm_out():
    log("drive arm out")
    hector.arm_out()


def do_arm_in():
    log("drive arm in")
    hector.arm_in()


def do_arm_isInOutPos():
    log("check if arm is in OUT position")
    return "1" if hector.arm_isInOutPos() else "0"


def do_scale_readout():
    log("query scale readout")
    try:
        return hector.scale_readout()
    except Exception as e:      # a dead scale is no reason to restart; "nan" is an answer, but no weight
        error("scale readout: %s" % e)
        return "nan"


REF_MIN, REF_MAX = 200, 20000       # counts per gram, everything else is no load cell
glass = GlassWatch()
GLASS_IDLE_S = 5        # look at the scale only when nothing has happened for so long ...
GLASS_EVERY_S = 2       # ... and then so often (0.6 s each)
GLASS_BROKEN_S = 60     # a dead scale takes a second to say so
next_look = 0.0


def watch_glass():
    """Called again and again by the main client. Writes nothing into the log: hector-update takes any
    line of this service for work and would wait forever."""
    global next_look
    if time.monotonic() < next_look:
        return
    pause = GLASS_EVERY_S
    try:
        glass.see(hector.scale_steady(), time.monotonic())
    except Exception:
        glass.see(None, time.monotonic())
        pause = GLASS_BROKEN_S
    next_look = time.monotonic() + pause


def do_glass_check():
    """"unknown": the scale does not work. The first dose will report it."""
    try:
        return glass.check(hector.scale_steady())
    except Exception as e:
        error("glass check: %s" % e)
        return "unknown"


def do_glass_over():
    try:
        over = glass.over()
        return "nan" if over is None else round(over, 1)
    except Exception as e:
        error("glass over: %s" % e)
        return "nan"


def do_scale_raw():
    try:
        raw = hector.scale_raw()
        return "nan" if raw is None else raw
    except Exception as e:
        error("scale raw: %s" % e)
        return "nan"


def do_scale_ref(payload):
    global glass
    try:
        ref = float(payload)
        if not REF_MIN <= ref <= REF_MAX:
            raise ValueError("out of range")
    except ValueError as e:
        error("scale ref ignored: %s" % e)
        return
    log("scale: %.1f counts per gram" % ref)
    hector.set_scale_ref(ref)
    glass = GlassWatch()        # its weights were in other grams


class IdleClient(mqtt.Client):
    """loop_forever() calls loop_misc() at least once a second, but never while on_message works."""

    def loop_misc(self):
        watch_glass()
        return super().loop_misc()


def do_scale_tare():
    log("set scale tare")
    try:
        hector.scale_tare()
    except Exception as e:
        error("scale tare: %s" % e)


def do_pump_start():
    log("start pump")
    hector.pump_start()


def do_reset():
    log("reseting")
    do_pump_stop()
    do_all_valve_close()
    do_arm_in()
    do_light_off()
    do_ping(2, 0)


def do_pump_stop():
    log("stop pump")
    hector.pump_stop()


def do_all_valve_open():
    log("opening all valves")
    hector.light_on()
    time.sleep(1)
    hector.arm_in()
    hector.pump_stop()
    for vnum in range(12):
        # log("Ventil %d wird geöffnet" % (vnum,))
        hector.pause(0.5)
        if not hector.pour_start(vnum, pump=False):
            log("opening valves: stopped by an abort")
            break
    hector.light_off()


def do_all_valve_close():
    log("close all valves")
    hector.light_on()
    time.sleep(1)
    hector.arm_in()
    hector.pump_stop()
    for vnum in range(12):
        # log("Ventil %d wird geschlossen" % (vnum,))
        time.sleep(0.5)
        hector.valve_close(vnum)
    hector.light_off()


def do_valve_open(index):
    log("open valve %d" % index)
    hector.valve_open(index)


def do_valve_close(index):
    log("close valve %d" % index)
    hector.valve_close(index)


def do_valve_dose(payload):
    """Returns what goes to /return. There is always an answer, the controller waits for it."""
    if not valve_pattern.fullmatch(payload):
        error("Wrong payload in valve dose")
        return dict(dose_result("error", 0), seq=None, valve=None, target=None)
    index, amount, timeout, *more = map(int, payload.split(","))
    seq, jump = (more + [None, 0][len(more):])
    log("dose valve %d with amount %d" % (index, amount))

    def progress(ml, seconds):
        publish_live("/progress", {"valve": index + 1, "ml": max(0, int(round(ml))), "target": amount,
                                   "s": round(seconds, 1)}, qos=0)

    try:
        hector.glass = glass
        res = hector.valve_dose(index=index, amount=amount, timeout=timeout, cback=progress, jump=jump)
    except Exception:
        error(traceback.format_exc())
        res = dose_result("error")
    return dict(res, seq=seq, valve=index + 1, target=amount)


def publish_live(subtopic, data, qos):
    live.publish(MainTopic + mqttTopics.HardwareTopics.valve_dose + subtopic,
                 json.dumps(data, separators=(",", ":")), qos=qos)


PING_PAUSE_S = 1        # rings that piled up while this loop was busy (15 minutes of cleaning) become one
last_ping = -PING_PAUSE_S


def do_ping(num, retract):
    global last_ping
    if time.monotonic() - last_ping < PING_PAUSE_S:
        log("skipped a ping: the bell has just rung")
        return
    log("ping %d times" % num)
    hector.ping(num, retract)
    last_ping = time.monotonic()


# The bell in time with a film (WebUI, js/film.js). The display says shortly before when to hit, so neither its
# network nor a look at the scale matters. A thread of its own: the live client must stay free for the abort.
STROKE_AHEAD_S = 2      # further ahead than that is a mistake
STROKE_LATE_S = 0.1     # better none than one that is out of time
STROKE_REST_S = 2       # no more strokes (film skipped): the finger goes home
strokes = queue.Queue(maxsize=10)
working = threading.Event()     # the main client does something: arm, dose, cleaning, a ring


def order_stroke(payload):
    """Runs in the thread of the live client."""
    try:
        data = json.loads(payload.decode("utf-8"))
        wait, following = float(data["in"]) / 1000, float(data["next"]) / 1000
        if not (0 <= wait <= STROKE_AHEAD_S and 0 <= following <= 60):
            raise ValueError("out of range")
        strokes.put_nowait((time.monotonic() + wait, following))
    except (ValueError, KeyError, TypeError, AttributeError, queue.Full) as e:
        error("stroke ignored: %r" % e)


def stroke_tick(out):
    """Waits for one stroke and makes it. out: the finger is not at home. Returns that again.
    Writes nothing into the log, like watch_glass()."""
    global next_look
    try:
        hit, following = strokes.get(timeout=STROKE_REST_S)
    except queue.Empty:
        if out and not working.is_set():
            hector.finger_rest()
        return False
    wait = hit - time.monotonic()
    if working.is_set() or hector.open_valves or wait < -STROKE_LATE_S:
        return out
    next_look = max(next_look, time.monotonic() + GLASS_IDLE_S)     # it shakes the scale
    hector.strike(max(0, wait), following)
    return following > 0


def stroke_loop():
    out = False
    while True:
        try:
            out = stroke_tick(out)
        except Exception:
            error(traceback.format_exc())


def dry(pump):
    log("drying pump %d" % pump)
    try:
        hector.close_valves()
        if hector.pour_start(pump, pump=False):
            hector.pause(20)
        else:
            log("skipped after an abort")
    finally:
        hector.pour_stop()


def clean(pump):
    print("cleaning pump %d" % pump)
    try:
        hector.close_valves()
        if not hector.pour_start(pump):
            log("skipped after an abort")
            return
        hector.pause(10)
        for _ in range(5):
            hector.valve_close(pump)
            hector.pause(1)
            if not hector.pour_start(pump):
                return
            hector.pause(10)
        hector.valve_close(pump)
        hector.pause(10)
    finally:
        hector.pour_stop()
    hector.pause(1)


PUMP_S = 30             # maintenance: one valve runs at most this long, if nobody stops it
PUMP_DRIP_S = 1         # the last drops still fall into the glass, then the arm goes back
PUMP_LATE_S = 3         # an order that had to wait longer (drink, cleaning) must not start by surprise
last_abort = 0.0        # time.monotonic(), the same clock in every process of this machine


def order_pump(payload):
    """Runs in the thread of the live client: takes the time and lines up behind what the main client does."""
    if not re.fullmatch(rb"[1-9]|1[0-2]", payload):
        error("Wrong payload in pumpValve")
        return
    live.publish(MainTopic + mqttTopics.HardwareTopics.pump_valve,
                 "%d,%.6f" % (int(payload) - 1, time.monotonic()), qos=1)


def pump_valve(index, ordered):
    """False = stopped by an abort (also by one that came between the order and now)."""
    if not abortable.is_set():
        error("no pumping without a working abort")
        return False
    hector.close_valves()           # the pump feeds every open valve
    if ordered > last_abort:
        hector.clear_abort()
    try:
        # asked again: an abort may have come while the latch was cleared
        if ordered > last_abort and hector.pour_start(index):
            hector.pause(PUMP_S)
    finally:
        hector.pour_stop()
    return ordered > last_abort


def do_pump_valve(payload):
    """Maintenance: arm out over the glass, then opens one valve and pumps until the abort, at most PUMP_S."""
    valve, ordered = payload.split(",")

    def tell(state, **more):
        live.publish(PumpTopic + "/return", json.dumps(dict(valve=int(valve) + 1, state=state, **more)), qos=1)

    if time.monotonic() - float(ordered) > PUMP_LATE_S:
        log("skipped valve %s: ordered too long ago" % valve)
        tell("off", result="busy")
        return
    if float(ordered) <= last_abort:
        log("skipped valve %s: stopped already" % valve)
        tell("off", result="aborted")
        return
    result = "error"
    try:
        do_arm_out()
        if hector.arm_isInOutPos():
            tell("on", s=PUMP_S)        # only now: the display counts down from here
            result = "ok" if pump_valve(int(valve), float(ordered)) else "aborted"
        else:
            error("valve %s not pumped: the arm is not in OUT position" % valve)
    except Exception:
        error(traceback.format_exc())
    tell("off", result=result)          # nothing flows any more, the display need not wait for the arm
    restart_if_a_valve_is_stuck()       # the arm stays over the glass, the new process takes it back
    try:
        time.sleep(PUMP_DRIP_S)
        do_arm_in()
    except Exception:
        error(traceback.format_exc())


def do_maintenance(job, payload):
    try:
        job(int(payload))
    except Exception:       # pump off, valve closed: go on with the next bottle
        error(traceback.format_exc())


def restart_if_a_valve_is_stuck():
    """The bottle is under pressure and nobody else would try again. A new process (systemd) sets up
    the servo board from scratch, closes all valves and only then takes orders."""
    if hector.open_valves:
        time.sleep(0.5)     # the live client still has to send the answer
        sys.exit("Server ERROR: valve does not close, restarting: %s" % hector.open_valves)


def on_message(client, userdata, msg):
    global next_look
    working.set()
    try:
        handle_message(client, msg)
    finally:
        working.clear()
        next_look = max(next_look, time.monotonic() + GLASS_IDLE_S)


def handle_message(client, msg):
    topic = str(msg.topic)
    if topic.endswith("progress"):
        return      # our own, twice a second: not into the log (SD card)
    log("on_message: " + topic + "," + str(msg.payload))
    if topic.endswith("return"):
        return
    topic = topic.replace(MainTopic, "")
    if topic == "get_config":
        res = do_get_config()
        client.publish(MainTopic + topic + "/return", res)
    elif topic == mqttTopics.HardwareTopics.light_on:
        do_light_on()
    elif topic == mqttTopics.HardwareTopics.light_off:
        do_light_off()
    elif topic == mqttTopics.HardwareTopics.reset:
        do_reset()
    elif topic == mqttTopics.HardwareTopics.arm_out:
        do_arm_out()
    elif topic == mqttTopics.HardwareTopics.arm_in:
        do_arm_in()
    elif topic == mqttTopics.HardwareTopics.arm_position:
        res = do_arm_isInOutPos()
        client.publish(MainTopic + topic + "/return", res)
    elif topic == mqttTopics.HardwareTopics.scale_readout:
        res = do_scale_readout()
        client.publish(MainTopic + topic + "/return", res)
    elif topic == mqttTopics.HardwareTopics.glass_check:
        client.publish(MainTopic + topic + "/return", do_glass_check())
    elif topic == mqttTopics.HardwareTopics.glass_anyway:
        glass.anyway()
    elif topic == mqttTopics.HardwareTopics.scale_raw:
        client.publish(MainTopic + topic + "/return", do_scale_raw())
    elif topic == mqttTopics.HardwareTopics.glass_over:
        client.publish(MainTopic + topic + "/return", do_glass_over())
    elif topic == mqttTopics.HardwareTopics.scale_ref:
        do_scale_ref(msg.payload)
    elif topic == mqttTopics.HardwareTopics.scale_tare:
        do_scale_tare()
    elif topic == mqttTopics.HardwareTopics.pump_stop:
        do_pump_stop()
    elif topic == mqttTopics.HardwareTopics.pump_start:
        do_pump_start()
    elif topic == mqttTopics.HardwareTopics.all_valve_open:
        do_all_valve_open()
    elif topic == mqttTopics.HardwareTopics.all_valve_close:
        do_all_valve_close()
    elif topic == mqttTopics.HardwareTopics.valve_open:
        if not msg.payload.decode("utf-8").isnumeric():
            error("Wrong payload in valve open")
            return
        do_valve_open(int(msg.payload.decode("utf-8")))
    elif topic == mqttTopics.HardwareTopics.valve_close:
        if not msg.payload.decode("utf-8").isnumeric():
            error("Wrong payload in valve close")
            return
        do_valve_close(int(msg.payload.decode("utf-8")))
    elif topic == mqttTopics.HardwareTopics.ping:
        if not msg.payload.decode("utf-8").isnumeric():
            log("error in ping")
            error("Wrong payload in ping")
            return
        do_ping(int(msg.payload.decode("utf-8")), 0)
    elif topic == mqttTopics.HardwareTopics.drink_start:
        # The controller sends the first valve_dose only after this answer. An abort that is older than
        # the clear has reached the controller by then (same broker), a newer one stays latched here.
        hector.close_valves()   # e.g. after "open all valves"
        hector.new_cup()
        if abortable.is_set():
            hector.clear_abort()
        if not abortable.is_set():      # asked last: it may have been lost just before the clear
            hector.abort()
            error("no drink without a working abort")
            return
        client.publish(MainTopic + topic + "/return", msg.payload, qos=1)
    elif topic == mqttTopics.HardwareTopics.valve_dose:
        res = do_valve_dose(msg.payload.decode("utf-8", "replace"))
        glass.poured(res["ml"])
        # through the client of the progress messages, so that it cannot overtake them
        publish_live("/return", res, qos=1)
        log("Return Send - Dosing Complete: " + res["result"])
        restart_if_a_valve_is_stuck()
    elif topic == mqttTopics.HardwareTopics.cleanMe:
        do_maintenance(clean, msg.payload)
        restart_if_a_valve_is_stuck()
    elif topic == mqttTopics.HardwareTopics.dryMe:
        do_maintenance(dry, msg.payload)
        restart_if_a_valve_is_stuck()
    elif topic == mqttTopics.HardwareTopics.pump_valve:
        do_pump_valve(msg.payload.decode("utf-8"))
    else:
        warning("Unknown topic")


def on_connect(client, userdata, flags, rc):
    log("Connected to Server")
    client.subscribe(MainTopic + "#")


def on_subscribe(client, userdata, mid, granted_qos):
    log("Subscribed to Topic")


def on_live_connect(client, userdata, flags, rc):
    client.subscribe([(AbortTopic, 1), (PumpTopic, 1), (StrokeTopic, 0)])


def do_abort():
    """Runs in the thread of the live client, also in the middle of a pour."""
    global last_abort
    last_abort = time.monotonic()       # before the latch, see pump_valve
    try:
        hector.abort()
        log("ABORT: pump off, valve closed")
    except Exception:       # must not end this thread, the UI repeats the abort
        error(traceback.format_exc())


def on_live_message(client, userdata, msg):
    if msg.retain:
        return
    if msg.topic == PumpTopic:
        order_pump(msg.payload)
    elif msg.topic == StrokeTopic:
        order_stroke(msg.payload)
    else:
        do_abort()


def on_live_disconnect(client, userdata, rc):
    if rc != 0:             # nobody could abort now, so nothing may run on
        abortable.clear()
        error("connection for the abort lost")
        do_abort()


def start_live():
    """Without a working abort nothing may be poured, so main() waits for the subscription."""
    live.on_connect = on_live_connect
    live.on_disconnect = on_live_disconnect
    live.on_subscribe = lambda client, userdata, mid, granted_qos: abortable.set()
    live.on_message = on_live_message
    live.connect(MQTTIP, MQTTPORT, 60)
    live.loop_start()
    if not abortable.wait(10):
        sys.exit("Server ERROR: no subscription for the abort")


def on_sigterm(signum, frame):
    signal.signal(signal.SIGTERM, signal.SIG_IGN)   # a second one must not disturb the way out
    sys.exit()


def main():
    signal.signal(signal.SIGTERM, on_sigterm)       # systemctl stop / restart, shutdown
    try:
        do_reset()
        log("starting")
        start_live()
        threading.Thread(target=stroke_loop, daemon=True).start()
        client = IdleClient(client_id="HectorServer")
        client.on_message = on_message
        client.on_connect = on_connect
        client.on_subscribe = on_subscribe
        client.connect(MQTTIP, MQTTPORT, KEEPALIVE_S)
        log("started")
        client.loop_forever()       # single threaded like loop(), but reconnects when the broker restarts
    finally:
        hector.abort()              # the pins outlive the process: whatever ends it, nothing may run on


if __name__ == "__main__":
    main()
