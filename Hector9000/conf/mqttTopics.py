class APITopics:
    get_drinks = "get_drinks"
    get_ingredientsForDrink = "get_ingredientsForDrink"
    get_ingredientsList = "get_ingredientsList"
    get_servo = "get_servo"
    get_allservos = "get_allservos"
    set_servo = "set_servo"
    get_positions = "get_positions"     # which bottle is on which position (1..12)
    set_position = "set_position"       # {"position": 1..12, "code"}: another bottle is there now, "" = none
    dose_resume = "dose_resume"         # answer to the phases "refill" ("go" or "skip"), "glass" and "cup" ("go")
    set_glass_check = "set_glass_check"     # "1" or "0": look for an empty glass before every drink
    set_cup_stop = "set_cup_stop"       # grams, one of HectorController.CUP_STOPS: a jump of the weight stops the pump, 0 = off
    scale_calibrate = "scale_calibrate"     # "empty": nothing stands on the scale; then the grams that stand there now
    set_service = "set_service"     # "open", "locked" (no orders) or "off" (also dark and silent), see event/service
    set_fault = "set_fault"         # {"reason", "by"}: out of order, locked until set_service "open", see Events.service_event
    set_alcohol = "set_alcohol"     # {"name": drink, "ml": {code: ml}}: how much of its spirits a drink gets
    get_own_drinks = "get_own_drinks"       # drinks made on the display, the bottles and limits for the editor
    save_own_drink = "save_own_drink"       # {"name", "ingredients": [{"code", "ml"}]}, with "id": change it
    delete_own_drink = "delete_own_drink"   # {"id"}
    get_setup = "get_setup"                 # for the web interface: positions, all ingredients, all drinks, limits
    set_hidden = "set_hidden"               # {"id": drink, "hidden": true or false}: take it off the menu or back
    save_ingredient = "save_ingredient"     # {"name", "alcohol"}: something new that can be connected
    delete_ingredient = "delete_ingredient"     # {"code"}, only what was made with save_ingredient
    open_settings = "open_settings"     # for the display: open the settings once without the password, it answers on /return
    set_no_alcohol = "set_no_alcohol"   # "1", "0" or "?": for the display (its lock of alcohol), it answers on /return
    set_flags = "set_flags"             # "1", "0" or "?": for the display (flags behind the languages), it answers on /return
    bottle_refilled = "bottle_refilled"   # code of the ingredient: the empty bottle was changed
    bottle_lock = "bottle_lock"           # {"code", "locked": true or false}: no drinks with this bottle, it is not empty
    bottle_empty = "bottle_empty"         # code of the ingredient: the team sees that the bottle is empty
    light_on = "light_on"
    light_off = "light_off"
    ring = "ring"
    bell_stroke = "bell_stroke"         # {"in", "next"} ms: one stroke in time with the film on the display;
                                        # HectorServer takes it itself, never while it does something else
    doseDrink = "doseDrink"
    abort = "abort"                     # stop pouring at once, any payload, never retained
    pumpValve = "pumpValve"             # position 1..12: open it and pump (maintenance) until abort, at most
                                        # HectorServer.PUMP_S; pumpValve/return tells "on" and "off"
    cleanMe = "cleanMe"
    dryMe = "dryMe"
    openAllValves = "openAllValves"
    closeAllValves = "closeAllValves"
    reboot = "system/reboot"
    update = "system/update"            # install a new version now, if there is one; any payload
    update_state = "system/update/state"    # how it goes, retained, sent by deploy/hector-update to the display
    update_pause = "system/update/pause"    # hector-update asks the display for a pause; "free" on /return locks it
    kioskExit = "system/kioskExit"
    setTime = "system/setTime"          # payload: epoch seconds (admin dashboard "set clock")

class HardwareTopics:
    light_on = "light_on"
    light_off = "light_off"
    arm_out = "arm_out"
    arm_in ="arm_in"
    arm_position = "arm_position"
    scale_readout = "scale_readout"
    glass_check = "glass_check"         # answer: see GlassWatch.check()
    glass_anyway = "glass_anyway"       # start although the check found no empty glass
    glass_over = "glass_over"           # answer: grams on the platform at the last glass_check, "nan" = not known
    scale_tare = "scale_tare"
    scale_raw = "scale_raw"             # answer: what the chip counts, "nan" = moving or dead
    scale_ref = "scale_ref"             # counts per gram from the calibration, retained, instead of hx711.ref
    pump_start = "pump_start"
    pump_stop = "pump_stop"
    valve_open = "valve_open"
    valve_close = "valve_close"
    drink_start = "drink_start"         # payload: unique id, comes back on /return
    valve_dose = "valve_dose"           # index,amount,timeout[,seq[,jump]]
    all_valve_open = "all_valve_open"
    all_valve_close = "all_valve_close"
    finger = "finger"
    ping = "ping"
    clean_and_exit = "clean_and_exit"
    cleanMe = "cleanMe"
    dryMe = "dryMe"
    pump_valve = "pump_valve"           # index,time of the order (HectorServer to itself)
    reset = "reset"


