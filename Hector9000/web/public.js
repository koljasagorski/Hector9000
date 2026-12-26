/* Public statistics page: read-only, no login. Polls /api/stats every 10 s. */
(function () {
    "use strict";
    var h = H.h, REFRESH_MS = 10000;
    var last = null;

    function card(title, sub, kids) {
        return h("section", { class: "card" }, [
            h("h2", {}, [title, sub ? h("span", { class: "sub", text: sub }) : null])
        ].concat(kids));
    }

    function tiles(list) { return h("div", { class: "tiles" }, list); }

    function hourLabel(hr) { return hr + "–" + ((hr + 1) % 24) + " Uhr"; }

    var LANGS = { de: "Deutsch", en: "Englisch" }, LEDS = { theme: "Theme", random: "Zufall", idle: "Ruhe", off: "Aus" };
    var POWER = { undervoltage: "Unterspannung", capped: "Takt begrenzt", throttled: "gedrosselt", hot: "zu heiß" };

    function counts(title, map, names) {          // small ranking of {id: count}, nothing if there is none
        var keys = Object.keys(map);
        return keys.length ? h("div", {}, [h("h3", { text: title }), H.hbars(keys.slice(0, 8).map(function (k) {
            return { label: (names || {})[k] || k, value: map[k], text: H.num(map[k]) };
        }))]) : null;
    }

    // -------------------------------------------------- bottles: how they run, how long they last
    function bottles(s) {
        var left = {}, out = [];
        s.consumption.ingredients.forEach(function (c) { left[c.code] = c; });
        if (s.bottles.length) {
            var hints = s.bottles.filter(function (b) { return b.hint; });
            out.push(card("Zapfstellen", H.num(s.pouring.count) + " Zapfungen", [
                hints.length ? h("p", {}, [].concat.apply([], hints.map(function (b) {      // above the table: a phone cuts off the last columns
                    return [b.name + ": ", H.pill(H.HINTS[b.hint], b.hint === "slow" ? "warning" : "error"), " "]; }))) : null,
                H.table(["Platz", "Zutat", "Fluss", "Trend", "Erster Tropfen", "Genauigkeit", "Zeitlimit"], s.bottles.map(function (b) {
                    return [b.valve === null ? "–" : String(b.valve), b.name, H.withUnit(b.flow_ml_s, "ml/s", 1), H.signed(b.flow_trend_pct, " %"),
                        H.withUnit(b.first_drop_s, "s", 1), b.accuracy_pct === null ? "–" : H.pct(b.accuracy_pct), H.num(b.timeouts) + "×"];
                })),
                h("p", { class: "note", text: "Gemessen mit der Waage. Trend: die letzten 5 Zapfungen gegen die davor. Genauigkeit: gemessene durch geplante Menge. Zeitlimit: so oft kam zu wenig." })
            ]));
        }
        var known = s.consumption.ingredients.filter(function (c) { return c.remaining_ml !== null; });
        if (known.length) {
            out.push(card("Wie lange reicht es noch?", "geschätzt", [
                H.table(["Zutat", "Noch da", "Drinks", "Aktive Tage", "In diesem Tempo"], known.map(function (c) {
                    return [c.name, H.num(c.remaining_ml) + " ml · " + H.num(c.remaining_pct, 0) + " %", "≈ " + H.num(c.drinks_left),
                        "≈ " + H.num(c.active_days_left, 1), c.hours_left === null ? "–" : "≈ " + H.num(c.hours_left, 1) + " h"];
                }))
            ]));
        }
        var most = s.consumption.ingredients.slice(0, 6), days = s.consumption.days;
        if (most.length) {
            out.push(card("Verbrauch pro Tag", "ml, die letzten 30 Tage", [h("div", { class: "grid cols-3" }, most.map(function (c) {
                return h("div", {}, [h("h3", { text: c.name + " · " + H.num(c.ml / 1000, 1) + " l" }),
                    H.vbars(c.by_day, days.map(function (d, i) { return i % 10 === 0 ? H.isoDay(d) : ""; }),
                        { height: 60, aria: c.name + " pro Tag", fmt: function (v) { return H.num(v) + " ml"; } })]);
            }))]));
        }
        return out;
    }

    // --------------------------------------------------------- how people decide and what they drink
    function habits(s) {
        var out = [], p = s.pauses, a = s.aborts, looked = s.drinks.filter(function (d) { return d.opened || d.aborted; }).slice(0, 15);
        if (looked.length) {
            out.push(card("Angesehen und bestellt", "je Drink", [
                H.table(["Drink", "Angesehen", "Bestellt", "Quote", "Bedenkzeit", "Dauer", "Abgebrochen"], looked.map(function (d) {
                    return [d.name, H.num(d.opened), H.num(d.ordered), d.conversion_pct === null ? "–" : H.num(d.conversion_pct, 0) + " %",
                        H.withUnit(d.decide_s, "s", 1), H.withUnit(d.avg_s, "s", 1), d.aborted ? d.aborted + "× (" + H.num(d.abort_pct, 1) + " %)" : "–"];
                }))
            ]));
        }
        out.push(h("div", { class: "grid cols-2" }, [
            card("Was folgt auf was?", "in derselben Runde", [s.followers.length ? H.table(["Erst", "Dann", "Wie oft"], s.followers.slice(0, 8).map(function (f) {
                return [f.from, f.from === f.to ? "nochmal" : f.to, f.count + "×"];
            })) : H.empty()]),
            card("Pausen und Abbrüche", "", [tiles([
                H.tile(H.dur(p.median_s), "Meist zwischen zwei Drinks"), H.tile(H.dur(p.shortest_s), "Kürzeste Pause", "alt"),
                H.tile(H.dur(p.longest_dry_s), "Längste Trockenzeit" + (p.longest_dry_from ? " · ab " + H.date(p.longest_dry_from) : "") +
                    (p.longest_dry_s && p.longest_dry_to === null ? " (läuft)" : "")),
                H.tile(H.withUnit(s.pouring.first_pour_avg_s, "s", 1), "Bis zur ersten Zutat", "alt"),
                H.tile(H.num(a.by_hand), "Von Hand abgebrochen"), H.tile(H.withUnit(a.avg_after_s, "s", 1), "… im Schnitt nach", "alt")
            ]), a.while.length ? h("p", { class: "note", text: "Abgebrochen während: " + a.while.map(function (w) {
                return (w.name || "keine Zutat lief") + " (" + w.count + "×)"; }).join(", ") }) : null])
        ]));
        out.push(card("Abende", "eine Runde endet nach zwei Stunden Pause", [
            H.table(["Beginn", "Dauer", "Drinks", "Pro Stunde", "Liter", "Favorit"], s.evenings.map(function (e) {
                return [H.dateTime(e.start), H.dur(e.end - e.start), H.num(e.count), H.num(e.per_hour, 1), H.num(e.ml / 1000, 1), e.favourite];
            }))]));
        var stones = s.milestones.reached.slice().reverse(), next = s.milestones.next;
        out.push(card("Meilensteine", next ? "noch " + H.num(next - s.lifetime.served) + " bis zum " + H.num(next) + ". Drink" : "", [
            H.table(["Drink Nr.", "Wann", "Was"], stones.map(function (m) { return [H.num(m.n) + ".", H.dateTime(m.ts), m.drink]; }))]));
        return out;
    }

    function display(d) {
        if (!d) return null;
        return card("Am Display", "seit " + H.isoDay(d.since), [
            tiles([
                H.tile(H.num(d.sessions), "Mal ist jemand gekommen"), H.tile(H.num(d.touches), "Bedienungen", "alt"),
                H.tile(H.num(d.conversion_pct, 0), "Angesehen → bestellt", "", "%"), H.tile(H.withUnit(d.decide_avg_s, "s", 1), "Ø Bedenkzeit", "alt"),
                H.tile(H.num(d.closed), "Fenster wieder zu"), H.tile(H.num(d.pages), "Mal geblättert", "alt"),
                H.tile(H.num(d.bell_manual), "Glocke von Hand"), H.tile(H.num(d.bell_party), "Glocke der Party", "alt"),
                H.tile(H.num(d.settings), "Einstellungen geöffnet"), H.tile(H.num(d.wrong_passwords), "Falsche Kennwörter", "alt"),
                H.tile(H.num(d.calm.on || 0), "Blinken abgeschaltet"), H.tile(H.num(d.starts), "Oberfläche gestartet", "alt")
            ]),
            d.busiest_hour === null ? null : h("h3", { text: "Bedienung nach Uhrzeit · am meisten " + hourLabel(d.busiest_hour) }),
            d.busiest_hour === null ? null : H.vbars(d.by_hour, d.by_hour.map(function (_, i) { return i % 3 === 0 ? String(i) : ""; }),
                { hi: d.busiest_hour, height: 80, aria: "Bedienung nach Uhrzeit" }),
            h("div", { class: "grid cols-3" }, [counts("Sprache gewählt", d.languages, LANGS), counts("Farbschema gewählt", d.themes),
                counts("LED-Modus gewählt", d.led_modes, LEDS)])
        ]);
    }

    function render(s) {
        var now = s.generated_at, t = s.totals, r = s.recent, rec = s.records, m = s.machine;
        var main = document.createDocumentFragment();
        var none = t.served === 0;

        main.appendChild(tiles([
            H.tile(H.num(t.served), "Drinks gemixt"),
            H.tile(H.num(t.liters, 1), "Liter ausgeschenkt", "alt"),
            H.tile(H.num(r.today), "Heute · gestern " + H.num(r.yesterday)),
            H.tile(H.num(r.last_hour), "In der letzten Stunde", "alt"),
            H.tile(H.num(s.timing.avg_s, 1), "Ø Zubereitung", "", "s"),
            H.tile(H.num(t.avg_ml), "Ø Drinkgröße", "alt", "ml"),
            H.tile(H.num(s.alcohol.share_pct, 0), "Mit Alkohol", "", "%"),
            H.tile(H.num(rec.active_days), "Aktive Tage", "alt")
        ]));

        if (none) {
            main.appendChild(card("Noch alles leer", "", [H.empty("Der erste Drink fehlt noch – dann geht es hier los.")]));
        } else {
            // ---------------------------------------------------- favourites
            var top = s.by_drink.slice(0, 12);
            main.appendChild(card("Beliebteste Drinks", t.different_drinks + " verschiedene", [
                H.hbars(top.map(function (d) {
                    return { label: d.name, value: d.count, text: d.count + " · " + H.num(d.share, 1) + " %", alc: d.alcohol,
                        title: d.name + ": " + d.count + " Stück, " + H.num(d.volume_ml / 1000, 2) + " l" + (d.avg_s ? ", Ø " + d.avg_s + " s" : "") };
                })),
                h("div", { class: "legend" }, [
                    h("span", {}, [h("i", { class: "sw" }), "alkoholfrei"]),
                    h("span", {}, [h("i", { class: "sw alc" }), "mit Alkohol"])
                ])
            ]));

            // ------------------------------------------------------ timelines
            var hourly = s.last_24h_hourly;
            main.appendChild(h("div", { class: "grid cols-2" }, [
                card("Letzte 24 Stunden", H.num(r.last_24h) + " Drinks", [
                    H.vbars(hourly.map(function (e) { return e.count; }),
                        hourly.map(function (e, i) { return i % 3 === 0 ? new Date(e.ts * 1000).getHours() + "h" : ""; }),
                        { aria: "Drinks pro Stunde" })
                ]),
                card("Letzte 60 Tage", H.num(r.last_7d) + " in 7 Tagen", [
                    H.vbars(s.by_day.map(function (e) { return e.count; }),
                        s.by_day.map(function (e, i) { return i % 10 === 0 ? H.isoDay(e.date) : ""; }),
                        { aria: "Drinks pro Tag" })
                ])
            ]));
            main.appendChild(card("Wochen", "die letzten 12", [
                H.vbars(s.by_week.map(function (e) { return e.count; }),
                    s.by_week.map(function (e, i) { return i % 2 === 0 ? H.isoDay(e.week) : ""; }), { aria: "Drinks pro Woche", height: 90 })
            ]));

            // --------------------------------------------------- when / heat
            main.appendChild(h("div", { class: "grid cols-2" }, [
                card("Uhrzeit", rec.busiest_hour_of_day !== null ? "Stoßzeit " + hourLabel(rec.busiest_hour_of_day) : "", [
                    H.vbars(s.by_hour_of_day, s.by_hour_of_day.map(function (_, i) { return i % 3 === 0 ? String(i) : ""; }),
                        { hi: rec.busiest_hour_of_day, aria: "Drinks nach Uhrzeit" })
                ]),
                card("Wochentag", rec.busiest_weekday !== null ? "am meisten: " + H.DAYS_LONG[rec.busiest_weekday] : "", [
                    H.vbars(s.by_weekday, H.DAYS, { hi: rec.busiest_weekday, aria: "Drinks nach Wochentag" })
                ])
            ]));
            main.appendChild(card("Wann ist was los?", "Wochentag × Uhrzeit", [H.heatmap(s.heatmap)]));

            // -------------------------------------------------- ingredients
            var used = s.by_ingredient.reduce(function (sum, i) { return sum + i.ml; }, 0);     // with what aborted drinks took
            main.appendChild(card("Zutaten", H.num(used / 1000, 1) + " l verbraucht", [
                H.hbars(s.by_ingredient.slice(0, 14).map(function (i) {
                    return { label: i.name, value: i.ml, text: i.ml >= 1000 ? H.num(i.ml / 1000, 1) + " l" : i.ml + " ml",
                        alc: i.alcohol, title: i.name + ": " + i.uses + " Mal verwendet, " + H.num(i.share, 1) + " %" };
                })),
                h("div", { class: "legend" }, [
                    h("span", {}, [h("i", { class: "sw" }), "alkoholfrei"]),
                    h("span", {}, [h("i", { class: "sw alc" }), "Alkohol"])
                ])
            ]));
            bottles(s).concat(habits(s)).forEach(function (el) { main.appendChild(el); });
        }
        var panel = display(s.display);
        if (panel) main.appendChild(panel);

        // ------------------------------------------------- speed & alcohol
        var tm = s.timing, al = s.alcohol;
        var slow = s.by_drink.filter(function (d) { return d.avg_s; }).sort(function (a, b) { return b.avg_s - a.avg_s; }).slice(0, 4);
        main.appendChild(h("div", { class: "grid cols-2" }, [
            card("Tempo", "pro Drink", [
                tiles([H.tile(H.num(tm.avg_s, 1), "Durchschnitt", "", "s"), H.tile(H.num(tm.median_s, 1), "Median", "alt", "s"),
                    H.tile(H.num(tm.p90_s, 1), "90 % schaffen es in", "", "s"), H.tile(H.num(tm.min_s, 1), "Schnellster", "alt", "s"),
                    H.tile(H.num(tm.max_s, 1), "Langsamster", "", "s"), H.tile(H.num(t.success_pct, 0), "Erfolgsquote", "alt", "%")]),
                slow.length ? h("p", { class: "note", text: "Dauert am längsten: " + slow.map(function (d) { return d.name + " (" + d.avg_s + " s)"; }).join(", ") }) : null
            ]),
            card("Alkohol", "geschätzt", [
                h("div", { class: "donut" }, [
                    H.donut(al.share_pct / 100, H.num(al.share_pct, 0) + "%"),
                    h("div", {}, [
                        h("div", {}, [h("b", { text: H.num(al.drinks) }), " mit Alkohol"]),
                        h("div", {}, [h("b", { text: H.num(t.non_alcoholic) }), " alkoholfrei"]),
                        h("div", {}, [h("b", { text: H.num(al.est_pure_ml) + " ml" }), " reiner Alkohol"]),
                        h("div", {}, [h("b", { text: H.num(al.est_units, 1) }), " Standardgläser (10 g)"]),
                        al.est_per_alcoholic_drink_ml ? h("div", {}, [h("b", { text: H.num(al.est_per_alcoholic_drink_ml, 1) + " ml" }), " pro Alkohol-Drink"]) : null
                    ])
                ]),
                h("p", { class: "note", text: "Schätzung mit üblichen Alkoholgehalten der Zutaten (z. B. Spirituosen 40 %). Bitte verantwortungsvoll trinken." })
            ])
        ]));

        // --------------------------------------------------------- records
        var sess = s.session, ses = s.sessions;
        var recs = [];
        if (rec.best_day) recs.push(H.tile(H.num(rec.best_day.count), "Bester Tag · " + H.isoDay(rec.best_day.date)));
        if (rec.best_hour) recs.push(H.tile(H.num(rec.best_hour.count), "Beste Stunde · " + H.date(rec.best_hour.ts) + " " + H.time(rec.best_hour.ts), "alt"));
        if (rec.most_popular) recs.push(H.tile(rec.most_popular.name, "Beliebtester · " + rec.most_popular.count + "×", "", ""));
        if (rec.rarest) recs.push(H.tile(rec.rarest.name, "Seltenster · " + rec.rarest.count + "×", "alt"));
        if (rec.biggest_drink) recs.push(H.tile(H.num(rec.biggest_drink.ml), "Größter Drink · " + rec.biggest_drink.name, "", "ml"));
        recs.push(H.tile(H.num(rec.streak_longest_days), "Längste Serie", "alt", "Tage"));
        recs.push(H.tile(H.num(rec.streak_current_days), "Aktuelle Serie", "", "Tage"));
        recs.push(H.tile(H.num(rec.avg_per_active_day, 1), "Ø pro aktivem Tag", "alt"));
        if (ses.biggest) recs.push(H.tile(H.num(ses.biggest.count), "Größte Runde · " + H.date(ses.biggest.start), "", "Drinks"));
        if (ses.longest) recs.push(H.tile(H.dur(ses.longest.end - ses.longest.start), "Längste Runde", "alt"));
        if (!none) {
            main.appendChild(card("Rekorde", sess ? "gerade läuft eine Runde: " + sess.count + " Drinks seit " + H.time(sess.start) : "", [tiles(recs)]));
        }

        // --------------------------------------------------------- machine
        var up = m.uptime_s, mach = [];
        mach.push(H.tile(H.dur(up), "Läuft seit"));
        mach.push(H.tile(H.withUnit(m.temp_avg_c, "°C", 1), "Ø Temperatur (24 h)", "alt"));
        mach.push(H.tile(H.withUnit(m.cpu_temp_c, "°C", 1), "Temperatur jetzt"));
        mach.push(H.tile(H.withUnit(m.temp_max_c, "°C", 1), "Maximum (24 h)", "alt"));
        mach.push(H.tile(H.num(m.load1, 2), "Last", ""));
        mach.push(H.tile(m.mem_pct === null || m.mem_pct === undefined ? "–" : H.pct(m.mem_pct), "Speicher belegt", "alt"));
        mach.push(H.tile(m.disk_pct === null || m.disk_pct === undefined ? "–" : H.pct(m.disk_pct), "Karte belegt"));
        mach.push(H.tile(H.num(m.boots), "Starts", "alt"));
        mach.push(H.tile(H.num(s.maintenance.clean), "Reinigungen"));
        mach.push(H.tile(H.num(s.maintenance.dry), "Trocknungen", "alt"));
        mach.push(H.tile(r.since_last_s === null ? "–" : H.dur(r.since_last_s), "Seit dem letzten Drink"));
        mach.push(H.tile(s.maintenance.last_clean_ts ? H.ago(s.maintenance.last_clean_ts, now) : "–", "Zuletzt gereinigt", "alt"));
        var errCls = s.errors.last_24h > 0 ? "sev-warn" : "";
        mach.push(H.tile(H.num(s.errors.last_24h), "Fehler (24 h)", errCls));
        mach.push(H.tile(H.num(s.errors.total), "Fehler insgesamt", "alt"));
        mach.push(H.tile(H.num(t.failed + t.aborted), "Fehlgeschlagene Drinks"));
        mach.push(H.tile(H.num(t.partial), "Unvollständig", "alt"));
        // not every machine can say all of this: only what is known
        [[m.uptime_pct, "Eingeschaltet (30 Tage)", "%", 0], [m.running_h, "Betriebsstunden", "h", 0], [m.power_ons, "Mal eingeschaltet"],
            [m.temp_peak_c, "Höchste Temperatur je", "°C", 1], [m.wifi_avg_dbm, "WLAN (24 h)", "dBm"],
            [m.sd_mb_per_day, "Auf die Karte pro Tag", "MB"], [m.net_gb, "Netzverkehr", "GB", 1], [m.updates, "Updates"],
            [m.service_restarts, "Abstürze von Diensten"]].forEach(function (e) {
            if (e[0] !== null && e[0] !== undefined) mach.push(H.tile(H.num(e[0], e[3]), e[1], mach.length % 2 ? "alt" : "", e[2]));
        });
        var power = Object.keys(m.power_problem_min);
        main.appendChild(card("Die Maschine", "Gesundheit & Wartung", [tiles(mach),
            power.length ? h("p", { class: "note", text: "Stromversorgung und Wärme, Minuten mit Problemen: " + power.map(function (k) {
                return (POWER[k] || k) + " " + H.num(m.power_problem_min[k]); }).join(", ") }) : null,
            m.last_update_ts ? h("p", { class: "note", text: "Letztes Update: " + H.dateTime(m.last_update_ts) }) : null]));

        // ----------------------------------------------------------- fun
        var f = s.fun;
        main.appendChild(card("Zahlenspielereien", "", [tiles([
            H.tile(H.num(f.bathtubs, 2), "Badewannen (150 l)"),
            H.tile(H.num(f.bottles_070), "Flaschen à 0,7 l", "alt"),
            H.tile(H.num(f.shots_2cl), "Schnapsgläser (2 cl)"),
            H.tile(H.num(f.coffee_cups), "Kaffeetassen", "alt"),
            H.tile(H.num(f.per_hour_avg, 1), "Drinks pro Stunde (Ø)"),
            H.tile(H.num(s.doom.plays), "Mal Doom gespielt", "alt"),
            H.tile(H.dur(s.doom.seconds), "Doom-Spielzeit")
        ])]));

        return main;
    }

    function status(s) {
        var live = H.$("live"), text = H.$("live-text");
        var dosing = s.live && s.live.state === "dosing";
        live.className = "live" + (dosing ? " busy" : "");
        text.textContent = H.liveText(s.live);
    }

    function clockHint(s) {
        var drift = Date.now() / 1000 - s.clock.server_time;
        var box = H.clear(H.$("clock-hint"));
        if (Math.abs(drift) > 300) {
            box.appendChild(h("div", { class: "hint", text: "Die Uhr der Maschine weicht um " + H.dur(Math.abs(drift)) + " von deinem Gerät ab – " +
                "Uhrzeiten und Tageswerte stimmen dann möglicherweise nicht." }));
        }
    }

    function load() {
        H.getJSON("/api/stats").then(function (s) {
            last = s;
            var main = H.$("main");
            H.clear(main).appendChild(render(s));
            status(s);
            clockHint(s);
            H.$("foot").textContent = "Stand " + H.dateTime(s.generated_at) + " · aktualisiert sich alle " + REFRESH_MS / 1000 +
                " s · öffentliche Statistik ohne personenbezogene Daten";
        }).catch(function () {
            H.$("live-text").textContent = "keine Verbindung";
            if (!last) H.clear(H.$("main")).appendChild(H.empty("Keine Verbindung zur Maschine"));
        });
    }

    H.themeButton(H.$("theme-btn"));
    load();
    setInterval(function () { if (!document.hidden) load(); }, REFRESH_MS);
    document.addEventListener("visibilitychange", function () { if (!document.hidden) load(); });
})();
