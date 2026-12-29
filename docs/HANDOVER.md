# Übergabe: Stand und Arbeitsweise

Stand **2026-11-15** (Ende der Sitzung mit Image, Härtung und Wächter). Für alle, die (Menschen oder Coding-Agenten) hier weiterarbeiten. Das Dokument beschreibt,
was gebaut ist, was auf dem Pi läuft, wie Updates dorthin kommen und was noch offen ist.
**Zugangsdaten, Passwörter und Adressen stehen absichtlich nicht im Repository** und gehören auch nicht hinein.

## 1. Repositories und Branches

| Repo | Pfad lokal | Branch | Bemerkung |
|---|---|---|---|
| Backend (dieses) | `Hector9000/` | `feature/congress-webui` | origin = Fork `koljasagorski/Hector9000`, `upstream` = `H3c702` (nur lesen) |
| WebUI | `../Hector9000WebUI/` | `feature/congress-design` | origin = Fork `koljasagorski/Hector9000WebUI` |

* `master` ist in beiden Repos unverändert; die Feature-Branches sind **noch nicht** nach `master` gemergt.
* `gh` löst im WebUI-Ordner auf `H3c702` auf. Immer `--repo koljasagorski/…` angeben.
* Gepusht wird nur nach `origin` (den Fork). Nie Force-Push auf gemeinsame Branches.
* Das WebUI-Repo hat keine LICENSE-Datei. Doom (GPL-2.0) und Freedoom (BSD) liegen mit eigenen Lizenzdateien in `doom/`.
* Falle im WebUI: Die gitignore.io-Vorlage ignoriert `*.html` und `build/`. Deshalb stehen dort die Ausnahmen
  `!doom/index.html` und `!doom/build/`. Ein frischer Klon muss 15 Dateien unter `doom/` enthalten.

## 2. Was es gibt (Überblick)

```
WebUI (Chromium-Kiosk, 800x480 Touch)  --MQTT/WebSocket 9001-->  Mosquitto  <--MQTT 1883-->  Backend-Prozesse
                                                                                               HectorServer.py      Rezepte/Getränke (DB)
                                                                                               HectorController.py  Dosieren, Hardware, System, Events
                                                                                               LEDStripServer.py    WS2812-Animationen
                                                                                               StatsServer.py       Statistik + Admin + Wächter (neu)
```

| Baustein | Wo | Doku |
|---|---|---|
| Kongress-Design, LED-Modi, Neustart/Vollbild verlassen | WebUI + Backend | `README.md` (beide Repos) |
| LED-Animationen | `Hector9000/LEDStripServer.py`, `utils/LEDAnimations.py` | `README.md` |
| **Statistik-Seite und Admin-Dashboard** | `Hector9000/StatsServer.py`, `utils/Stats*.py`, `web/` | [`stats.md`](stats.md) |
| **Matrix-Chat-Bot** (Befehle aus dem Chat, Meldungen bei Fehlern; Einrichtung im Dashboard-Reiter „Chat“) | `utils/MatrixBot.py`, `utils/Notifier.py`, `utils/NotifySettings.py`, `utils/Watchdog.py` | [`matrix.md`](matrix.md) |
| **Ereignisse über MQTT** | `utils/Events.py`, `HectorController.py` | siehe unten |
| **Doom-Osterei** (Cocktail „Doom“ starten) | WebUI `doom/`, `js/hector9000.js` | WebUI `doom/README.md` |
| **Schlankes OS** (Raspberry Pi OS Lite, systemd, cage) | `deploy/` | [`../deploy/README.md`](../deploy/README.md), [`plans/2026-11-14-slim-os.md`](plans/2026-11-14-slim-os.md) |
| **Fertiges SD-Karten-Image** (bauen, prüfen, im Container und unter QEMU booten) | `deploy/image/` | [`../deploy/image/README.md`](../deploy/image/README.md) |
| **Firewall-Wächter für den alten Pi** (MQTT-Ports nur über `localhost`) | `deploy/sd-update/mqtt-guard.sh` | [`../deploy/sd-update/README.md`](../deploy/sd-update/README.md) |
| **CI** (Tests auf Python 3.9 und 3.11 mit Broker, ShellCheck, `visudo`, `node --check`) | `.github/workflows/ci.yml` | |
| **Kiosk über lokalen HTTP-Server** statt `file://` | WebUI `kiosk.sh` | WebUI `README.md` |

### MQTT-Ereignisse (neu)

Der Controller veröffentlicht, der `StatsRecorder` schreibt mit:

* `Hector9000/event/dose`, `event/dose_done`, `event/error`, `event/doom` (`{"seconds":…, "ts":…}`; Doom kommt vom WebUI)
* `Hector9000/event/step`: was gerade passiert (siehe Abschnitt 4c)
* `Hector9000/status/<dienst>` (retained, mit Last Will, damit ein toter Dienst als „offline“ sichtbar wird)

Vorhandene Topics (`doseDrink`, `system/reboot`, `system/kioskExit`, `LEDStrip/…`) sind unverändert. Neu: `system/setTime`
(Epoche als Text; „Uhr stellen“ des Dashboards läuft über den Controller, Antwort auf `…/setTime/return` mit `ok`/`error`).

### Umgebungsvariablen (alle optional)

`HECTOR_STATE_DIR`, `HECTOR_STATS_PORT` (8080), `HECTOR_STATS_BIND`, `HECTOR_ADMIN_PASSWORD`, `HECTOR_MQTT_HOST`,
`HECTOR_DB`, `HECTOR_SHARE_URL`, `HECTOR_SHARE_PASSWORD`, `HECTOR_EXPECT_PROCESSES`, `HECTOR_ENV_FILE` (`/etc/hector9000/hector.env`), `HECTOR_WEBUI_DIR`,
`HECTOR_MATRIX_{HOMESERVER,ROOM,TOKEN,ALLOW_HTTP,MSGTYPE}`, `HECTOR_NOTIFY_LEVEL`, `HECTOR_CONFIG` (JSON-Override
zu `conf/HectorConfig.py`), `HECTOR_SIM=1` (Hardware-Dienst ohne Hardware, nur genau `1`; Tempo mit `HECTOR_SIM_SPEED`). Beispiel: `deploy/hector.env.example` (ohne echte Werte).

## 3. Der Pi heute (Stand der letzten Prüfung)

* Raspbian 11 (Bullseye), 32-Bit, Pi 2/3, Benutzer `pi` mit passwortlosem `sudo`, Chromium 113, Python 3.9.
* Start über `start.sh` (`nohup`), kein systemd für die Backend-Prozesse. Das WebUI startet per Autostart-Eintrag und `kiosk.sh`.
* **Lokale, nicht committete Änderungen auf dem Pi** in `Hector9000/HectorServer.py`, `Hector9000/conf/database.py`,
  `Hector9000/conf/drinks.py` und `start.sh`.
  **Diese Dateien in Updates nie ändern.** Ein Konflikt mit dem Stash lässt das Update zurückrollen. Neue Dienste
  deshalb über **eigene** systemd-Units (z. B. `hector9000-stats.service`) statt über `start.sh`.
  `kiosk.sh` im WebUI darf geändert werden.
* Die Pi-Uhr geht ohne Netz falsch. Im Admin-Dashboard gibt es dafür „Uhr stellen“ (läuft über MQTT beim Controller, der als `pi` mit
  `NOPASSWD`-sudo läuft).
* Der MQTT-Broker des alten Pi ist **anonym** und lauscht auf allen Schnittstellen. Alle Hector-Programme sprechen nur mit `localhost`,
  deshalb sperrt der Wächter `hector9000-mqtt-guard` (Abschnitt 8 in `run.sh`) die Ports 1883/9001 für alles außer `lo`. Ohne den Wächter
  kann jeder im Netz Dosieren und Neustart auslösen. Im schlanken OS lauscht mosquitto nur auf `127.0.0.1`. Das Dashboard zeigt unter
  „System“, ob die Ports von außen erreichbar sind.

## 4. Wie Updates auf den Pi kommen (offline über die SD-Karte)

Der Pi war nicht verlässlich per SSH erreichbar, deshalb läuft das Update **einmalig beim nächsten Boot** von der SD-Karte.
Skript, Bauanleitung und Test stehen in [`../deploy/sd-update/`](../deploy/sd-update/README.md) (`run.sh`, `build-payload.sh`).
Kurzfassung:

1. Karte in einen Rechner stecken; die FAT-Boot-Partition (`/boot`) ist überall lesbar und beschreibbar.
2. Ordner `hector-update/` dorthin legen: `run.sh`, `Hector9000.bundle`, `Hector9000WebUI.bundle` (Git-Bundles der
   beiden Branches), `VERSION` (z. B. `backend-<sha>-webui-<sha>`), `cmdline.txt.orig` (Sicherung). Bauen mit
   `deploy/sd-update/build-payload.sh <Ausgabeordner>`.
3. In `cmdline.txt` (eine einzige Zeile!) `systemd.run=…` anhängen, das `run.sh` einmal als root startet.
4. `run.sh` stellt als Erstes `cmdline.txt` aus `cmdline.txt.orig` wieder her (nächster Boot ist normal, egal was
   danach passiert), sichert per tar-Backup, stasht lokale Änderungen, holt die Bundles, legt Dienste an und rollt
   bei Fehlern zurück. Es schreibt alles nach `hector-update/update.log` auf der Boot-Partition. Dieselbe
   `VERSION` läuft nie zweimal (`/var/lib/hector-update.done`).
5. Karte zurück in den Pi. Danach `update.log` prüfen.

Läufe bisher: **Lauf 1** (Kongress-UI, Kiosk-Autostart) erfolgreich. **Lauf 2** (LED-Animationen) war scharf gesetzt;
sein Ergebnis steht im `update.log` auf der Karte und ist noch nicht ausgewertet. **Lauf 3** (Doom, Statistik,
Ereignisse, `kiosk.sh` mit lokalem HTTP-Server, Wächter für die MQTT-Ports) ist gebaut und im Container (Debian Bullseye, Python 3.9) als Kette
Lauf 2 → Lauf 3 geprüft, aber noch nicht auf dem echten Pi ausgeführt. Was Lauf 3 zusätzlich zu den Repos tut
(Abschnitte 7 und 8 in `deploy/sd-update/run.sh`):

* legt `/var/lib/hector9000` an und eine **eigene** Unit `hector9000-stats.service` (Benutzer = Besitzer des Repos,
  Port 8080, `HECTOR_DB=<Repo>/h9k.db`); `start.sh` wird nicht angefasst;
* setzt `HECTOR_EXPECT_PROCESSES` je nach `start.sh` (ist der LED-Server dort auskommentiert, erwartet der Wächter nur
  `server,controller`);
* erzeugt das Admin-Passwort und legt eine Kopie als `hector-update/admin-password.txt` auf die Boot-Partition, damit
  man es ohne SSH lesen kann. **Die Datei nach dem Lesen löschen** (die FAT-Partition ist für jeden lesbar, der die Karte
  hat); im `update.log` steht das Passwort nicht. Auf dem Pi liegt es in `/var/lib/hector9000/admin_password` (0600);
* **Abschnitt 8:** installiert `/usr/local/sbin/hector9000-mqtt-guard` und die Unit `hector9000-mqtt-guard.service` (vor Netzwerk und Mosquitto;
  per Symlink aktiviert wie Abschnitt 7). Fehlen `nft` und `iptables`, steht im `update.log` eine Warnung (Ports bleiben offen). Wirksam ab dem
  nächsten Boot; Test der Sperre in Docker: `deploy/sd-update/test-mqtt-guard.sh`;
* braucht etwa 15 MB (Bundles) plus den Platz im Repo (Freedoom-WAD 29 MB, Wasm); die Boot-Partition muss die Bundles
  fassen, die Repos liegen auf der Root-Partition. Der zuletzt gebaute Payload liegt auf dem Rechner des Maintainers
  (`~/Documents/Hector9000-SD-Lauf3/`, mit `ANLEITUNG.txt`); er ist nicht im Repo, weil er Bundles enthält.

Nach dem Boot: `http://<ip>:8080/` (öffentlich) und `http://<ip>:8080/admin` (Login `admin`). Der Cocktail „Doom“ ist
im WebUI immer da (virtueller Eintrag, falls das Backend keinen liefert). Der Matrix-Bot wird im Dashboard-Reiter „Chat“
eingerichtet (Speicherort `/var/lib/hector9000/notify.json`, gehört dem Dienstbenutzer, siehe [`matrix.md`](matrix.md)).

Stand des Payloads: neu gebaut am 2026-11-15 mit Backend `96b376d` (Reiter „Chat“, MQTT-Wächter `mqtt-guard.sh`) und WebUI `c830fc5`,
`VERSION` = `backend-96b376d-webui-c830fc5`. Der Erledigt-Marker ist versioniert; ein älterer, schon ausgeführter Payload
läuft mit der neuen `VERSION` also noch einmal.

Das **schlanke OS** ist der andere Weg (frisch flashen, `deploy/provision.sh`, oder gleich das fertige Image aus `deploy/image/`). Es ist bisher
nur im Container (`debian:bookworm`, arm64), als System des Images im Container und unter QEMU getestet, **nicht auf echter Hardware**.

## 4a. Das schlanke OS und das Image (Stand)

* **Benutzer:** `hector` (Server, Controller, Kiosk, LED als root), `hector-stats` (Dashboard, keine Gruppen außer `video`, kein sudo, Sandbox), `mosquitto`.
* **Daten:** `/var/lib/hector9000` gehört `root` (nur Einhängepunkt); darunter `hector/` (`h9k.db`, Arbeitsverzeichnis, `hector` 0751) und `stats/`
  (`stats.db`, `admin_password`, `notify.json`, `hector-stats` 0750). Im Image ist das die eigene Partition `HECTORDATA`, eingehängt per **PARTUUID** mit
  `nosuid,nodev,noexec,nofail`. Sie wächst beim ersten Start (`hector-firstboot`) bis zum Kartenende.
* **Schreibschutz** der Systempartition: `hector-overlay on|off|status` (Wartungsmenü Punkt 8), im Image aus. Falle: `raspi-config enable_overlayfs`
  überlagert auch die Datenpartition; das Werkzeug schreibt deshalb `overlayroot=tmpfs:recurse=0`.
* **Image bauen und prüfen:** [`../deploy/image/README.md`](../deploy/image/README.md): `build-image.sh`, `check-image.sh` (statisch), `boot-test.sh` (System im
  Container), `qemu-test.sh` (Boot mit Raspberry-Pi-Kernel in QEMU).
* **Rename-Dialog der Basis abgeschaltet:** ohne `userconf.txt` blockiert `userconfig.service` (Dialog auf VT8) den Boot und verdeckt den Kiosk. Drop-in
  `deploy/image/userconfig-hector.conf` (installiert von `provision.sh --image`); `hector-firstboot` macht nach der Imager-`custom.toml` das `getty@tty1` von
  `cancel-rename` rückgängig (tty1 gehört dem Kiosk). Stand der Image-Tests: Container 66 ok, statisch 109 ok, QEMU 3 Phasen ok (54), siehe `deploy/image/README.md`.
* **Image mit eingebautem WLAN/SSH (nur auf Wunsch, 2026-11-18):** `build-image.sh --access-file DATEI` baut ein WLAN-Profil (autoconnect) und einen SSH-Login
  (sshd an, Passwort-Login, Benutzer mit `sudo` per Passwort) fest ein. **Die Datei mit den Werten liegt außerhalb des Repos** (`~/.config/hector9000-image/access.env` auf dem
  Mac des Betreibers, Vorlage `deploy/image/access.env.example`); das Repo ist öffentlich, Zugangsdaten gehören nie hinein. Ein so gebautes Image (`hector9000-ACCESS.img` im Volume
  `hector-img-work`) darf nicht weitergegeben werden. Die Prüfskripte erkennen es an `access: preset` in `/etc/hector9000/image-version`. Stand: statisch 130 ok, QEMU 3 Phasen ok;
  der WLAN-Verbindungsaufbau ist ohne Hardware **ungetestet**. Details: `deploy/image/README.md`, Abschnitt „Variante mit eingebautem WLAN und SSH-Login“.
* **Sudo:** nur Neustart, Kiosk/Dienste neu starten, `date -u -s @<10 Ziffern>` (Uhr stellen über den Controller), Passwort anzeigen (als `hector-stats`),
  `hector-overlay status|on|off`. Ein Test (`tests/test_DeployLayout.py`) hält Skripte, Units, sudoers und Pfade im Gleichlauf.
* **Restrisiko, bewusst nicht behoben:** MQTT hat keine Absender-Prüfung. Wer den Broker erreicht (im schlanken OS nur lokale Prozesse), kann „Uhr stellen“ mit
  plausiblem Wert und Neustart auslösen. Zugriffsrechte pro Benutzer bräuchten Zugangsdaten auch im Browser (Websocket 9001).

## 4b. Auto-Update, Kennwort, LED (2026-12-26)

* **Das schlanke Image läuft auf echter Hardware** (Pi 3 Model B, 64-Bit): Server, Controller, Statistik und Kiosk laufen. SSH-Zugang per Schlüssel
  (Benutzer aus der `access.env` des Betreibers), IP per DHCP; Hostname `hector9000.local`.
* **Auto-Update:** `deploy/hector-update` + `hector-update.timer`, siehe [`../deploy/README.md`](../deploy/README.md) („Auto-Update“). **`master` ist damit
  Produktion:** erst auf `feature/…` pushen, CI abwarten, dann nach `master`. Tests: `tests/test_HectorUpdate.py` (braucht Linux, `flock`).
* **Kennwort für das Einstellungsmenü:** `SETTINGS_SHA256` in `/etc/hector9000/display.conf` -> `hector-kiosk-session` -> `kiosk.sh` -> `?lock=`. Nie ins Repo.
* **LED-Dienst** stürzte in einer Schleife ab: Adafruit-Blinka 10 braucht `gpiod`, installiert es aber nicht selbst. Steht jetzt in `requirements-bookworm.txt`.
* **Mauszeiger:** Der HDMI-Anschluss meldet sich per CEC als Zeigegerät, `cage` zeigt deshalb dauerhaft einen Zeiger. `deploy/udev/90-hector-input.rules` blendet
  das Gerät aus; die WebUI zeigt den Zeiger nur, solange eine echte Maus bewegt wird.
* **LED:** Der Streifen hat 45 LEDs je Strang (15 unten, 30 oben, zwei Stränge parallel). Eingestellt auf dem Gerät in `/etc/hector9000/config.json`
  (`{"ws2812": {"count": 45, "base": 15}}`), im Repo stehen weiter 15/5. Farbe je Getränk: `"color"` in `conf/drinks.py`. Ist das Getränk fertig, läuft
  20 s Party; nach `party_after_seconds` (30) ohne Berührung Zufalls-Party, dabei läutet alle `bell_seconds` (30 bis 240, zufällig, manchmal gleich zweimal) die Glocke, auch die ganze Nacht
  (`bell_hours` 0; ein Wert > 0 beendet das so viele Stunden nach der letzten Berührung). `LEDStrip/calm` = `1` (Knopf in der UI, retained) schaltet alles Blinken und das Läuten ab.
  Blinken bleibt absichtlich unter 3 Wechseln pro Sekunde (Epilepsie).
* **Getränke-Statistik live in der Nextcloud:** `HECTOR_SHARE_URL` in `/etc/hector9000/hector.env` (nur auf dem Gerät; wer den Link hat, kann schreiben)
  -> `utils/StatsShare.py`, Details in [`stats.md`](stats.md). Aufzeichnung übersteht Stromausfall (`synchronous=FULL`) und einen Neustart des Dienstes
  mitten im Getränk (Broker hebt die Ereignisse auf: QoS 1, dauerhafte Sitzung `HectorStats`).
* **Übersetzungsleiste im Kiosk:** per Chromium-Richtlinie aus (`deploy/chromium/hector.json` -> `/etc/chromium/policies/managed/`).
* **IPv6:** Im WLAN des Geräts ist IPv6 tot, `pip` hing pro Verbindung bis zum Timeout. `provision.sh` bevorzugt deshalb IPv4 (`/etc/gai.conf`).

## 4c. Abbruch und Live-Status (2026-12-26)

* **`Hector9000/abort` stoppt die Flüssigkeit sofort.** `HectorServer` hat dafür einen zweiten MQTT-Client mit eigenem Thread (`HectorServerLive`): Er schaltet
  selbst die Pumpe aus und schließt das offene Ventil (die Flaschen stehen unter Druck), auch wenn der Hauptthread gerade an der Waage hängt.
  „Pumpe an, Ventil auf“ und der Abbruch laufen unter derselben Sperre (`HectorHardware._lock`, schützt auch den I2C-Bus). Sie darf **nie** während
  `sleep` oder einer Waagenmessung gehalten werden, sonst wartet der Abbruch.
* **Danach fließt nichts mehr**, bis ein neues Getränk beginnt (`Hardware/drink_start`). Der Controller schickt das erste `valve_dose` erst nach der Antwort
  `drink_start/return`. Zu welchem Getränk ein Abbruch gehört, steht als Kommentar in `HectorRemote`. Ein Abbruch gilt auch für schon bestellte, noch
  wartende Getränke. Ohne Verbindung für den Abbruch wird nicht ausgeschenkt.
* **Reinigen und Trocknen** laufen über `HectorHardware.flush()` und halten beim Abbruch genauso sofort an. Ein Auftrag sind zwölf Nachrichten mit
  demselben Zeitstempel (`time.monotonic()`, "Ventil,Zeit"): Der Server überspringt alles, was vor dem letzten Abbruch bestellt wurde. Knopf dafür: „Stopp“
  in den Einstellungen. Er schickt zusätzlich `closeAllValves`, denn „Alle Ventile öffnen“ schaltet keine Pumpe ein und wird vom Abbruch nicht beendet.
* **Ohne lebende Waage wird nicht ausgeschenkt.** Fehlt dem HX711 Strom oder Kabel, liegt DOUT dauerhaft auf 0 und jede Messung sähe wie exakt 0 g aus
  (so sah es am 2026-12-26 auf Hector aus, dort waren aber nur Takt und Daten vertauscht, siehe Abschnitt 7). `conf/hx711.py` erkennt das und wirft `ScaleError`, bevor Pumpe oder Ventil
  angehen; das Getränk endet als `failed`. Prüfen ohne Flüssigkeit: `mosquitto_pub -t Hector9000/Hardware/scale_readout -m true`, die Antwort muss rauschen.
* **Jede Dosierung endet mit Pumpe aus und Ventil zu**, auch bei einem Fehler. Ergebnis (`HectorAPI.dose_result`): `ok`, `timeout`, `aborted`, `arm`, `error`
  (Waage, Ventil), `offline` (Dienst antwortet nicht). Bei `error` und `offline` endet das Getränk mit `failed`, sonst kommt die nächste Zutat.
  Kam gar nichts ins Glas, ist es ebenfalls `failed` (früher `partial`), ohne Party und Glocke.
* **Eine tote Waage** meldet sich nach 1 s (`hx711.ScaleError`). Der Dienst startet trotzdem, jede Dosierung endet dann mit `error`.
* **Live-Status:** `event/step` (Phasen `arm_out`, `pour`, `poured`, `aborted`, `arm_in`, `end`; Format in `utils/Events.py`) und `Hardware/valve_dose/progress`, etwa
  zweimal pro Sekunde. `arm_in` und `end` kommen, wenn der Arm wirklich fährt bzw. drin ist. Fortschritt steht absichtlich nicht im Log (SD-Karte).
* `get_positions` liefert die Belegung, mit der dosiert wird. `set_position` (Einstellungen → „Flaschen & Wartung" → Flasche antippen) ändert die Belegung sofort, ohne Neustart. Eine Änderung direkt in der Datenbank (auch `set_servo`) gilt erst nach einem Neustart des Controllers.
* Server und Controller verbinden sich nach einem Neustart des Brokers jetzt selbst neu (`loop_forever`), vorher hingen sie bis zum nächsten Neustart.
* **Auf dem Gerät noch nicht erprobt** (nur mit nachgebauter und simulierter Hardware): Nachlauf aus dem Schlauch nach dem Schließen, Verhalten der echten Waage mit zwei Threads.

### Leeres Glas vor dem Mixen (2026-12-27)

`utils/GlassWatch.py`, im `HectorServer`. Jede Dosierung tariert mit Glas, deshalb wird hier das Gewicht **ohne** Tara benutzt (`scale_steady`).
Im Leerlauf (5 s nach dem letzten Auftrag) schaut der Server alle 2 s auf die Waage und lernt die leere Fläche: das niedrigste ruhige Gewicht.
Dabei schreibt er **nichts** ins Log, denn `hector-update` hält jede Zeile dieses Dienstes für Arbeit.

* **Ohne Becher fließt nichts.** Ein Gast hielt den Becher hoch, die Waage sah nichts, nach „Ja, weiter“ kam die ganze Zutat noch einmal. Deshalb gilt im Zweifel
  „kein Becher“. `valve_dose` prüft vor jeder Zutat und bei jeder Messung (`GlassWatch.gone`, weniger als 3 g über der leeren Fläche), auch wenn „Glas prüfen“
  oder „Becher-Stopp“ aus ist: Ergebnis `jump`, Phase `cup`. `go` am leeren Platz führt sofort wieder dorthin, ohne zu pumpen.
* Vor dem Mixen fragt der Controller `Hardware/glass_check`. `none` (weniger als 4 g über der leeren Fläche) und `full` (der letzte Drink steht unberührt da)
  halten an: Phase `glass`, höchstens 90 s, dann endet der Drink als `aborted`. Zwei gute Messungen starten ihn von selbst, `dose_resume` mit `go` nur bei `full` und `heavy`.
* `heavy`: Ein Becher steht da, aber mit Eis oder einem Rest darin, sodass der Drink nicht mehr hineinpasst. Der Controller fragt dazu
  `Hardware/glass_over` (Gramm auf der leeren Fläche bei der letzten Prüfung) und hält an, wenn es mehr sind als
  `CUP_ML − CUP_SPARE_ML − Drinkmenge + CUP_G` (400 − 30 − 200 + 60 = 230 g bei einem 200-ml-Drink; 1 g Eis zählt wie 1 ml). Nur mit geeichter
  Waage (`scale_ref`), sonst wird nicht geschätzt. Das Leergewicht des Bechers ist geraten, deshalb gilt `go` („Trotzdem mixen“) auch hier.
  Die Oberfläche fragt vor der Auswahl nach dem Eis (`js/guest.js`), weil es vor dem Drink in den Becher muss.
* Steht schon beim Start des Dienstes (oder eine halbe Stunde lang) ein Becher da, gilt er als leere Fläche: `none`. Kurz hochheben genügt, dann stimmt sie.
* Kommt ein Becher, nachdem die Pumpe 1,5 s lief und nichts gewogen wurde, gilt die Zutat als eingegossen: lieber zu wenig als doppelt.
* Nur geschätzt (`heavy`): ob ein mitgebrachtes Glas schon etwas enthält. Schwelle und Rauschen sind an der echten Waage nicht geprüft.

### Becher-Stopp beim Mixen (2026-12-28)

`utils/CupWatch.py`, benutzt von `HectorHardware.valve_dose`. Das Gewicht wird ohne Tara verfolgt, deshalb fällt auch ein Becher auf, der zwischen zwei
Zutaten verschwindet. Fällt es um mehr als 20 g oder steigt es schneller, als eine Pumpe liefern kann (40 g/s plus 20 g), gehen Pumpe und Ventil sofort zu,
Ergebnis `jump`. Eine Messung dauert etwa 0,6 s, so lange kann es bis zum Stopp dauern.

* Der Controller sendet dann die Phase `cup` (alle 4 s wiederholt) und läutet jedes Mal die Glocke, bis jemand antwortet. `dose_resume` mit `go` tariert neu und dosiert nur den Rest der Zutat. Ohne Antwort endet der
  Drink nach 150 s als `aborted`, gepumpt wird bis dahin nichts.
* Gezählt wird, was vor dem Sprung im Becher war. Was in der letzten halben Sekunde noch lief, kommt also obendrauf.
* Schwelle: Einstellungen am Display („Becher-Stopp“) oder `Hector9000/set_cup_stop` mit `0` (aus), `10`, `20`, `40`.
* Nicht erkennbar: ein Becher, der schon vor der ersten Zutat (während der Arm ausfährt) verschwindet, und einer, der verrutscht, ohne dass sich das Gewicht ändert.
* Nur simuliert geprüft: ob die echte Plattform beim Pumpen ruhig genug für 20 g ist.

### Füllmenge: Eichung und rechtzeitiger Stopp (2026-12-28)

Anlass: Becher mit fast 0,4 l bei 200-ml-Rezepten.

* **Eichung am Display** (Einstellungen → „Waage eichen“): `Hector9000/scale_calibrate` mit `empty` (nichts auf der Waage), dann mit den Gramm (100 bis 2000), die
  dort stehen. Antwort auf `/return`: `step` = `empty`, `done` (`shown`: was die Waage vorher angezeigt hätte) oder `failed` (`reason`). Der Wert steht als `scale_ref`
  in `h9k.db`, gilt vor `hx711.ref` und geht retained auf `Hardware/scale_ref` an den Server. Erlaubt ist ein Viertel bis das Vierfache von `hx711.ref`.
* **Stopp:** `valve_dose` rechnet aus dem Fluss aus, wann die Menge erreicht ist, und stoppt die Pumpe dann, statt zwei Messungen darüber abzuwarten. Danach misst sie einmal
  nach (0,3 s nach dem Schließen) und merkt sich je Ventil den Nachlauf und den Fluss, nur bis zum Neustart des Dienstes. Das Ist in der Statistik enthält den Nachlauf jetzt.
* Nur simuliert geprüft (5 bis 30 ml/s).
* **Überlaufschutz** (0,4-l-Becher): Ein Drink bringt höchstens `FULL_G` = 330 g zusätzlich in den Becher, gezählt über alle Zutaten ab dem Gewicht vor der ersten
  (auch was ungewogen nachlief). Ist das erreicht, endet die Zutat mit `full` und der Drink ohne „Weiter“ als `partial`. Was vorher im Becher war (Eis, Rest), zählt hier nicht.
* Ohne Waage: Läuft ein Ventil doppelt so lange wie beim letzten Mal für diese Menge nötig (plus 5 s), endet die Zutat als `timeout` (Display fragt nach der Flasche).
  Nach 150 s offenen Ventilen je Drink ist Schluss (`full`). Der gelernte Fluss gilt nur bis zum Neustart des Dienstes; die echte Fördermenge ist nicht gemessen.

### Zutaten und Positionen (Stand 2026-12-26)

Angeschlossen: 1 Grenadine, 2 Rum, 3 Wodka, 4 Gin, 5 Tequila, 7 Zitronensaft, 8 Tonic, 9 Mate, 10 Ginger Ale, 12 Orangensaft. **6 und 11 sind leer.**
Leer heißt `Code = ''` in `h9k.db`/`Servos`; die Zeile muss bleiben, denn der Listenplatz ist die Ventilnummer. In `conf/drinks.py` darf ein Name mehrfach
stehen: Es gilt das erste Rezept, dessen Zutaten alle angeschlossen sind. So kommen die Originale (Ginger Beer, Limette, Ananas) von selbst zurück, sobald
sie wieder angeschlossen sind. Jeder Name behält seine Nummer, auch wenn andere Drinks mit ihrer Flasche von der Karte gehen.
Ohne Zitronensaft und mit Ananassaft gibt es alle 14 Drinks weiter (`Kyjiw Mule` und `Gin and Sin` haben dafür ein eigenes Rezept).

### Film zum „Don Hector" (`bell_stroke`)

„Don Hector" ist kein Drink, nur ein Knopf im Menü der Oberfläche: Das Display spielt einen Film und sagt jeden Glockenschlag kurz vorher an (`Hector9000/bell_stroke`, `{"in", "next"}` in ms, nie retained).
`HectorServer` nimmt das selbst an und schlägt in einem eigenen Thread, damit der Abbruch frei bleibt; während der Dienst sonst etwas tut, wird nicht geschlagen.
Der Film liegt in der Oberfläche (`media/don-hector.mp4`). Ein anderer lässt sich unter `/admin` → Einstellungen hochladen und ersetzt ihn, er steht dann als `film.mp4` neben `stats.db` und geht nur an das
Display derselben Maschine. Dort lässt sich die Glocke auch in ms verschieben. `FINGER_STEPS_S` (Tempo des Servos) ist aus `ping()` abgeleitet, nicht gemessen.

### Wartung: ein Auslass von Hand (`pumpValve`)

Einstellungen → „Flaschen & Wartung" → „Pumpen" neben der Position. Die Oberfläche sendet `Hector9000/pumpValve` mit 1..12 (nie retained), `HectorServer`
nimmt das selbst an (nicht der Controller), fährt den Arm nach vorn, schließt alle anderen Ventile, öffnet dieses und pumpt bis `Hector9000/abort`, höchstens `PUMP_S` = 30 s.
`pumpValve/return` meldet `on` und `off` (`ok`, `aborted`, `busy`, `error`). Ein Auftrag, der länger als 3 s warten musste, wird verworfen.
`on` kommt erst, wenn der Arm vorn ist; meldet der Sensor das nicht, wird nicht gepumpt (`error`). Nach `off` tropft es noch `PUMP_DRIP_S` = 1 s ab,
dann fährt der Arm zurück, auch nach Stopp oder Fehler. Die Waage wird nicht gebraucht. Verlassen der Ansicht stoppt ebenfalls.

### Offen, gesperrt, aus und der Matrix-Bot (2026-12-28)

Der Controller führt den Zustand (`set_service`, `event/service` retained, Datenbank-Einstellung `service`) und lehnt
Bestellungen ab, wenn er nicht `open` ist. Display (`js/service.js`), LED-Streifen und Chat richten sich danach. Steht noch
nichts in der Datenbank (`null`), meldet das Display einmal, was es selbst gespeichert hatte: eine Sperre von früher bleibt.
**Außer Betrieb** (2026-12-29, `fault` in `event/service`, Datenbank-Einstellung `fault`) ist gesperrt plus „Out of order atm“
auf dem Display, bis jemand entsperrt. Von Hand: Einstellungen, `!defekt`. Von selbst (`HectorController._judge_drink`):
Hardware-Dienst verstummt mitten im Drink oder antwortet zweimal nicht (außer beim Reinigen), Waage nach einem Fehler tot
oder ein Ventil geht nicht zu, Arm/Waage/Ventil stören bei zwei Drinks in Folge, Prozess `server` fehlt über eine Minute
(`StatsApp.server_gone`). Läuft der Controller selbst nicht, zeigt das Display den Bildschirm von sich aus. Nicht kritisch:
leere Flasche, Becher bewegt, fehlt oder zu voll, CPU warm, Netzteil schwach.
Der Bot (`utils/MatrixBot.py`, Thread in `StatsServer.py`) ist in [`matrix.md`](matrix.md) beschrieben. Raum:
`#hector9000:matrix.c3re.de` (öffentlich, unverschlüsselt, offen für andere Homeserver; private Räume verschlüsselt dieser
Server zwangsweise, dort könnte der Bot nichts lesen). Raumversion 12: Der Ersteller hat alle Rechte, steht aber nicht in
`m.room.power_levels`. Der Token liegt nur auf dem Pi in `notify.json`. Dort steht
die Mindest-Stufe auf `warning` und die Nachrichtenart auf `m.text`: leere Flaschen und Probleme sollen in den Raum (Wunsch des
Betreibers), und bei `m.notice` klingelt bei den meisten niemand. Was wie oft kommt, steht in `matrix.md`.

## 5. Regeln und Entscheidungen

* **GitHub in beide Richtungen aktuell halten:** zu Beginn `git fetch --prune`, Upstream vergleichen, fremde oder
  uncommittete Arbeit nicht überschreiben; fertige Änderungen in nachvollziehbaren Commits speichern und sofort pushen;
  zum Schluss fetchen und Gleichstand prüfen.
* **Keine Secrets im Repo:** `hector.env`, `admin_password`, `*.db` und `/stats.db*` stehen in `.gitignore`. Die Beispiel-Datei
  `deploy/hector.env.example` hat nur Platzhalter.
* **Kiosk ohne `--allow-file-access-from-files`:** `kiosk.sh` startet einen lokalen Webserver (nur `127.0.0.1`, Port ab 8765)
  und öffnet die UI von dort. Das Flag gibt es nur noch im `file://`-Fallback (kein `python3`, alle Ports belegt), mit WARNING im Log.
  Grund: Mit dem Flag kann jedes Skript, das je im Kiosk läuft, lokale Dateien lesen. Passend dazu werden Getränke- und
  Zutatennamen im WebUI mit `escapeHtml()` ausgegeben (kein rohes `innerHTML`).
* **Doom:** Engine `cloudflare/doom-wasm` (Commit `65e0d3ae…`, GPL-2.0, Emscripten 3.1.64) mit Freedoom Phase 1.
  `startup_delay` muss 2000 bleiben (bei 0 laufen die Tics nie). `-warp` nicht benutzen (startet ein kaputtes Spiel);
  stattdessen läuft nach dem Start ein Auto-Menü. Wasm/WAD/Config lädt `doom.js` selbst per XHR (Emscripten 3.1.64 hat im
  `file://`-Zweig vertauschte Promise-Parameter). Ein virtueller „Doom“-Button erscheint immer, wenn das Backend keinen
  Doom-Drink liefert (`?nodoom` schaltet ihn ab). Genaue Prüfsummen und Bauanleitung: WebUI `doom/README.md`.
* **Statistik/Admin:** Basic-Auth mit Benutzer `admin`; Passwort aus Umgebung oder Datei. Gefährliche Aktionen
  (Neustart, Ventile, Uhr stellen …) werden **während einer Dosierung abgelehnt**. Der Alkohol-Wert ist nur eine Schätzung.
  Ein Sicherheitsreview (2026-11-15) hat zu Korrekturen geführt: negatives `Content-Length` (Speicher-DoS ohne Login),
  Verbindungslimit samt Gesamtfrist pro Anfrage, globales Login-Limit (nimmt bekannte Geräte aus), Zeilen-Obergrenzen
  je Tabelle, Obergrenze für Chat-Meldungen aus MQTT, Uhr-Bereich in der sudoers-Regel, Schutz in `migrate-data.sh`
  gegen Symlinks im Archiv und im Statusverzeichnis, kein Secret mehr in der Kiosk-Umgebung. Danach: eigener Benutzer `hector-stats`
  (Punkt 9 des Reviews erledigt), `root` folgt keinen Links in Ordnern der Dienstbenutzer, Datenpartition per PARTUUID. **Offen** (siehe unten):
  Klartext-HTTP (`HECTOR_ADMIN_REMOTE=0` im Fremdnetz).
* **Benachrichtigungen:** Dedup 3600 s, Warteschlange 50, Backoff, Nachrichten älter als 6 h werden verworfen.
* **Sprache:** Docs im Backend (`docs/`, `deploy/`) auf Deutsch, READMEs im WebUI und das Top-Level-README auf Englisch.

## 6. Tests

Backend (mit lokalem MQTT-Broker für die älteren Tests; ohne Broker laufen nur die neuen):

    python -m pytest tests -q                       # alle; die Broker-Tests brauchen Mosquitto auf localhost:1883
    python -m pytest tests/test_Stats.py tests/test_StatsServer.py tests/test_Notifier.py tests/test_NotifySettings.py \
        tests/test_Watchdog.py tests/test_ControllerEvents.py tests/test_HectorConfig.py \
        tests/test_HectorSystem.py tests/test_DeployLayout.py tests/test_Abort.py       # ohne Broker

`tests/test_Abort.py` prüft den Abbruch mit der echten `HectorHardware` auf nachgebauten Pins (alle Wettläufe, Pumpe aus und Ventil zu in unter 0,2 s).
`tests/test_DoseFlow.py` lässt Server (simuliert) und Controller als Prozesse laufen und spielt die UI; es braucht den Broker und etwa 30 s.

Die CI (`.github/workflows/ci.yml`) führt beides auf Python 3.9 und 3.11 aus (Mosquitto wird dort installiert) und prüft Shell-Skripte
(`bash -n`, ShellCheck), die sudoers-Datei (`visudo -cf`) und die JavaScript-Dateien des Dashboards (`node --check`). Das ältere
`python-app.yml` stammt vom Upstream und ist unverändert.

WebUI: Beim Öffnen von `Main.html?testing` läuft die UI ohne MQTT mit Testdaten. Doom und die HTML-Escapes wurden mit
Playwright (Chrome, Touch) über `http://127.0.0.1` ohne Chromium-Flag geprüft. Das `kiosk.sh` wurde mit einer Chromium-Attrappe
geprüft (normaler Start und Exit-Flag, belegter Port, alle Ports belegt, SIGTERM, Browser-Absturz mit Neustart).

Bash-Tests dürfen den Marker `hector9000-kiosk-profile` nicht wörtlich in der eigenen Kommandozeile haben, sonst trifft
das `pkill -f` des Kiosk-Skripts den Test selbst.

## 7. Offen

1. **Hardware-Erprobung**: schlankes OS auf echtem Pi (PCA9685, HX711, GPIO, WS2812, `cage` + Chromium, Bootzeit, RAM).
2. **Doom auf dem Pi (32-Bit-ARM, Chromium 113)**: bisher nur im Desktop-Chrome geprüft (auch bei 6-facher CPU-Drosselung).
   Ton ist aus (`-nosound`; `?sound` schaltet ihn ein). Kosmetik: FRAGS statt ARMS in der Statusleiste und kurz
   „Player 4 left the game“.
3. **Lauf 2 auswerten, Lauf 3 ausführen** (siehe Abschnitt 4).
4. **Waage auf Hector (2026-12-26, gelöst):** Takt und Daten sind an dieser Maschine andersherum verdrahtet als im Standard (Takt Pin 31, Daten Pin 29).
   Das steht in `/etc/hector9000/config.json` (`"hx711": {"CLK": 31, "DAT": 29}`), nicht im Code. Mit den Standard-Pins sieht die Waage wie tot aus.
   Etwa 1 % der Einzelmessungen ist gestört, deshalb nimmt `read_average` den Median. Offen: Eichung (`ref`) mit bekanntem Gewicht prüfen, erster Ausschank und Abbruch.
   Der Pi meldete außerdem mehrfach Unterspannung (`throttled=0x50000`): Netzteil prüfen.
   `/etc/systemd/system/hector-kiosk.service.d/zz-debug.conf` (Chromium-Debug-Port 9222, nur lokal) stammt nicht aus dem Repository.
   Der alte Workflow „Hector9000Test" ist auf `master` rot (`setup.py develop` ohne setuptools auf Python 3.13); maßgeblich ist „CI".
5. **Anonymer MQTT-Broker** auf dem alten Pi (Abschnitt 3).
6. `requirements.txt` und `setup.py` sind veraltet (siehe `deploy/requirements-bookworm.txt`); die WebUI-Klon-URL im
   Provisionierungsskript zeigt auf `koljasagorski/Hector9000WebUI`, Branch `feature/congress-design`. Ist das Repo privat,
   schlägt der Klon fehl.
7. Matrix-Bot: Die Einstellungen (Homeserver, Raum, Token, Stufe, Typ) und „Raum beitreten“ gibt es im Dashboard-Reiter
   „Chat“, gespeichert in `notify.json` im Zustandsordner (Vorrang vor `hector.env`). Befehle: Abschnitt 4c.
8. **Sicherheit, noch offen:** Das Admin-Dashboard läuft über Klartext-HTTP und ist standardmäßig aus dem Netz erreichbar
   (`HECTOR_ADMIN_REMOTE=0` + SSH-Tunnel oder TLS-Proxy davor). Die Sperre der MQTT-Ports auf dem alten Pi greift erst mit Lauf 3 (nächster Boot).
   Ein Pi mit eigenem Benutzer pro Dienst (Image) ist nur im Container/QEMU geprüft.
9. Linear (Team KOL) wurde in dieser Arbeit nicht gepflegt (die Verbindung brauchte eine Anmeldung).
