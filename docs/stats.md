# Statistik-Seite und Admin-Dashboard

Ein kleiner Dienst neben Server, Controller und LED-Server: `Hector9000/StatsServer.py`.
Er hört auf MQTT, schreibt alles in eine SQLite-Datei (`stats.db`) und liefert zwei Webseiten.

    MQTT  ->  StatsRecorder  ->  stats.db  ->  HTTP (Port 8080)
                                  |
                     Watchdog --> Notifier --> Matrix-Chat (optional, siehe matrix.md)

| Adresse | Zweck | Login |
|---|---|---|
| `http://<hector>:8080/` | **öffentliche Statistik**: Zahlen, Rekorde, Diagramme, Live-Anzeige | nein, nur lesen |
| `http://<hector>:8080/admin` | **Admin-Dashboard** | ja (HTTP Basic, Benutzer `admin`) |
| `/api/stats` | dieselben Daten wie die öffentliche Seite als JSON | nein |
| `/api/admin/overview`, `/api/admin/export?table=…` (CSV), `POST /api/admin/action` | Admin-API | ja |
| `/healthz` | `ok`, für Überwachung | nein |

Die öffentliche Seite zeigt **keine** Fehlertexte, IP-Adressen oder Systemdetails, nur Zähler.

## Starten

    python3 Hector9000/StatsServer.py            # echter Betrieb (braucht den MQTT-Broker)
    python3 Hector9000/StatsServer.py --demo     # Fake-Daten, kein MQTT, zum Ansehen der Seiten

Im schlanken OS startet `deploy/systemd/hector-stats.service` den Dienst, als eigener Systembenutzer `hector-stats`
(keine Gruppen außer `video`, kein sudo, Sandbox: `ProtectSystem=strict`, nur `/var/lib/hector9000/stats` beschreibbar,
`NoNewPrivileges`, keine Capabilities). Der Dienst ruft nur zum Lesen andere Programme auf (`vcgencmd`, `git`, `systemctl show`): Neustart, „Kiosk beenden“ und „Uhr
stellen“ gehen als MQTT-Nachricht an den Controller. Auf dem alten Pi
(`start.sh` darf nicht angefasst werden) gibt es dafür eine eigene Unit, siehe
[HANDOVER.md](HANDOVER.md) und [`deploy/sd-update/README.md`](../deploy/sd-update/README.md).

## Umgebung (alles optional)

| Variable | Standard | Bedeutung |
|---|---|---|
| `HECTOR_STATE_DIR` | `.` | hier liegen `stats.db`, `admin_password` und `notify.json`; im schlanken OS `/var/lib/hector9000/stats` (setzt die Unit; nicht in `hector.env` eintragen, das würde sie überschreiben) |
| `HECTOR_STATS_PORT` / `HECTOR_STATS_BIND` | `8080` / `0.0.0.0` | Port und Adresse |
| `HECTOR_ADMIN_PASSWORD` | erzeugt | sonst wird einmalig ein Passwort erzeugt und in `$HECTOR_STATE_DIR/admin_password` gespeichert (Rechte 0600). Ein selbst gesetztes Passwort sollte mindestens 12 Zeichen haben (sonst Warnung im Log) |
| `HECTOR_ADMIN_REMOTE` | `1` | `1`: `/admin` ist aus dem Netz erreichbar. `0`: nur von diesem Gerät aus (`127.0.0.1`), z. B. per `ssh -L 8080:localhost:8080 hector@<pi>`. Die öffentliche Seite bleibt immer offen |
| `HECTOR_MQTT_HOST` | `localhost` | Broker |
| `HECTOR_DB` | `$HECTOR_STATE_DIR/h9k.db`, dann `./h9k.db` | Hardware-DB, wird nur gelesen (Flaschennamen); im schlanken OS `/var/lib/hector9000/hector/h9k.db` |
| `HECTOR_EXPECT_PROCESSES` | `server,controller,led` | Prozesse, die der Watchdog erwartet (`""` = nicht prüfen) |
| `HECTOR_ENV_FILE` | `/etc/hector9000/hector.env` | `KEY=VALUE`-Datei, ergänzt die Umgebung (bereits gesetzte Werte gewinnen) |
| `HECTOR_SHARE_URL`, `HECTOR_SHARE_PASSWORD` | – | Live-Kopie der Getränke-Statistik in einem freigegebenen Nextcloud-Ordner, siehe unten |
| `HECTOR_MATRIX_*`, `HECTOR_NOTIFY_LEVEL` | – | Chat-Bot, siehe [matrix.md](matrix.md). Lässt sich auch im Dashboard (Reiter „Chat“) einstellen; das Gespeicherte (`notify.json` im Zustandsordner) hat dann Vorrang |

Das erzeugte Admin-Passwort steht in `admin_password`. Es gehört **nicht** ins Repository
(`.gitignore` schließt die Datei aus).

## Live-Kopie in der Nextcloud

Öffentlicher Link eines Ordners mit dem Recht „Bearbeiten“, z. B. `HECTOR_SHARE_URL=https://cloud.example.org/s/abc`. Der Link ist ein
**Geheimnis** (wer ihn hat, kann schreiben und löschen) und gehört nur in `/etc/hector9000/hector.env`. Danach `sudo systemctl restart hector-stats`.

| Datei | Inhalt |
|---|---|
| `getraenke.csv` | jedes Getränk: Beginn, Ende, Status, gemessene Menge, Dauer, Zutaten, was nicht dosiert wurde; hinten: Zeit bis zur ersten Zutat, wo und wann abgebrochen |
| `zapfungen.csv` | jede einzelne Zapfung: Platz, Soll, Ist, Dauer, erster Tropfen, Ergebnis |
| `zutaten.csv` | was je Getränk aus welcher Flasche kam |
| `tage.csv` | eine Zeile je Tag: Getränke, Menge, Zapfungen, Bedienung, Doom, Laufzeit, Temperatur, WLAN, Störungen, … |
| `messwerte.csv` | Zustand des Pi je volle Stunde (Mittel und Spitzen, 30 Tage) |
| `ereignisse.csv` | Starts, Reinigungen, Updates, Doom und die Bedienung des Displays |
| `stoerungen.csv` | Zeit, Quelle und Stufe jeder Störung; den Text nur bei Dosierfehlern, alles andere bleibt auf dem Gerät |
| `statistik.json` | dieselben Zahlen wie `/api/stats` |
| `Readme.md` | Zusammenfassung: Rangliste, zuletzt, Flaschen, Abende, Meilensteine, Display; Nextcloud zeigt sie über der Dateiliste |

Geschrieben wird 2 s nach Beginn und Ende jedes Getränks und nach jeder Zapfung (`utils/StatsShare.py`), aber nur Dateien, deren Inhalt neu ist.
Ohne Getränk gibt es alle 15 Minuten ein Lebenszeichen (`Readme.md`, `statistik.json` und was sich sonst geändert hat), einmal am Tag geht alles neu
hinauf. Dauert ein Abgleich lange (sehr viele Zeilen, langsames Netz), pausiert er danach viermal so lange. Das Original bleibt `stats.db`: ohne Netz
geht nichts verloren, der nächste Abgleich (jede Minute ein Versuch) enthält alles. Ein defekter Datensatz wird zu einer Zeile „defekter Eintrag“, eine
Datei, die sich nicht bauen lässt oder in der Cloud gerade geöffnet ist, hält die anderen nicht auf. Beginnt die Datenbank neu (neue SD-Karte), werden
vorhandene Listen in `archiv-<Zeit>-…` umbenannt statt überschrieben. Die CSV-Dateien haben Semikolon und BOM, Excel öffnet sie direkt.
Ob der Abgleich klappt, steht im Dashboard unter „System“, der Link selbst nirgends.

## Was aufgezeichnet wird

| Was | Woher | Tabelle | bleibt |
|---|---|---|---|
| jedes Getränk: Beginn, Ende, Status, Menge, Dauer, Plan, Zeit bis zur ersten Zutat, bei Abbruch Zutat und Sekunde | `event/dose`, `event/dose_done` | `doses` | 20 000 |
| jede Zapfung: Schritt, Platz, Soll, Ist (Waage), Dauer, erster Tropfen, Ergebnis | `event/step` (`poured`) | `pours` | 100 000 |
| was aus den Flaschen kam | berechnet am Ende des Getränks | `ingredient_use` | 100 000 |
| Störungen | `event/error` | `errors` | 5 000, 1 Jahr |
| Start, Einschalten, Reinigen, Trocknen, Ventile, Doom, Updates, Admin-Aktionen | MQTT und der Dienst selbst | `events` | 5 000, 1 Jahr |
| Bedienung des Displays: gestartet, geweckt, Getränk angesehen, zurück, bestellt (mit Bedenkzeit), abgebrochen, geblättert, Sprache, Farbschema, LED-Modus, ohne Blinken, Einstellungen, falsches Kennwort, Glocke | `event/ui` | `ui_events` | 20 000 |
| Glocke von Hand oder Party | `Hector9000/ring` | nur Zähler | immer |
| jede Minute: Temperatur, Last, Speicher, Karte, Drosselung | `/proc`, `/sys`, `vcgencmd` | `samples` | 30 Tage |
| jede Minute: WLAN-Signal, Netzverkehr, auf die SD-Karte geschriebene Bytes, CPU-Takt, Kernspannung, freier Speicher | `/proc`, `/sys`, `vcgencmd` | `vitals` | 30 Tage |
| Zähler je Tag und Art (Getränke, ml je Zutat, Zapfungen, Ereignisse, Störungen, Bedienung je Stunde, Laufzeit, Unterspannung, Abstürze von Diensten, …) | alles oben | `counters` | immer |

**Keine Personendaten:** Vom Display kommen nur bekannte Aktionen mit höchstens 100 Zeichen (Name des Getränks, gewählte Einstellung). Was jemand eintippt,
wird nicht übertragen und nicht gespeichert, auch kein falsches Kennwort.

* **Gemessen statt geplant:** Gebucht wird, was die Waage gesehen hat, auch bei Abbruch und Zeitlimit. Hat die Waage nichts gemeldet, zählt eine
  gelungene Zapfung mit der geplanten Menge, jede andere mit 0. Ohne `event/step` (alter Controller) gilt wie früher der Plan, aber nur für fertige Getränke.
* **Abgebrochene Getränke** zählen nicht als ausgeschenkt und nicht bei der Alkohol-Schätzung, ihre Menge aber als Verbrauch (Karte „Zutaten“, Flaschen).
* **Stromausfall:** Jede Zapfung ist sofort fest auf der Karte (`synchronous=FULL`). Bedienungen des Displays sammeln sich höchstens 15 s im Speicher (oder
  bis zum nächsten Getränk), damit nicht jeder Tipp auf die Karte schreibt; beim Beenden des Dienstes werden sie gesichert.
* **Was der Pi nicht sagt, bleibt leer** („–“), es wird kein Wert erfunden. Netz und Karte zählen nur, solange der Dienst läuft.
  Abstürze zählt nur das schlanke OS (dort startet systemd jeden Dienst einzeln neu); auf dem alten Pi startet `start.sh` alles, dort bleibt das Feld leer.
* **Umbenannte Getränke:** Aus „Moscow Mule“ und „Kiew Mule“ wurde „Kyjiw Mule“. Alte Zeilen behalten ihren Namen in der Datenbank (und im CSV-Export des Dashboards),
  angezeigt und gezählt werden sie überall unter dem neuen, auch in Störungstexten und im Chat (`RENAMED` in `utils/DrinkNames.py`, gilt auch für gespeicherte Alkoholmengen).
* **Update und Rückweg:** Eine ältere `stats.db` wird beim Start ohne Verlust ergänzt, auch wenn der Strom dabei ausfällt. Eine ältere Version des
  Dienstes kann mit der neuen Datei weiterarbeiten. Die Tageszähler werden bei jedem Start aus den Zeilen nachgezählt, die größere Zahl gilt.

## Was daraus berechnet wird

`utils/StatsInsights.py` (reine Funktionen) und `StatsStore.public_stats()`; fehlt die Grundlage, steht dort `null`.

* **Getränke:** gesamt/heute/gestern, Rekorde, Meilensteine, Runden und Abende, Heatmap Stunde × Wochentag, 60 Tage / 12 Wochen / 24 Stunden, was auf was
  folgt, Pausen, längste Trockenzeit
* **Je Getränk:** angesehen gegen bestellt, Bedenkzeit, Dauer, Zeit bis zur ersten Zutat, Abbruchquote
* **Je Flasche:** Fluss (ml/s) und Trend, erster Tropfen, Genauigkeit, Zeitlimits, Hinweis „wohl leer“, „wohl verstopft“ oder „fast leer oder verstopft“;
  Verbrauch pro Tag, Rest in ml, Drinks, aktiven Tagen und Stunden
* **Abbrüche:** von Hand oder durch Stromausfall, nach wie vielen Sekunden, bei welcher Zutat
* **Display:** Besuche, Bedienungen je Stunde, Sprache, Farbschema, LED-Modus, Glocke
* **Maschine:** Laufzeit, Anteil eingeschaltet, Minuten mit Unterspannung, Höchsttemperatur, WLAN, MB pro Tag auf die Karte, Updates, Abstürze
* Die **Alkohol-Schätzung** beruht auf einer groben ABV-Tabelle und ist nur eine Schätzung.
* **Flaschenfüllstände** sind erst nach „Aufgefüllt“ im Admin-Bereich bekannt (Standard 700 ml);
  vorher zeigt das Dashboard keine Zahl, die es nicht wissen kann. Auch die Hinweise zu den Flaschen sind Schätzungen aus den letzten Zapfungen.
* Die Erfolgsquote zählt nur beendete Dosierungen. Hängende Dosierungen werden nach 150 s abgebrochen.

Bei sehr vielen Getränken wird die Statistik seltener neu berechnet (höchstens ein Zwanzigstel der Zeit), die Seite zeigt so lange die letzten Zahlen.

## Admin-Dashboard

Reiter: Übersicht, **Getränke**, **Flaschen**, Bestand & Einkauf, **Einstellungen**, Aktionen, Fehler, **Chat** (Matrix-Bot einrichten, testen, Status), System, Verlauf.

**Getränke, Flaschen, Einstellungen** sind dieselben wie im Menü des Displays (`utils/WebSetup.py`, `web/setup.js`). Hier wird nichts
gespeichert: Rezepte, Flaschen und Schalter hat der Controller, Alkoholsperre und Farben das Display. Jede Änderung geht per MQTT dorthin,
„Erledigt“ heißt, dass sie bestätigt wurde. Alles auf einmal liefert `Hector9000/get_setup` (über `GET /api/admin/setup`). Nur im Web: Cocktails
ausblenden (`set_hidden`, einer bleibt immer sichtbar) und neue Zutaten anlegen (`save_ingredient`, `delete_ingredient`). Während eines Drinks
antwortet der Controller nicht: Rezepte und Belegung sind dann gesperrt, Schalter gelten danach. Waage eichen und einzelne Pumpen gibt es
absichtlich nur am Display, weil jemand davorstehen muss.

Aktionen: Neustart, Kiosk beenden, Update, Glocke, Drink abbrechen,
Reinigen, Trocknen, Ventile öffnen/schließen, Flasche aufgefüllt/Kapazität,
Fehler quittieren, Matrix-Einstellungen speichern/löschen, Raum beitreten, Test-Nachricht an den Chat und **Uhr stellen** (der Pi hat keine Echtzeituhr;
ohne Netz geht die Uhr falsch). Gefährliches (Neustart, Reinigen, …) braucht einen Doppeltipp und
wird **während einer Dosierung abgelehnt** (Ventile schließen geht immer).

**Uhr stellen:** Der Statistikdienst hat kein sudo und startet keinen Prozess. Er veröffentlicht `Hector9000/system/setTime` mit der
Epoche als Text; der **Controller** (Benutzer `hector`) prüft den Wert (genau 10 Ziffern, 1 700 000 000 bis 1 999 999 999,
Nov 2023 bis Mai 2033; eine beibehaltene/„retained“ Nachricht wird ignoriert) und ruft `sudo -n date -u -s @<epoche>` auf. Die sudoers-Regel
(`deploy/sudoers.d/hector9000`) erlaubt genau dieses Muster ohne Wildcard. Der Controller antwortet auf `…/setTime/return` mit
`ok` oder `error` (und einer Fehlermeldung, die im Reiter „Fehler“ landet). Auf dem alten Pi läuft der Controller als `pi` mit
`NOPASSWD`-sudo, es funktioniert dort genauso. **2033 muss der Bereich in `utils/HectorSystem.py` und in der sudoers-Regel verschoben werden**
(ein Test prüft, dass beide übereinstimmen).

**Anzeige „MQTT-Broker“:** Der Dienst verbindet sich alle 5 Minuten mit den eigenen Netzwerkadressen auf den Ports 1883 und 9001
(nie `127.0.0.1`) und zeigt im Reiter „System“, ob sie von außen erreichbar sind. Ist das der Fall, erscheint oben ein Banner.
Normal ist „nur lokal“. Läuft der Dienst ohne Netzwerkadresse, steht dort „noch nicht geprüft“.

## Bestand und Einkauf

`utils/Inventory.py` rechnet im Statistikdienst, getrennt von der Dosierung: ein Fehler dort hält keinen Drink auf.
Eingaben stehen in `stats.db` (Tabelle `stock_moves`), also außerhalb des Repositorys: sie überstehen Update und Neustart.

* **Eingeben:** Admin-Dashboard, Reiter „Bestand & Einkauf“, im Matrix-Raum (nur Moderatoren, siehe [matrix.md](matrix.md))
  oder über MQTT (`Hector9000/save_inventory`, Antwort auf `/return`; so macht es das Display).
  Ist-Bestand (alles zusammen, auch offene Packungen an der Maschine), Nachkauf (kommt dazu), nur Preis, Rückgängig.
* **Ausgeben:** derselbe Reiter (dort auch als CSV), `!einkauf` im Matrix-Raum, `Hector9000/get_inventory`.
* **Verbrauch** ist, was die Waage beim Mixen misst, auch bei abgebrochenen Drinks. **Nicht** gezählt werden Pumpentest,
  Reinigen, Trocknen und Verschüttetes: ab und zu nachzählen und als Ist-Bestand eintragen.
* **Ein Tag** geht von 6 bis 6 Uhr, die Nacht gehört zum Abend davor. „Heute“ in den Euro-Beträgen ist wie in der übrigen
  Statistik der Kalendertag.
* **Schätzung für morgen:** der stärkste der letzten drei Tage (heute eingeschlossen). Eingekauft wird, was dafür und für den
  Rest von heute fehlt, aufgerundet auf ganze Packungen.
* **Warenwert:** gleitender Durchschnitt der Einkaufspreise. Was vor dem ersten Preis verbraucht wurde, zählt mit dem ersten Preis.
  Ohne Preis wird nichts geschätzt, die Zutat steht unter „ohne Preis“.
* **Erwartete Spenden:** ausgeschenkte Drinks mal Spendenvorschlag (4 € mit, 2 € ohne Alkohol), keine echten Einnahmen.
* Preise und Bestand stehen nur im Admin-Bereich, am Display in den Einstellungen und im Matrix-Raum, nicht auf der
  öffentlichen Statistik-Seite und nicht in der Nextcloud-Kopie.
* „Aufgefüllt“ und `!voll` melden einen Flaschenwechsel an der Maschine. Das ist kein Einkauf und ändert den Bestand nicht.

## Sicherheit

* **HTTP ist unverschlüsselt**, das Passwort geht im Klartext (Basic) durchs Netz. Nur in einem
  vertrauenswürdigen Netz betreiben, sonst einen Reverse-Proxy mit TLS davorsetzen oder
  `HECTOR_STATS_BIND=127.0.0.1` und nur lokal nutzen.
* 5 Fehlversuche pro Minute und IP sperren den Login kurz; zusätzlich gilt ein Gesamtlimit von 20 Fehlversuchen pro
  Minute für alle Adressen zusammen (gegen Raten aus vielen Adressen). Das Gesamtlimit sperrt **Fremde**: ein Gerät,
  das sich in der letzten Stunde erfolgreich angemeldet hat, und dieses Gerät selbst (`127.0.0.1`, SSH-Tunnel) sind
  davon ausgenommen, der echte Admin wird also nicht ausgesperrt. Ein neues Gerät muss dann eine Minute warten.
* **Auf einem fremden Netz (Kongress-WLAN)** `HECTOR_ADMIN_REMOTE=0` setzen und den Tunnel per SSH nutzen. Wer im
  selben WLAN mitliest, sieht sonst das Passwort bei jedem Abruf und kann damit Neustart, Ventile und Uhr bedienen.
* Verbindungen sind begrenzt (32 gleichzeitig, danach `503`; eine Anfrage darf höchstens 30 s dauern, ein negatives
  oder zu großes `Content-Length` wird mit `400`/`413` abgelehnt). Die systemd-Unit setzt zusätzlich `MemoryMax`,
  `TasksMax` und `LimitNOFILE`.
* **Obergrenzen gegen Fluten über MQTT** (der Broker ist auf dem alten Pi anonym): Pro Minute werden höchstens 40
  Dosierungen, 300 Schritte, 60 Fehler, 240 Bedienungen, 30 Glockenzeichen und 120 sonstige Ereignisse aufgezeichnet. Die Tabellen
  behalten nur die neuesten Zeilen (siehe oben, stündliches Aufräumen); bei normaler
  Nutzung wird das nie erreicht. Die Statistikseite zeigt dann die letzten 20 000 Drinks, die Tageszähler bleiben vollständig.
  Namen, die über MQTT kommen, bekommen höchstens 300 eigene Zähler je Gruppe (Zutaten, angesehene Getränke, bestellte, …). Weitere
  Zutaten zählen als „Sonstige“, weitere Namen vom Display nur in der Summe. Alle anderen Zähler sind davon nicht betroffen.
* **Matrix-Token im Dashboard:** wird in `notify.json` (`0600`) abgelegt, ist nur schreibbar (kommt nie zurück in den
  Browser, nicht in `/api/admin/overview`, nicht in den Verlauf), ist an den eingetragenen Homeserver gebunden (andere
  Adresse = Token neu eingeben) und wird bei Eingabe über Klartext-HTTP mitgelesen, wenn jemand
  im Netz lauscht. Deshalb: SSH-Tunnel oder `hector.env`, siehe [matrix.md](matrix.md).
* `POST` verlangt den Header `X-Hector-Admin: 1`, JSON als Content-Type und einen passenden
  `Origin` (gegen fremde Webseiten, die Aktionen auslösen wollen).
* Statische Dateien kommen aus einer Whitelist (`/static/…`), kein Pfad nach oben, keine Punktdateien.
  CSV-Export schützt gegen Formel-Einschleusung. Antworten haben CSP- und Sicherheits-Header.
* **Der MQTT-Broker ist auf dem alten Pi anonym**: wer das Netz erreicht, kann auch ohne Admin-Login
  Neustart und Dosierung auslösen. Im schlanken OS lauscht mosquitto nur auf `127.0.0.1`. Auf dem alten Pi sperrt
  `hector9000-mqtt-guard` (nftables/iptables) die Ports 1883/9001 für alles außer `localhost`; Mosquitto bleibt unverändert.
* **Vertrauensgrenze und Restrisiko:** MQTT kennt hier keine Absender. Wer den Broker erreicht (im schlanken OS nur Prozesse auf
  dem Gerät), kann „Uhr stellen“ mit einem plausiblen Wert und Neustart auslösen. Das ist bewusst so: Zugriffsrechte pro Benutzer
  bräuchten Zugangsdaten für jeden Teilnehmer, auch für den Browser der Oberfläche (Websocket 9001).

## Tests

    python -m pytest tests/test_Stats.py tests/test_StatsServer.py tests/test_StatsShare.py tests/test_Notifier.py \
        tests/test_NotifySettings.py tests/test_Watchdog.py tests/test_ControllerEvents.py tests/test_HectorConfig.py \
        tests/test_HectorSystem.py tests/test_DeployLayout.py

(Kein Broker nötig; die älteren Tests benötigen einen lokalen MQTT-Broker.)

## Leere Flaschen und Zahlen für das Display

Hector hat keinen Füllstandssensor. Kommt aus einer Flasche bis zum Zeitlimit nicht genug, merkt sich der Controller sie als leer
(`Settings.empty` in `h9k.db`, übersteht einen Neustart) und sendet `Hector9000/event/bottles` (retained):
`{"empty":["rum"],"drinks":{"3":["Rum"]}}`, also Getränk-Nummer und was ihm fehlt. Das Display streicht diese Getränke durch. Der geschätzte
Füllstand streicht absichtlich nichts: er hängt an der eingetragenen Flaschengröße. `Hector9000/bottle_refilled` mit dem Kürzel der Zutat
(Knopf „Aufgefüllt“ am Display oder im Dashboard) hebt es auf und setzt über `event/refilled` den Füllstand zurück. Es endet auch von selbst,
wenn die Zutat wieder ganz dosiert wurde. `Hector9000/bottle_lock` (`{"code": "rum", "locked": true}`, Schloss am Display) sperrt eine Flasche:
Drinks damit fallen aus wie bei „leer“, aber ohne Chat-Meldung und ohne den Füllstand zu ändern. `Hector9000/bottle_empty` mit dem Kürzel
(Knopf „Leer“ am Display unter „Flaschen & Wartung“) meldet eine Flasche von Hand als leer, bevor ein Gast darauf warten muss. Ein klemmendes Ventil sieht genauso aus wie eine leere Flasche.

`Hector9000/event/facts` (retained, alle 2 Minuten) enthält die Zahlen für den Bildschirmschoner: `today`, `today_ml`, `total`, `favorite`.

`Hector9000/event/talks` (retained, jede Minute) enthält die nächsten 30 Talks für den Bildschirmschoner: `event`, `at` (wann der Server den
Stand zuletzt bestätigt hat) und `talks` (`start` als Unixzeit, `room`, `title`). Der Statistikdienst holt dafür alle 15 Minuten den offiziellen
Fahrplan der Hauptbühnen (`utils/Schedule.py`) und fragt nur nach Änderungen. Ohne Internet gilt der letzte Stand aus `schedule.json` weiter.
Weil der Pi keine Batterieuhr hat, bleibt die Liste nach einem Neustart leer, bis ein Server oder NTP die Uhrzeit bestätigt hat.

`Hector9000/get_stats` (Inhalt egal) beantwortet der Statistikdienst auf `Hector9000/get_stats/return` mit den Zahlen für „Statistik“ in den
Einstellungen am Display: `today`, `today_ml`, `yesterday`, `last_hour`, `since_last_s`, `total`, `total_ml`, `alcoholic`, `best_day`
(`date`, `count`) und je die ersten fünf aus `drinks` (`name`, `count`) und `ingredients` (`name`, `ml`). Es sind dieselben Zahlen wie auf der Statistikseite.

**Pause mitten im Getränk:** Läuft eine Flasche leer, sind Pumpe und Ventil zu, das Glas bleibt stehen und der Controller sendet
`event/step` mit der Phase `refill` (alle 10 s wiederholt). `Hector9000/dose_resume` mit `go` dosiert den Rest dieser Zutat, `skip` lässt
ihn weg; ohne Antwort geht es nach 150 s ohne ihn weiter. Der Abbruch gilt auch in der Pause.
