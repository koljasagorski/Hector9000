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
import sys
import threading
import time
import re
import traceback
from Hector9000.conf import mqttTopics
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
PumpTopic = "Hector9000/" + mqttTopics.APITopics.pumpValve
MQTTIP = "localhost"
MQTTPORT = 1883
co = HC.config
hector = Hector(co)
valve_pattern = re.compile(r"[0-9]+,[0-9]+,[0-9]+(,[0-9]+)?")
live = mqtt.Client(client_id="HectorServerLive")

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
    return hector.scale_readout()


def do_scale_tare():
    log("set scale tare")
    hector.scale_tare()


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
        time.sleep(0.5)
        hector.valve_open(vnum)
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
    index, amount, timeout, seq = (list(map(int, payload.split(","))) + [None])[:4]
    log("dose valve %d with amount %d" % (index, amount))

    def progress(ml, seconds):
        publish_live("/progress", {"valve": index + 1, "ml": max(0, int(round(ml))), "target": amount,
                                   "s": round(seconds, 1)}, qos=0)

    try:
        res = hector.valve_dose(index=index, amount=amount, timeout=timeout, cback=progress)
    except Exception:
        error(traceback.format_exc())
        res = dose_result("error")
    return dict(res, seq=seq, valve=index + 1, target=amount)


def publish_live(subtopic, data, qos):
    live.publish(MainTopic + mqttTopics.HardwareTopics.valve_dose + subtopic,
                 json.dumps(data, separators=(",", ":")), qos=qos)


def do_ping(num, retract):
    log("ping %d times" % num)
    hector.ping(num, retract)


DRY_STEPS = [(True, 20)]
CLEAN_STEPS = [(True, 10)] + [(False, 1), (True, 10)] * 5 + [(False, 10)]
PUMP_S = 30             # maintenance: one valve runs at most this long, if nobody stops it
PUMP_LATE_S = 3         # an order that had to wait longer (drink, cleaning) must not start by surprise
last_abort = 0.0        # time.monotonic(), the same clock in every process of this machine


def do_flush(payload, steps, pump):
    """payload: "valve,time of the order". One abort ends the whole order (12 messages): what was
    ordered before it is skipped, a new order runs again."""
    valve, _, ordered = payload.partition(",")
    ordered = float(ordered) if ordered else 0.0
    if not live.is_connected():
        error("no cleaning without a working abort")
        return False
    if ordered > last_abort:
        hector.clear_abort()
    if ordered <= last_abort:       # also an abort that came while the latch was cleared
        log("skipped valve %s: aborted" % valve)
        return False
    log("flush valve %s" % valve)
    done = hector.flush(int(valve), steps, pump)
    if not done:
        log("flush valve %s: aborted" % valve)
    return done


def order_pump(payload):
    """Runs in the thread of the live client: takes the time and lines up behind what the main client does."""
    if not re.fullmatch(rb"[1-9]|1[0-2]", payload):
        error("Wrong payload in pumpValve")
        return
    live.publish(MainTopic + mqttTopics.HardwareTopics.pump_valve,
                 "%d,%.6f" % (int(payload) - 1, time.monotonic()), qos=1)


def do_pump_valve(payload):
    """Maintenance: opens one valve and pumps until the abort, at most PUMP_S."""
    valve, ordered = payload.split(",")

    def tell(state, **more):
        live.publish(PumpTopic + "/return", json.dumps(dict(valve=int(valve) + 1, state=state, **more)), qos=1)

    if time.monotonic() - float(ordered) > PUMP_LATE_S:
        log("skipped valve %s: ordered too long ago" % valve)
        tell("off", result="busy")
        return
    tell("on", s=PUMP_S)
    result = "error"
    try:
        result = "ok" if do_flush(payload, [(True, PUMP_S)], pump=True) else "aborted"
    except Exception:
        error(traceback.format_exc())
    finally:
        tell("off", result=result)


def on_message(client, userdata, msg):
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
        if not live.is_connected():
            error("no drink without a working abort")
            return
        hector.clear_abort()
        client.publish(MainTopic + topic + "/return", msg.payload, qos=1)
    elif topic == mqttTopics.HardwareTopics.valve_dose:
        res = do_valve_dose(msg.payload.decode("utf-8", "replace"))
        # through the client of the progress messages, so that it cannot overtake them
        publish_live("/return", res, qos=1)
        log("Return Send - Dosing Complete: " + res["result"])
    elif topic == mqttTopics.HardwareTopics.cleanMe:
        do_flush(msg.payload.decode("utf-8"), CLEAN_STEPS, pump=True)
    elif topic == mqttTopics.HardwareTopics.dryMe:
        do_flush(msg.payload.decode("utf-8"), DRY_STEPS, pump=False)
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
    client.subscribe([(AbortTopic, 1), (PumpTopic, 1)])


def do_abort():
    """Runs in the thread of the live client, also in the middle of a pour."""
    global last_abort
    last_abort = time.monotonic()       # before the latch, see do_flush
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
    else:
        do_abort()


def on_live_disconnect(client, userdata, rc):
    if rc != 0:             # nobody could abort now, so nothing may run on
        error("connection for the abort lost")
        do_abort()


def start_live():
    """Without a working abort nothing may be poured, so main() waits for the subscription."""
    ready = threading.Event()
    live.on_connect = on_live_connect
    live.on_disconnect = on_live_disconnect
    live.on_subscribe = lambda client, userdata, mid, granted_qos: ready.set()
    live.on_message = on_live_message
    live.connect(MQTTIP, MQTTPORT, 60)
    live.loop_start()
    if not ready.wait(10):
        sys.exit("Server ERROR: no subscription for the abort")


def main():
    do_reset()
    log("starting")
    start_live()
    client = mqtt.Client(client_id="HectorServer")
    client.on_message = on_message
    client.on_connect = on_connect
    client.on_subscribe = on_subscribe
    client.connect(MQTTIP, MQTTPORT, 60)
    log("started")
    client.loop_forever()       # single threaded like loop(), but reconnects when the broker restarts


if __name__ == "__main__":
    main()
