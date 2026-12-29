# Matrix-Chat-Bot (Befehle und Benachrichtigungen bei Fehlern)

Hector schickt eine Nachricht in einen Matrix-Raum, wenn etwas kaputtgeht: leere Flasche, Dosierfehler,
ein Dienst fehlt, Pi zu heiß, SD-Karte voll, Unterspannung. Ohne Konfiguration schreibt der Notifier
die Nachrichten nur ins Log. Mit demselben Konto und im selben Raum hört Hector auf **Befehle**:

## Befehle

| Befehl | Wer | Wirkung |
|---|---|---|
| `!hilfe` | alle | Liste der Befehle |
| `!status` | alle | geöffnet/gesperrt/aus, laufender Drink, fehlende Dienste, Laufzeit, Temperatur, leere und gesperrte Flaschen, Text und Wartungsseite am Display, Version |
| `!statistik` | alle | Drinks und Liter heute und insgesamt, die beliebtesten |
| `!einkauf` | alle | Bestand, Verbrauch je Tag, Restbestand am Abend und Einkaufsliste für morgen (siehe [stats.md](stats.md), „Bestand und Einkauf“) |
| `!flaschen` | alle | geschätzte Füllstände, leere und gesperrte Flaschen |
| `!karte` | alle | Cocktails mit und ohne Alkohol, und welche gerade nicht gehen (mit der fehlenden Flasche) |
| `!zuletzt`, `!fehler` | alle | die letzten fünf Drinks / Fehler mit Uhrzeit |
| `!waage` | alle | was die Waage gerade wiegt; nicht während eines Drinks |
| `!fahrplan` | alle | die nächsten fünf Talks |
| `!alkohol` | alle | ob Alkohol gerade gesperrt ist |
| `!sperren` / `!entsperren` | alle | dasselbe wie „Außer Betrieb“ in den Einstellungen am Display |
| `!wichtig 1`, `!wichtig 2`, `!wichtig 3` (auch `!support level 1`, `!wartung`, ohne Zahl) | alle | Wartungsseite über das ganze Display: „Das Gerät braucht gerade technische Wartung, ein Techniker ist bereits auf dem Weg.“ |
| `!wichtig aus` | alle | Wartungsseite wieder weg |
| `!aus` / `!an` | alle | gesperrt, dazu Display schwarz, LEDs dunkel, Glocke stumm / alles zurück |
| `!glocke`, `!update` | alle | einmal läuten / neue Version suchen und einspielen |
| `!neustart`, dann `!neustart ja` | alle | Raspberry Pi neu starten, nicht während ein Drink entsteht |
| `!leer Rum` / `!voll Rum` | alle | Flasche als leer melden / ist gewechselt (Füllstand wieder voll) |
| `!licht rot` / `!licht aus` | alle | LEDs eine Minute lang in einer Farbe (rot, grün, blau, gelb, orange, pink, lila, türkis, weiß); nicht während eines Drinks |
| `!bestand Rum 4 x 0,7 12,99` | Moderatoren | Ist-Bestand: 4 Packungen zu 0,7 l, je 12,99 € |
| `!nachkauf Rum 6 x 0,7 11,49` | Moderatoren | kommt zum Bestand dazu |
| `!preis Rum 0,7 12,99` | Moderatoren | nur den Preis eintragen |
| `!rückgängig Rum` | Moderatoren | die letzte Eingabe für diese Zutat zurücknehmen |
| `!abbrechen` | Moderatoren | den laufenden Drink stoppen, wie der rote Knopf am Display |
| `!alkohol aus` / `!alkohol an` | Moderatoren | „Alkohol sperren“ aus den Einstellungen am Display |
| `!flasche sperren Rum` / `!flasche frei Rum` | Moderatoren | Drinks mit dieser Flasche von der Karte nehmen / zurück, wie das Schloss in den Einstellungen |
| `!menü` (auch `!menu`, `!menue`, `!einstellungen`) | Moderatoren | Einstellungen am Display sofort öffnen, ohne Kennwort; nur dieses eine Mal. Geht nach einer Minute ohne Berührung wieder zu, sonst zwei Minuten nach der letzten; nicht während eines Drinks oder Updates |
| `!text Hallo 40C3` / `!text aus` | Moderatoren | zehn Minuten lang im Leerlauf unten auf dem Display |

Statt `!status` geht auch `Hector status`. Der Code steht in `utils/MatrixBot.py` (Thread im Statistikdienst).

* **Wer steuern darf:** alle, die im Raum schreiben können. Ist der Raum öffentlich, kann also jeder beitreten und
  Hector sperren, ausschalten, aktualisieren oder neu starten; wer das nicht will, macht den Raum „nur auf Einladung“.
  Mit `HECTOR_MATRIX_CONTROL=moderators` in `/etc/hector9000/hector.env` (danach Stats-Dienst neu starten) dürfen wieder
  nur Personen mit mindestens Moderator-Rechten (Power-Level 50) und die Ersteller des Raums steuern. Der Bot fragt das
  dann vor jedem Befehl beim Homeserver ab; ohne Antwort lehnt er ab. Eine hohe Standard-Rolle für alle zählt nicht,
  nur namentlich eingetragene Personen.
* **Nur für Moderatoren** (Power-Level ab 50 oder Ersteller des Raums), auch wenn sonst alle steuern dürfen: was den Drink
  eines Gastes stoppt, Drinks von der Karte nimmt oder etwas aufs Display schreibt. `HECTOR_MATRIX_CONTROL=open` gibt auch
  das allen im Raum.
* **Flaschen** nennt man beim Namen oder Kürzel, der Anfang genügt, wenn er eindeutig ist („Wodka“ findet „Vodka“).
* **`!text`** zeigt fremden Text öffentlich: höchstens 60 Zeichen in einer Zeile, keine Steuerzeichen, keine Adressen;
  das Display schreibt ihn als Text, nie als HTML. Nach zehn Minuten nimmt ihn der Statistikdienst wieder weg
  (`Hector9000/event/chat_text`, retained), `!status` zeigt ihn solange an.
* **`!alkohol`** gehört dem Display (dort ist die Sperre gespeichert): der Bot fragt über `Hector9000/set_no_alcohol`
  („1“, „0“, „?“) und sagt nur, was das Display auf `/return` bestätigt. Ebenso wartet er bei `!leer`, `!voll`,
  `!flasche` und `!abbrechen` auf die Steuerung.
* **Kein Befehl umgeht einen Schutz:** der Bot beantwortet nie die Fragen am Display („Ja, weiter“, „Trotzdem mixen“).
* **Kein Ausschenken, Pumpen oder Reinigen aus dem Chat**: von dort sieht niemand, ob ein Glas oder eine Hand darunter ist.
* **„Aus“ ist Bereitschaft.** Der Raspberry Pi läuft weiter, sonst könnte `!an` ihn nicht mehr erreichen. Am Display
  weckt eine Berührung für 30 Sekunden den Sperrbildschirm; in den Einstellungen lässt sich Hector dann auch dort einschalten.
* Der Zustand (`open`, `locked`, `off`) gehört dem Controller: `Hector9000/set_service` ändert ihn, `Hector9000/event/service`
  (retained) sagt ihn allen, er übersteht einen Neustart. Bestellungen lehnt der Controller dann selbst ab.
* **`!defekt`** (auch `!out of order`, mit Grund dahinter, wenn man will) sperrt Hector und schreibt „Out of order“ aufs
  Display. Der Grund steht nur hier im Raum und in der Fehlerliste, nicht auf dem Display. `!entsperren` hebt es auf.
  Schaltet sich Hector selbst ab oder meldet es jemand am Display, schreibt der Bot das einmal in den Raum, ebenso das Ende.
* **`!wichtig`** legt die Wartungsseite über das Display, mit den Knöpfen „Support Level 1“ bis „3“ und darunter „Enter“.
  Die Zahl aus dem Chat ist dort schon gewählt; die drei Knöpfe wählen nur und lösen sonst nichts aus. Frei wird das
  Display erst mit „Enter“ (das darf jeder, der davorsteht) oder mit `!wichtig aus`, nicht von selbst. Ein laufender
  Drink wird vorher fertig. Der Zustand liegt beim Broker (`Hector9000/event/notice`, retained), `!status` nennt ihn.
  Es ist keine Sperre im Controller, dafür gibt es `!sperren` und `!defekt`.
* Was geschrieben wurde, während der Bot weg war, führt er nie aus, ebenso nichts, was älter als zwei Minuten ist.
  Höchstens 10 Befehle pro Minute und Person und 40 im Raum. Er antwortet mit `m.notice`, darauf reagieren andere Bots nicht.
* Der Bot tritt dem Raum selbst bei und setzt seinen Anzeigenamen auf „Hector9000“.

## Einrichten im Admin-Dashboard (empfohlen)

Seit dem Reiter **„Chat“** im Admin-Dashboard (`/admin#chat`) braucht es keine Datei und keinen Neustart mehr:

1. Bot-Konto, Raum und Token vorbereiten (Schritte 1 bis 3 unten).
2. Im Reiter „Chat“ **Homeserver**, **Raum-ID** (beginnt mit `!`) und **Token** eintragen, Mindest-Stufe und
   Nachrichtentyp wählen, **Speichern**. Die Änderung gilt sofort.
3. **„Raum beitreten“** nimmt die Einladung des Bots an (der Bot kann erst nach dem Beitritt schreiben), danach
   **„Testnachricht senden“**.

Gespeichert wird in `$HECTOR_STATE_DIR/notify.json` (Rechte `0600`, steht in `.gitignore`, **nie ins Repository**; im schlanken OS `/var/lib/hector9000/stats/notify.json`, Besitzer `hector-stats`, alter Pi: `/var/lib/hector9000/notify.json`).
Diese Datei hat Vorrang vor den Variablen in `hector.env`; **„Gespeicherte Einstellungen löschen“** entfernt sie,
dann gilt wieder `hector.env`. Der Haken „Fehler in den Matrix-Chat senden“ schaltet den Bot aus, ohne die Werte zu verlieren.

* Der **Token ist nur schreibbar**: der Server schickt ihn nie zurück an den Browser, das Feld bleibt leer
  („gespeichert, leer = behalten“). Er steht auch nicht im Verlauf oder im Log. Außerdem ist er an den **Homeserver
  gebunden**, für den er eingetragen wurde: wer die Adresse ändert, muss den Token neu eintippen (ein leeres Feld
  behält ihn nur bei gleicher Adresse). So lässt sich der gespeicherte Token nicht an einen anderen Server umleiten.
* **Achtung Klartext:** Das Dashboard läuft über HTTP. Wer im selben WLAN mitliest, sieht den Token beim Eintragen
  (und das Admin-Passwort bei jedem Aufruf). Die Seite warnt dann. Besser: den Token über einen SSH-Tunnel eintragen
  (`ssh -L 8080:localhost:8080 <benutzer>@<pi>`, dann `http://localhost:8080/admin`) oder in `hector.env`.
* Der Homeserver muss `https://` sein. `http://` (nur für einen Server im eigenen LAN) lässt sich ausschließlich mit
  `HECTOR_MATRIX_ALLOW_HTTP=1` in `hector.env` freischalten, nicht im Dashboard. Weiterleitungen (Redirects) folgt der
  Bot nie, der Token geht also nicht an einen anderen Server.
* Wer sich im Dashboard anmelden kann, kann den Bot mit **einem eigenen Token** auf einen beliebigen https-Server zeigen
  lassen (dann gehen die Fehlermeldungen dorthin). Den gespeicherten Token bekommt er dadurch nicht. Ein starkes
  Admin-Passwort bleibt wichtig.

## Einrichten über die Umgebung (Alternative, ohne Dashboard)

1. **Bot-Konto** auf einem Homeserver anlegen (eigenes Konto, nicht das private).
2. **Zugangstoken** holen, einmal an der Konsole (das Passwort nicht in die Shell-History schreiben):

       curl -s -X POST https://matrix.example.org/_matrix/client/v3/login \
         -H 'Content-Type: application/json' \
         -d '{"type":"m.login.password","identifier":{"type":"m.id.user","user":"hectorbot"},"password":"…"}'

   In der Antwort steht `access_token`.
3. **Raum** anlegen und den Bot einladen. Der Raum muss **unverschlüsselt** sein: Ende-zu-Ende-Verschlüsselung
   wird nicht unterstützt (der Bot hat keine Schlüssel). Der Bot muss dem Raum **beigetreten** sein
   (Einladung annehmen: im Dashboard **„Raum beitreten“**, sonst `POST /_matrix/client/v3/join/<raum-id>` mit dem Token).
4. Die Raum-ID (`!abc…:example.org`) und den Token in `/etc/hector9000/hector.env` eintragen
   (Datei mit Rechten `0600`, **nie ins Repository**; `deploy/hector.env.example` zeigt das Format):

       HECTOR_MATRIX_HOMESERVER=https://matrix.example.org
       HECTOR_MATRIX_ROOM=!abc123:example.org
       HECTOR_MATRIX_TOKEN=syt_…
       HECTOR_NOTIFY_LEVEL=warning

5. Stats-Dienst neu starten und im Admin-Dashboard (Reiter „Chat“) **„Testnachricht senden“** auslösen. Beim ersten
   Speichern im Dashboard wird der Token aus `hector.env` übernommen (bei unveränderter Homeserver-Adresse), man muss ihn nicht neu eintippen.

| Variable | Standard | Bedeutung |
|---|---|---|
| `HECTOR_MATRIX_HOMESERVER` | – | Adresse; `https://` ist Pflicht (`HECTOR_MATRIX_ALLOW_HTTP=1` erlaubt `http://`, nur fürs lokale Testen) |
| `HECTOR_MATRIX_ROOM` | – | Raum-ID |
| `HECTOR_MATRIX_TOKEN` | – | Zugangstoken des Bots |
| `HECTOR_NOTIFY_LEVEL` | `warning` | `info`, `warning`, `error`, `critical`: alles darunter wird nicht gesendet |
| `HECTOR_MATRIX_CONTROL` | `all` | `moderators`: alle Steuerbefehle nur für Moderatoren und Ersteller des Raums; `open`: auch die Moderatoren-Befehle für alle |
| `HECTOR_MATRIX_MSGTYPE` | `m.text` | `m.notice` ist für Bots üblich und löst bei vielen Clients keine Benachrichtigung aus |

Der Token wird weder geloggt noch im Admin-Dashboard angezeigt (`Notifier.status()` enthält ihn nie).

## Was Hector von sich aus schreibt

| Meldung | Stufe | Wie oft |
|---|---|---|
| „Vodka ist leer (oder das Ventil klemmt)“, danach „Vodka ist wieder da“ | `error` | je einmal, auch nach einem Neustart nicht noch einmal (`StatsApp.bottles_changed()`, Quelle: `event/bottles` des Controllers), zusammen höchstens 24 pro Stunde |
| „Becher bewegt oder hochgehoben bei Mojito: ich habe gestoppt und warte am Display auf ‚Ja, weiter‘“ | `warning` | einmal je Stopp und höchstens eine Meldung in 10 Minuten; die nächste sagt, wie oft es inzwischen passiert ist (`StatsApp.cup_moved()`) |
| „Bitte leere meine Spendenkasse.“ (genau so, ohne Symbol und Namen davor) | immer, auch unter der Mindest-Stufe | alle 25 ausgeschenkten Cocktails, wenn die Gesamtzahl aus `!statistik` 25, 50, 75 … erreicht; abgebrochene und misslungene zählen nicht. Der Stand übersteht Neustarts und Updates, höchstens eine Meldung in 10 Minuten (`StatsApp.donations_tick()`) |
| „… nicht mehr dosiert - der Becher ist voll, der Drink endet hier“ (Überlaufschutz) | `warning` | wie Dosierfehler |
| Dosierfehler (Arm, Waage, Ventil, Hardware antwortet nicht), Dienst oder Prozess fehlt | `error` | gleiche Meldung höchstens einmal pro Stunde |
| CPU ab 75 °C, SD-Karte ab 90 %, Arbeitsspeicher ab 92 % | `warning` (CPU ab 82 °C `critical`) | einmal pro Stunde, dann „wieder in Ordnung“ |
| Unterspannung | `warning` | einmal am Tag; „wieder in Ordnung“ nach 6 Stunden ohne Einbruch |
| „fast leer“ | `info` | nur eine Schätzung aus der angenommenen Flaschengröße, deshalb normalerweise nicht gesendet |

Der Dosierfehler „Flasche leer oder Ventil klemmt?“ steht nur im Dashboard: im Chat meldet ihn schon die leere Flasche.

## Verhalten

* `notify()` blockiert nie und wirft nie: ein ausgefallenes Netz darf keinen Cocktail aufhalten.
* **Gleiche Meldungen** werden höchstens einmal pro Stunde gesendet (Dedup), hängt eine Meldung am Zustand
  (z. B. „Flasche leer“), gibt es danach eine „wieder in Ordnung“-Nachricht, aber nur, wenn die erste
  wirklich rausging.
* **Fehlermeldungen, die aus MQTT stammen** (Dosierfehler, Dienst offline, hängende Dosierung) sind „nicht
  vertrauenswürdig“, weil jeder im Netz sie senden kann: sie werden auf 300 Zeichen gekürzt und auf höchstens 20 pro
  Stunde begrenzt. Danach kommt eine einzige Meldung „weitere werden unterdrückt“, und sobald wieder Meldungen
  durchgehen, eine Zusammenfassung mit Anzahl und Quellen. Echte Controller-Fehler lassen sich von gefälschten nicht
  unterscheiden, solange der Broker anonym ist; im Admin-Dashboard stehen deshalb immer **alle** Fehler. Eigene Prüfungen des Dienstes
  (CPU-Temperatur, Stromversorgung, leere Flaschen) sind davon ausgenommen.
* **Offline?** Nachrichten warten in einer Warteschlange (max. 50, max. 6 Stunden alt) und werden mit
  Backoff wiederholt; HTTP 429 wird mit `retry_after` beachtet. Ein falscher Token oder Raum gilt als
  dauerhafter Fehler und wird im Dashboard angezeigt.

## Erweitern

Neue Befehle: ein Eintrag in `COMMANDS` (oder `ARGUMENTS`, wenn etwas dahinter stehen darf) und eine Methode
`MatrixBot._<name>()`; alles, was nicht in `PUBLIC` steht, verlangt mit `HECTOR_MATRIX_CONTROL=moderators` Moderator-Rechte,
was in `MODERATED` steht, immer (außer mit `open`). Weitere Ausgabewege (E-Mail, ntfy, …) brauchen nur ein Objekt mit `send(text, level, txn)`.
