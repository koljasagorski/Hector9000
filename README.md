 Chat:  Join the Chat at [Discord](https://discord.gg/MHJh4bBddY)


HECTOR 9000
======================

Minimal Requirements 
---

	- RaspberryPi 3
	- Debian bases Linux (to use installscript)
    - Python 3.8

Prepare Raspberry
---
Activate I2C:

    sudo raspi-config 

Here go to "Interfacing Options" and Activate/Enable I2C 

Install on RaspberryPi
----
First you have to clone the github repo of Hector

	git clone https://github.com/H3c702/Hector9000.git

This repository doesn't contain a frontent. To get the original Hector9000 frontend see: 

	https://github.com/H3c702/Hector9000WebUI

To start the Hector software first move into the directory:

	cd Hector9000

Then run this command to setup all necessary tools:

	./setup.sh

Or run it with the option "-c" to preset the mqtt preconfigure for the WebUI

	./setup.sh -c

To start the software run:

	./start.sh


Add Drinks
---

The easy way: on the touch screen, settings, "Eigene Cocktails" (see the end of this file). For the built-in list:

To add a new Drink you have to modify the `drinks.py` file and add a new item into the `drink_list` array formatted as followed:

	{
        "name": "NAME OF DRINK",
        "recipe": [
            ("ingr", "INGREDIENT1", AMOUNT1),
            ("ingr", "INGREDIENT2", AMOUNT2)
        ]	
    }

All strings in `UPPERCASE` are placeholders, all lowercase strings have to be used literally in the definition. The `INGREDIENTx` names are not cleartext but are identifiers referencing into the `ingredients` list below in the same file. The `AMOUNTx` values are numerical values of the corresponding ingredient's amount in grams. All of a drink together should be 170 to 200 (for a 400 ml cup; `tests/test_Menu.py` checks this).

At the moment there are only some ingredients but feel free to put in some new. You can add them in src/Hector/conf/database.py .
Or you can use the WebUI when it is implemented.

A future extension might allow multi-language UIs.

Add Ingredients
---
To edit the Ingredients that can be used you can edit the 
database.py or use the tool in the tools folder.

    python3 Hector9000/tools/Editingredients.py


Assigning valves
---
The available ingredients are also moved to the db and can initial be edited in the databas.py 
or over the WEB UI in the future.

For the meantime you can use the script "SetValveIng.py".

    python3 Hector9000/tools/SetValveIng.py



Calibration of Loadcell 
---

HOW TO CALCULATE THE REFFERENCE UNIT
To set the reference unit to 1. Put 1kg on your sensor or anything you have and know exactly how much it weights.
In this case, 92 is 1 gram because, with 1 as a reference unit I got numbers near 0 without any weight
and I got numbers around 184000 when I added 2kg. So, according to the rule of thirds:
If 2000 grams is 184000 then 1000 grams is 184000 / 2000 = 92.

After you have calculate your reference then go to Hector9000/conf/HectorConfig.py
and set the 
    
    "hx711": {
        "ref": 2145  # REFERENCE VALUE
        }

Development on non-Hector hardware :
---

Start the server with simulated hardware (needs only an MQTT broker on localhost):

	HECTOR_SIM=1 python3 Hector9000/HectorServer.py

Only the value `1` selects the simulator. `HECTOR_SIM_SPEED=10` makes arm and dosing ten times faster.


Abort and live status (fork additions)
---

`Hector9000/abort` (any payload, never retained) stops the liquid at once: a second MQTT client of `HectorServer.py` with its
own thread switches the pump off and closes the open valve, even while the server is busy or the scale hangs. Nothing more is
poured until the next drink starts. `HectorController.py` publishes what is being done right now:

| Topic | Payload |
|---|---|
| `Hector9000/event/step` | `phase`: `arm_out`, (`glass` while it waits for an empty glass, with `glass`: `none` or `full`), then `pour` and `poured` per ingredient, (`cup` while it waits because the weight has jumped), (`aborted`), `arm_in`, `end`; with ingredient, position, planned and measured ml, result |
| `Hector9000/Hardware/valve_dose/progress` | about twice a second while pouring: `{"valve":4,"ml":17,"target":40,"s":2.1}` |
| `Hector9000/get_positions` | answer on `/return`: which bottle is on which position (1 to 12), and what could be connected instead (`choices`) |
| `Hector9000/set_position` | `{"position": 7, "code": "pine"}`: another bottle is there now (`""` = none), kept in the database; the menu follows at once |
| `Hector9000/set_glass_check` | `1` or `0`: look for an empty glass before every drink (kept in the database, on by default); `Hector9000/event/glass` tells the state (retained) |
| `Hector9000/set_cup_stop` | `0`, `10`, `20` (default) or `40`: grams by which the weight may jump while a drink is poured; more stops the pump until `Hector9000/dose_resume` with `go`. `0` switches it off. Kept in the database, told as `jump` on `Hector9000/event/glass` |
| `Hector9000/set_service` | `open`, `locked` (no orders) or `off` (also dark and silent), kept in the database; `Hector9000/event/service` tells the state (retained), `{"state":null}` if nobody has decided yet |
| `Hector9000/set_fault` | `{"reason": "text", "by": "display"}` (or `chat`, `watchdog`): out of order. Hector is locked, the display says so and the chat is told, until `set_service` is `open`; told as `fault` on `Hector9000/event/service`, kept in the database |
| `Hector9000/set_alcohol` | `{"name": "Gin & Tonic", "ml": {"gin": 35}}`: how much of its spirits a drink gets (5 to 100 ml for a 400 ml cup), kept in the database; the other ingredients make up for the difference, so the glass stays as full; answer with `ok` on `/return` |
| `Hector9000/get_own_drinks` | answer on `/return`: the drinks made on the display, the connected bottles and the limits |
| `Hector9000/save_own_drink` | `{"name": "Mate Spezial", "ingredients": [{"code": "rum", "ml": 40}, {"code": "mate", "ml": 150}]}` makes a new drink, with `"id"` it changes one; answer with `ok`, `id` and `reason` (`invalid`, `taken`, `full`, `gone`, `storage`) |
| `Hector9000/delete_own_drink` | `{"id": 1001}` |

Drinks made on the display are kept in the database (setting `own_drinks`), numbered from 1001; a number is never used
again. At most 300 ml together and 100 ml spirits (for a 400 ml cup), 6 ingredients, only from bottles that are connected.
If one of its bottles is not connected any more, the drink leaves the menu until the bottle is back.

The details are in `Hector9000/utils/Events.py`, `HectorServer.py` and `HectorRemote.py`.



LED strip animations
---

`Hector9000/LEDStripServer.py` (started by `start.sh` with sudo, log in `LEDStrip.out`)
renders animations for the WS2812 strip; the logic lives hardware-free in
`Hector9000/utils/LEDAnimations.py`.

- **Ambient mode** (WebUI settings "LED: …"): `theme` (slow wave in the colours of
  the selected WebUI theme), `random` (random effect and congress palette every
  20-40 s), `idle` (dim breathing), `off`.
- **Auto idle:** after `idle_minutes` without a touch on the WebUI the strip dims; a touch wakes it.
- **Events** (override the ambient mode): drink selected (pulse), dosing (column fills
  bottom-up in the drink colour with the real progress, base pulses), drink finished
  (sparkle), abort (solid red for 4 s, no party), clean/dry (water wave), open/close all valves (chase), reboot (fade out).

Configuration in `HectorConfig.py` under `"ws2812"`: `count`, `base` (LEDs under the
glass), `column_reversed`, `brightness`, `idle_minutes`, `output`.
Without hardware: `python3 Hector9000/LEDStripServer.py --console` shows the strip in the terminal.

MQTT topics (`Hector9000/LEDStrip/…`): `theme` (retained, theme id or
`{"id":…,"colors":["#hex",…]}`), `ambient` (retained), `activity`, `select`, `deselect`,
`alarm` (joke cocktail of the WebUI: red blinking for 4 s, at most 2.5 flashes per second; payload `once`, tapping on
the locked display: one red flash of 0.8 s, also with the strip off or calm; neither ever hides real work),
`police` (joke question of the WebUI in Pirate: blue and white take turns for 4 s, just as slowly, steady blue when calm),
plus the existing `dosedrink`, `drinkfinish`, `standart`, `standby`. The server also listens
to `Hector9000/doseDrink/progress`, `event/step` (phase `cup`: red blinking as with `alarm` until the next phase, steady when calm), `abort`, `pumpValve`, `cleanMe`, `dryMe`, `openAllValves`, `closeAllValves`,
`system/reboot`. A WLED (ESP32) output is planned as an alternative to the GPIO strip.


System actions from the WebUI (reboot / leave fullscreen)
---

The WebUI settings can reboot the Raspberry Pi and leave the kiosk fullscreen.
Both are handled by `HectorController.py` via MQTT:

| Topic | Action (default command) |
|---|---|
| `Hector9000/system/reboot` | `sudo -n systemctl reboot` (needs passwordless sudo, default on Raspberry Pi OS) |
| `Hector9000/system/kioskExit` | writes `/tmp/hector9000-kiosk/exit` (no symlinks followed), then `pkill -f hector9000-kiosk-profile` |

The result is published on `<topic>/return` (`ok` / `error`). The payload is
never used, and retained messages are ignored. The commands can be overridden or
disabled (`[]`) in `Hector9000/conf/HectorConfig.py` under `"system"`.
The kiosk-exit contract (flag file and profile marker) matches `kiosk.sh` in
[Hector9000WebUI](https://github.com/koljasagorski/Hector9000WebUI).

Note: the broker allows anonymous access, so anyone who can reach it on the
network can trigger these actions (as they already can trigger dosing).


Statistics page, admin dashboard, chat alerts (fork additions)
---

`Hector9000/StatsServer.py` records every dose and error from MQTT into SQLite and serves

* a **public statistics page** on `http://<hector>:8080/` (counters, records, charts, live view; read only, no error texts),
* a **password-protected admin dashboard** on `/admin` (health, bottles, errors, CSV export, safe maintenance actions
  such as clean, dry, refill, reboot; dangerous ones are refused while a drink is being poured).

A watchdog reports problems (service offline, errors, low bottles) through a notifier; the first backend is a
**Matrix chat bot** (optional, off by default; set up in the dashboard's "Chat" tab, no restart needed). Details: [`docs/stats.md`](docs/stats.md), [`docs/matrix.md`](docs/matrix.md).
The cocktail **"Doom"** in the WebUI starts Doom (WebAssembly, free Freedoom levels); see the
[WebUI repository](https://github.com/koljasagorski/Hector9000WebUI). A lean Raspberry Pi OS Lite setup with systemd units
lives in [`deploy/`](deploy/README.md). Current state, update procedure and open points: [`docs/HANDOVER.md`](docs/HANDOVER.md).

## Info 

If you have some ideas or a fix or something else to make 
Hector better, don't be afraid to send us a pullrequest ;-)

---
Special thanks to
<div>

  <a href="https://www.jetbrains.com/pycharm/">
    <img alt="PyCharm" width="128" heigth="128" hspace="40" src="./images/PyCharm_logo.png">
  </a>

</div>

