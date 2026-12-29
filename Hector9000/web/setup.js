/* Admin dashboard: drinks, bottle positions and switches, the same settings as on the display.
 * Nothing is kept here: the controller and the display tell what counts, and every change goes to them. */
window.HectorSetup = function (ui) {
    "use strict";
    var h = H.h, STEP = 5;
    var setup = null, fresh = false, asked = null, failed = false;
    var edit = null;            // the drink in the editor: {id, name, ml: {code: ml}, amount: drink or null}
    var moved = {};             // position -> code, chosen but not saved
    var added = { name: "", alcohol: false };

    function button(label, click, cls, disabled) {
        return h("button", { class: "btn " + (cls || ""), type: "button", disabled: disabled, text: label, onclick: click });
    }
    function busy() { return ui.state().live.state === "dosing"; }
    function sw() { return ui.state().switches || {}; }
    function known(code) { return setup.ingredients.filter(function (i) { return i.code === code; })[0] || { code: code, name: code }; }

    // the controller tells everything at once. now: something was changed, whoever waits for this draws the page
    function load(now) {
        if (!ui.state() || !ui.visible()) return Promise.resolve();
        if (asked) return now ? asked.then(function () { return load(true); }) : asked;      // the answer on its way may be older than the change
        asked = H.getJSON("/api/admin/setup").then(function (data) {
            failed = !data.setup;
            setup = data.setup;
            fresh = data.fresh;
            if (ui.state()) ui.state().switches = data.switches;
        }).catch(function () { failed = true; fresh = false; }).then(function () { asked = null; if (!now) ui.refresh(); });
        return asked;
    }

    function waiting() {
        return h("div", {}, [H.empty(busy() ? "Hector macht gerade einen Drink, danach geht es hier weiter" : failed ? "Hectors Steuerung antwortet nicht" : "Lade …"),
            failed ? h("div", { class: "actions" }, button("Noch einmal versuchen", function () { failed = false; ui.render(); load(); })) : null]);
    }
    function state() {
        return busy() ? h("div", { class: "hint", text: "Hector macht gerade einen Drink. Änderungen hier gehen danach wieder." })
            : fresh ? null : h("div", { class: "hint bad", text: "Hectors Steuerung antwortet gerade nicht, das ist der letzte bekannte Stand." });
    }

    // -------------------------------------------------------------- drinks ---
    function spirits(d) { return d.ingredients.filter(function (i) { return i.alcohol; }); }
    function openEditor(id, name, items, amount) {
        edit = { id: id, name: name, ml: {}, amount: amount || null, sent: false };
        items.forEach(function (i) { edit.ml[i.code] = i.ml; });
        ui.render();
        window.scrollTo(0, 0);
    }
    function closeEditor() { edit = null; ui.render(); }

    function drinkCard(d) {
        var lacks = (sw().missing || {})[String(d.id)], hideable = d.hidden || d.available;
        return h("div", { class: "item" + (d.hidden || !d.available || lacks ? " off" : "") }, [
            h("div", { class: "what" }, [h("h3", { text: d.name }),
                h("div", { text: d.ingredients.map(function (i) { return i.name + " " + i.ml + " ml"; }).join(" · ") })]),
            h("div", {}, [d.alcohol ? H.pill("Alkohol", "muted") : null, " ", d.own ? H.pill("eigener") : null, " ",
                d.hidden ? H.pill("ausgeblendet", "warning") : null, " ", !d.available ? H.pill("Flasche nicht angeschlossen", "error") : null, " ",
                lacks ? H.pill("fehlt: " + lacks.join(", "), "error") : null]),
            h("div", { class: "actions" }, [
                d.own ? button("Bearbeiten", function () { openEditor(d.id, d.name, d.ingredients); }, "small fill", busy())
                    : spirits(d).length ? button("Alkoholmenge", function () { openEditor(d.id, d.name, spirits(d), d); }, "small fill", busy()) : null,
                d.own ? null : button("Als eigenen kopieren", function () { openEditor(null, "", d.ingredients); }, "small", busy()),
                button(d.hidden ? "Wieder anzeigen" : "Ausblenden", function () { ui.run("hide_drink", { id: d.id, hidden: !d.hidden }); }, "small", busy() || !hideable)])]);
    }

    // what goes into the glass, in this order: spirits first, then the most first (as on the display)
    function items() {
        return Object.keys(edit.ml).filter(function (c) { return edit.ml[c] > 0; }).map(function (c) { return { code: c, ml: edit.ml[c], alcohol: known(c).alcohol }; })
            .sort(function (a, b) { return (b.alcohol ? 1 : 0) - (a.alcohol ? 1 : 0) || b.ml - a.ml; });
    }
    function sum(list) { return list.reduce(function (n, i) { return n + i.ml; }, 0); }
    // why there cannot be so much of it, null if there can
    function limit(code, ml) {
        var L = setup.limits, before = edit.ml[code] || 0, now = items();
        if (edit.amount) return ml > L.spirit_ml[1] ? "Höchstens " + L.spirit_ml[1] + " ml" : ml < L.spirit_ml[0] ? "Mindestens " + L.spirit_ml[0] + " ml" : null;
        if (ml <= before) return null;
        if (!before && now.length >= L.ingredients) return "Höchstens " + L.ingredients + " Zutaten";
        if (known(code).alcohol && sum(now.filter(function (i) { return i.alcohol; })) - before + ml > L.spirit_ml[1]) return "Höchstens " + L.spirit_ml[1] + " ml Alkohol";
        return sum(now) - before + ml > L.max_ml ? "Höchstens " + L.max_ml + " ml zusammen" : null;
    }
    function amountRow(code, total) {
        var ing = known(code), out = h("b"), row, less, more;
        function show() {
            var ml = edit.ml[code] || 0;
            out.textContent = ml ? ml + " ml" : "–";
            row.className = "amount" + (ml ? " in" : "");
            total();
        }
        function change(up) {
            var ml = edit.ml[code] || 0, next = up ? (Math.floor(ml / STEP) + 1) * STEP : (Math.ceil(ml / STEP) - 1) * STEP;
            var no = !up && !edit.amount ? null : limit(code, next);
            if (no) { H.toast(no, true); return; }
            edit.ml[code] = Math.max(0, next);
            show();
        }
        less = h("button", { class: "btn", type: "button", text: "−", "aria-label": "weniger " + ing.name, onclick: function () { change(false); } });
        more = h("button", { class: "btn", type: "button", text: "+", "aria-label": "mehr " + ing.name, onclick: function () { change(true); } });
        row = h("div", { class: "amount" }, [h("span", {}, [ing.name, " ", ing.alcohol ? H.pill("Alk", "muted") : null]), less, out, more]);
        row.show = show;
        return row;
    }
    function save() {
        if (edit.sent) return;
        var name = edit.name.trim().replace(/\s+/g, " "), list = items(), args;
        if (edit.amount) {
            args = { name: edit.amount.name, ml: {} };
            spirits(edit.amount).forEach(function (i) { if (edit.ml[i.code] !== i.ml) args.ml[i.code] = edit.ml[i.code]; });
            if (!Object.keys(args.ml).length) { closeEditor(); return; }
        } else {
            if (!name) { H.toast("Der Cocktail braucht einen Namen", true); return; }
            if (!list.length) { H.toast("Es ist noch nichts drin", true); return; }
            var little = list.filter(function (i) { return i.ml < setup.limits.min_ml; })[0];
            if (little) { H.toast(known(little.code).name + ": mindestens " + setup.limits.min_ml + " ml", true); return; }
            args = { name: name, ingredients: list.map(function (i) { return { code: i.code, ml: i.ml }; }) };
            if (edit.id !== null) args.id = edit.id;
        }
        edit.sent = true;
        ui.run(edit.amount ? "drink_alcohol" : "save_drink", args, function (r) { if (r.ok) edit = null; }).then(function () { if (edit) edit.sent = false; });
    }
    function editor() {
        var here = setup.positions.filter(function (p) { return p.code; }).map(function (p) { return p.code; });
        if (!edit.amount) Object.keys(edit.ml).forEach(function (c) { if (here.indexOf(c) < 0) delete edit.ml[c]; });     // its bottle is gone
        var codes = edit.amount ? spirits(edit.amount).map(function (i) { return i.code; }) : here;
        var total = h("strong"), rows = codes.map(function (c) { return amountRow(c, count); });
        function count() {
            total.textContent = edit.amount ? "" : "Zusammen " + sum(items()) + " ml von höchstens " + setup.limits.max_ml + " ml";
        }
        rows.forEach(function (r) { r.show(); });
        var name = h("input", { type: "text", class: "wide", maxlength: setup.limits.name, value: edit.name, autocomplete: "off", "aria-label": "Name des Cocktails",
            oninput: function () { edit.name = name.value; } });
        return h("section", { class: "card" }, [ui.head(edit.amount ? edit.name + ": Alkoholmenge" : edit.id === null ? "Neuer Cocktail" : "Cocktail bearbeiten"),
            edit.amount ? h("p", { class: "note", text: "Der Becher bleibt gleich voll, die anderen Zutaten gleichen es aus." + spirits(edit.amount).map(function (i) {
                return i.recipe_ml ? " Im Rezept: " + i.recipe_ml + " ml " + i.name + "." : ""; }).join("") })
                : h("label", { class: "formrow" }, [h("span", { class: "lbl", text: "Name" }), name]),
            h("div", { class: "grid cols-2" }, rows), h("p", {}, total),
            h("div", { class: "actions" }, [button("Speichern", save, "fill", busy()), button("Abbrechen", closeEditor),
                edit.id !== null && !edit.amount ? ui.danger("Cocktail löschen", "delete_drink", { id: edit.id }, "danger", busy(), function (r) { if (r.ok) edit = null; }) : null])]);
    }
    function drinks() {
        if (!setup) return waiting();
        if (edit) return h("div", {}, [state(), editor()]);
        function byName(a, b) { return a.name.localeCompare(b.name, "de"); }
        var own = setup.drinks.filter(function (d) { return d.own; }).sort(byName), rest = setup.drinks.filter(function (d) { return !d.own; }).sort(byName);
        return h("div", {}, [state(),
            h("section", { class: "card" }, [ui.head("Eigene Cocktails", own.length + " von " + setup.limits.drinks),
                h("div", { class: "actions", style: "margin-bottom:12px" }, button("Neuer Cocktail", function () { openEditor(null, "", []); }, "fill", busy() || own.length >= setup.limits.drinks)),
                own.length ? h("div", { class: "grid items" }, own.map(drinkCard)) : H.empty("Noch keine eigenen Cocktails")]),
            h("section", { class: "card" }, [ui.head("Feste Cocktails", "was mit den Flaschen geht"),
                h("div", { class: "grid items" }, rest.map(drinkCard)),
                h("p", { class: "note", text: "Name oder Rezept eines festen Cocktails ändern: als eigenen kopieren, unter neuem Namen speichern und den festen ausblenden." })])]);
    }

    // ------------------------------------------------------------- bottles ---
    function place(p) {
        var now = moved[p.position] === undefined ? p.code : moved[p.position], changed = now !== p.code, s = sw();
        var empty = s.empty.indexOf(p.code) >= 0, locked = s.locked.indexOf(p.code) >= 0;
        var elsewhere = setup.positions.filter(function (o) { return o.position !== p.position; }).map(function (o) { return o.code; });
        var pick = h("select", { "aria-label": "Platz " + p.position }, [h("option", { value: "", text: "– nichts angeschlossen –", selected: !now })].concat(
            setup.ingredients.filter(function (i) { return elsewhere.indexOf(i.code) < 0; }).sort(function (a, b) { return a.name.localeCompare(b.name, "de"); })
                .map(function (i) { return h("option", { value: i.code, selected: i.code === now, text: i.name + (i.alcohol ? " (Alkohol)" : "") }); })));
        pick.addEventListener("change", function () { moved[p.position] = pick.value; ui.render(); });
        return h("div", { class: "item" + (p.code && !empty && !locked ? "" : " off") }, [
            h("h3", {}, ["Platz " + p.position + " ", empty ? H.pill("leer", "error") : null, " ", locked ? H.pill("gesperrt", "warning") : null]), pick,
            h("div", { class: "actions" }, changed ? [
                button("Übernehmen", function () { ui.run("set_position", { position: p.position, code: now }, function (r) { if (r.ok) delete moved[p.position]; }); }, "small fill", busy()),
                button("Verwerfen", function () { delete moved[p.position]; ui.render(); }, "small")] : !p.code ? [] : [
                empty ? button("Aufgefüllt", function () { ui.run("refill", { code: p.code }); }, "small fill")
                    : button("Ist leer", function () { ui.run("bottle_empty", { code: p.code }); }, "small"),
                button(locked ? "Freigeben" : "Sperren", function () { ui.run("bottle_lock", { code: p.code, on: !locked }); }, "small" + (locked ? " fill" : ""))])]);
    }
    function ingredients() {
        var mine = setup.ingredients.filter(function (i) { return i.custom; });
        var name = h("input", { type: "text", class: "wide", maxlength: setup.limits.name, value: added.name, autocomplete: "off", placeholder: "z. B. Kirschsaft",
            "aria-label": "Name der Zutat", oninput: function () { added.name = name.value; } });
        return h("section", { class: "card" }, [ui.head("Neue Zutat", "danach lässt sie sich oben anschließen"),
            h("label", { class: "formrow" }, [h("span", { class: "lbl", text: "Name" }), name]),
            h("div", { class: "actions" }, [
                button("Ohne Alkohol", function () { added.alcohol = false; ui.render(); }, added.alcohol ? "" : "on"),
                button("Mit Alkohol", function () { added.alcohol = true; ui.render(); }, added.alcohol ? "on" : "")]),
            h("div", { class: "actions", style: "margin-top:12px" }, [
                button("Zutat anlegen", function () {
                    if (!added.name.trim()) { H.toast("Die Zutat braucht einen Namen", true); return; }
                    ui.run("save_ingredient", { name: added.name.trim(), alcohol: added.alcohol }, function (r) { if (r.ok) added = { name: "", alcohol: false }; });
                }, "fill", busy())]),
            mine.length ? H.table(["Angelegte Zutaten", "", ""], mine.map(function (i) {
                return [i.name, i.alcohol ? H.pill("Alk", "muted") : "", ui.danger("Löschen", "delete_ingredient", { code: i.code }, "small danger", busy())];
            })) : null]);
    }
    function positions() {
        if (!setup) return h("section", { class: "card" }, [ui.head("Flaschenplätze"), waiting()]);
        return h("div", {}, [state(), h("section", { class: "card" }, [ui.head("Flaschenplätze", "was wo angeschlossen ist"),
            h("div", { class: "grid items" }, setup.positions.map(place)),
            h("p", { class: "note", text: "Gilt sofort, das Menü passt sich an. „Sperren“ nimmt alle Drinks mit dieser Flasche heraus, ohne sie als leer zu melden." })]), ingredients()]);
    }

    // ------------------------------------------------------------ switches ---
    function choice(title, text, now, options, pick) {
        return h("div", { class: "switch" }, [h("h3", { text: title }), text ? h("div", { text: text }) : null,
            h("div", { class: "actions" }, options.map(function (o) {
                return h("button", { class: "btn" + (o[0] === now ? " on" : ""), type: "button", "aria-pressed": o[0] === now ? "true" : "false", text: o[1],
                    onclick: function () { if (o[0] !== now) pick(o[0]); } });
            }))]);
    }
    // the display plays it when somebody taps on "Don Hector", and the bell rings along
    var sending = false;
    function sendFilm(file) {
        if (!file || sending) return;
        sending = true;
        ui.render();
        fetch("/api/admin/film", { method: "POST", credentials: "same-origin", headers: { "Content-Type": "video/mp4", "X-Hector-Admin": "1" }, body: file })
            .then(function (r) { return r.json().catch(function () { return { ok: false, error: "HTTP " + r.status }; }); })
            .catch(function () { return { ok: false, error: "Keine Verbindung" }; })
            .then(function (r) {
                sending = false;
                H.toast(r.ok ? "Film gespeichert" : r.error, !r.ok);
                if (r.ok) ui.state().film = { size: file.size, offset_ms: (ui.state().film || {}).offset_ms || 0 };
                ui.render();
            });
    }
    function film() {
        var f = ui.state().film || { size: 0, offset_ms: 0 }, ms = f.offset_ms;
        var file = h("input", { type: "file", accept: "video/mp4", "aria-label": "Film als MP4", disabled: sending, onchange: function () { sendFilm(file.files[0]); } });
        function move(by) { return button((by < 0 ? "− " : "+ ") + Math.abs(by) + " ms", function () { ui.run("film_offset", { ms: ms + by }); }, "small", Math.abs(ms + by) > 500); }
        return h("section", { class: "card" }, [ui.head("Film zum „Don Hector“", f.size ? H.num(f.size / 1e6, 1) + " MB gespeichert" : "der mitgelieferte"),
            h("label", { class: "formrow" }, [h("span", { class: "lbl", text: sending ? "Wird übertragen …" : f.size ? "Ersetzen (MP4)" : "Hochladen (MP4)" }), file]),
            h("div", { class: "switch" }, [h("h3", { text: "Glocke zum Film: " + (ms ? Math.abs(ms) + " ms " + (ms < 0 ? "früher" : "später") : "genau wie berechnet") }),
                h("div", { class: "actions" }, [move(-100), move(-20), move(20), move(100)])]),
            f.size ? h("div", { class: "actions" }, ui.danger("Eigenen Film löschen", "film_delete", {}, "small danger")) : null,
            h("p", { class: "note", text: "Ein eigener Film ersetzt den mitgelieferten und liegt nur auf dieser Maschine. Gemixt wird dabei nichts." })]);
    }
    function switches() {
        var s = sw(), alcohol = s.no_alcohol === null ? null : !s.no_alcohol;
        return h("div", { class: "grid cols-2" }, [
            h("section", { class: "card" }, [ui.head("Betrieb"),
                s.fault ? h("div", { class: "hint bad", text: "Außer Betrieb: " + (s.fault.reason || "von Hand gemeldet") + ". „Offen“ hebt das auf." }) : null,
                choice("Gerät", "Gesperrt: Gäste können nicht bestellen. Aus: dazu Bildschirm und LEDs dunkel.", s.service || "open",
                    [["open", "Offen"], ["locked", "Gesperrt"], ["off", "Aus"]], function (v) { ui.run("service", { state: v }); }),
                s.fault ? null : h("div", { class: "switch" }, [h("h3", { text: "Störung" }), h("div", { text: "Sperrt Hector und sagt der Technik im Chat Bescheid." }),
                    h("div", { class: "actions" }, ui.danger("Außer Betrieb melden", "fault", {}))]),
                choice("Alkohol", alcohol === null ? "Das Display antwortet nicht, dort ist diese Sperre gespeichert." : "Gesperrt: „Bestellen“ sagt bei Drinks mit Alkohol, dass es sie erst abends gibt.",
                    alcohol, [[true, "Frei"], [false, "Gesperrt"]], function (v) { ui.run("alcohol", { on: v }); })]),
            h("section", { class: "card" }, [ui.head("Waage"),
                choice("Glasprüfung", "Prüft vor dem Mixen, ob ein leeres Glas dasteht.", s.glass_check, [[true, "An"], [false, "Aus"]], function (v) { ui.run("glass_check", { on: v }); }),
                choice("Becher-Stopp", "Stoppt die Pumpe, wenn das Gewicht um so viel springt.", s.cup_stop, [[0, "Aus"], [10, "10 g"], [20, "20 g"], [40, "40 g"]],
                    function (v) { ui.run("cup_stop", { grams: v }); }),
                h("p", { class: "note", text: "Waage eichen und einzelne Pumpen testen geht nur am Display, weil dabei jemand davorstehen muss." })]),
            film(),
            h("section", { class: "card" }, [ui.head("Aussehen"),
                choice("LEDs", "", s.led, [["theme", "Wie Display"], ["random", "Zufall"], ["idle", "Ruhe"], ["off", "Aus"]], function (v) { ui.run("led_mode", { mode: v }); }),
                choice("Farbe des Displays", "", s.theme, H.THEMES, function (v) { ui.run("theme", { theme: v }); }),
                choice("Länderflaggen", s.flags === null ? "Das Display antwortet nicht, dort ist das gespeichert." : "Flaggen und Farben hinter den Sprachen der ersten Frage.",
                    s.flags, [[true, "An"], [false, "Aus"]], function (v) { ui.run("flags", { on: v }); })])]);
    }

    return { load: load, drinks: drinks, positions: positions, switches: switches };
};
