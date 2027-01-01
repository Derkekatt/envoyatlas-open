(() => {
    "use strict";
    if (!document.getElementById("spectator-status")) return;
    // The page comes without the map: refresh() asks for it at once.
    let data = null, shown = "", view, drag, selected = "";
    const svg = document.getElementById("spectator-map"), ns = "http://www.w3.org/2000/svg";
    const text = (id, value) => { document.getElementById(id).textContent = value; };
    function node(tag, attributes = {}, value = null) {
        const item = document.createElementNS(ns, tag);
        Object.entries(attributes).forEach(([key, attribute]) => item.setAttribute(key, attribute));
        if (value !== null) item.textContent = value;
        return item;
    }
    function applyView() {
        if (!view) return;
        svg.setAttribute("viewBox", `${view.x} ${view.y} ${view.width} ${view.height}`);
        const matrix = svg.getScreenCTM(), scale = matrix ? Math.hypot(matrix.a, matrix.b) : 1;
        // Units and supply centres grow and shrink with the zoom, within the
        // shared screen limits (map-labels.js), where a unit's symbol comes from too.
        const sizes = data.map.symbol_sizes || {};
        const unitPixels = window.mapSymbols?.pixels("unit", Number(sizes.unit), scale) ?? 23;
        const scPixels = window.mapSymbols?.pixels("sc", Number(sizes.sc), scale) ?? 10;
        svg.querySelectorAll("[data-symbol=unit]").forEach(item => item.setAttribute("transform", `scale(${unitPixels / 23 / (scale || 1)})`));
        svg.querySelectorAll("[data-symbol=sc]").forEach(item => item.setAttribute("transform", `scale(${scPixels / 24 / (scale || 1)})`));
        svg.querySelectorAll("[data-region-label]").forEach(item => item.style.strokeWidth = 2 / (scale || 1));
        window.mapRegionLabels?.refresh();
    }
    function regionInfo(region) {
        selected = region.id;
        svg.querySelectorAll("[data-region]").forEach(item => item.classList.toggle("is-selected", item.dataset.region === selected));
        const names = {land: "land", sea: gettext("sjø"), coast: gettext("kyst"), blocked: gettext("blokkert område")};
        const units = data.units.filter(unit => unit.base === region.id).map(unit => {
            const nation = data.nations.find(item => item.id === unit.nation);
            return `${nation?.name || gettext("Ukjent land")}: ${unit.type === "Army" ? gettext("hær") : gettext("flåte")}${unit.dislodged ? gettext(" (fordrevet)") : ""}`;
        });
        text("spectator-region", `${region.name} · ${names[region.terrain] || region.terrain}${region.supply_center ? gettext(" · forsyningssenter") : ""}${units.length ? " · " + units.join("; ") : ""}`);
    }
    function label(region, coast = false) {
        if (region.open_sea_slot) return node("text", {x: region.label_x, y: region.label_y, class: "open-sea-slot-label", style: `font-size:${region.label_font_size || 10}px`, "aria-hidden": "true"}, String(region.slot_index || String(region.id).match(/--o[sl](\d+)$/)?.[1] || ""));
        const item = node("text", {x: region.label_x, y: region.label_y, "data-region-label": region.id || region.region,
            "data-label-name": region.name, "data-label-areas": region.label_areas || "[]", "data-label-kind": coast ? "coast" : "region",
            "data-label-manual": String(Boolean(region.label_manual)), "data-label-size-manual": String(Boolean(region.label_size_manual)),
            "data-label-size": region.label_font_size || 12, "data-label-rotation": region.label_rotation || 0}, region.name);
        item.append(node("title", {}, region.name));
        return item;
    }
    function map() {
        if (!view) view = {x: 0, y: 0, width: data.map.width, height: data.map.height};
        svg.replaceChildren();
        for (const [kind, value] of Object.entries(data.map.symbol_sizes || {})) {
            if (["unit", "sc", "label"].includes(kind)) svg.dataset[`symbol${kind[0].toUpperCase()}${kind.slice(1)}`] = value;
        }
        const defs = node("defs"), pattern = node("pattern", {id: "spectator-blocked", width: 8, height: 8, patternUnits: "userSpaceOnUse"});
        pattern.append(node("rect", {width: 8, height: 8, fill: "#c3ccd1", class: "blocked-ground"}), node("path", {d: "M0 8L8 0", stroke: "#8b979e", "stroke-width": 1, class: "blocked-line"}));
        defs.append(pattern);svg.append(defs);
        // Supply centre marks let clicks through to the province; hovering one
        // shows "SC", the province and its owner (map-labels.js).
        const symbols = node("g", {"pointer-events": "none"}), labels = node("g"), occupation = node("g", {"pointer-events": "none"});
        const spacing = 9 * Math.max(Number(data.map.width) || 400, Number(data.map.height) || 300) / 600;
        data.map.regions.forEach(region => {
            // Centres keep their official owner's colour until autumn; another
            // country's unit standing in one is shown with its stripes.
            const description = region.name + (region.occupier_name ? " – " + (region.sc_owner_name
                ? interpolate(gettext("forsyningssenter eid av %(owner)s, besatt av %(occupier)s. Skifter eier etter høsten hvis enheten fortsatt står her."), {owner: region.sc_owner_name, occupier: region.occupier_name}, true)
                : interpolate(gettext("nøytralt forsyningssenter, besatt av %(occupier)s. Blir landets etter høsten hvis enheten fortsatt står her."), {occupier: region.occupier_name}, true)) : "");
            const path = node("path", {d: region.path, fill: region.terrain === "blocked" ? "url(#spectator-blocked)" : region.fill,
                "fill-rule": "evenodd", "data-region": region.id, class: (region.id === selected ? "is-selected" : "") + (region.open_sea_slot ? (region.open_area_kind === "land" ? " open-sea-slot open-land-slot" : " open-sea-slot") : ""), tabindex: 0, role: "button", "aria-label": description});
            path.append(node("title", {}, description));path.addEventListener("click", () => { if (!drag?.moved) regionInfo(region); });
            path.addEventListener("keydown", event => {if (["Enter", " "].includes(event.key)) {event.preventDefault();regionInfo(region);}});svg.append(path);
            if (region.occupier_color) {
                const id = `spectator-occupied-${String(region.occupier_color).replace(/[^0-9a-z]/gi, "")}`;
                if (!defs.querySelector(`#${id}`)) {
                    const stripes = node("pattern", {id, width: spacing, height: spacing, patternUnits: "userSpaceOnUse", patternTransform: "rotate(45)"});
                    stripes.append(node("rect", {width: spacing * .42, height: spacing, fill: region.occupier_color, "fill-opacity": .9}));defs.append(stripes);
                }
                occupation.append(node("path", {d: region.path, "fill-rule": "evenodd", fill: `url(#${id})`, "data-occupied-region": region.id}));
            }
            if (region.supply_center && Number.isFinite(region.sc_x) && Number.isFinite(region.sc_y)) {
                // The owner's drawn marker (map-skins.js), else the shared mark: a ring and a dot in the owner's colour.
                const marker = node("g", {transform: `translate(${region.sc_x} ${region.sc_y})`, "data-supply-for": region.id, "data-sc-tip": window.mapSymbols?.supplyTip?.(region) || "", style: `--sc-fill: ${region.sc_color || "#fff"}`}), symbol = node("g", {"data-symbol": "sc"});
                const art = window.mapSkins?.centre?.(defs, data.sc_skins?.[region.sc_nation], region.sc_color, "spectator");
                symbol.append(...(art ? [art] : [node("circle", {r: 12, class: "sc-star-halo"}), node("circle", {r: 9.2, class: "sc-star"})]));marker.append(symbol);symbols.append(marker);
            }
            labels.append(label(region));
        });
        const canals = node("g", {"pointer-events": "none"});
        data.map.regions.forEach(region => (region.canals || []).forEach(d => canals.append(node("path", {d, class: "map-canal-edge"}), node("path", {d, class: "map-canal-water"}))));
        // The players' chosen country patterns (map-skins.js), under the occupation stripes.
        if (window.mapSkins) svg.append(window.mapSkins.layer(defs, data.map.regions, data.skins, spacing / 9 * 1.2, "spectator"));
        // Water in an amphibious region (like the Danish straits) stays water, over the owner's colour.
        const water = node("g", {"pointer-events": "none", "aria-hidden": "true"});
        data.map.regions.forEach(region => (region.water || []).forEach(d => water.append(node("path", {d, "fill-rule": "evenodd", fill: "#a7d5ea", stroke: "#445044", "stroke-width": .6, "vector-effect": "non-scaling-stroke", class: "play-water-area", "data-water-for": region.id}))));
        svg.append(occupation, water, node("path", {d: data.map.border_path, fill: "none", stroke: "#445044", "stroke-width": 1, "pointer-events": "none"}), canals, symbols, labels);
        data.map.coasts.forEach(coast => labels.append(label(coast, true)));
        data.units.forEach(unit => {
            const holder = node("g", {transform: `translate(${unit.x} ${unit.y})`, class: "spectator-unit" + (unit.dislodged ? " is-dislodged" : ""), "data-unit-location": unit.location, "data-unit-region": unit.base});
            // As on the game map: a dislodged unit stands a little to the lower right, in a red ring.
            const glyph = node("g", {"data-symbol": "unit"}), place = node("g", unit.dislodged ? {transform: "translate(15 11)"} : {});
            // A player's drawn troops (map-skins.js), else the usual symbol.
            place.append(node("circle", {r: 11.5, class: "spectator-unit-ring"}),
                window.mapSkins?.unit?.(defs, data.unit_skins?.[unit.nation], unit.type, unit.color, "spectator") || window.mapSymbols.unit(unit.type, unit.color));
            glyph.append(place);holder.append(glyph);holder.addEventListener("click", event => {event.stopPropagation();const region = data.map.regions.find(item => item.id === unit.base);if (region) regionInfo(region);});svg.append(holder);
        });
        applyView();window.mapRegionLabels?.register(svg);
    }
    function render() {
        const historic = data.history_view;
        const winners = (data.result.winners || []).map(id => data.nations.find(nation => nation.id === id)?.name).filter(Boolean);
        text("spectator-phase", historic ? interpolate(gettext("Historikk: %(value1)s · %(value2)s"), {value1: (historic.label), value2: (historic.stage === "before" ? gettext("før behandling") : gettext("etter behandling"))}, true) : data.phase.label + (data.party.status === "finished" ? interpolate(gettext(" · Avsluttet%(value1)s"), {value1: (winners.length ? gettext(". Vinner: ") + winners.join(", ") : gettext(" uten vinner"))}, true) : ""));
        text("spectator-leaderboard-label", historic ? gettext("SC i valgt historisk stilling") : gettext("Gjeldende SC-eierskap"));
        const list = document.getElementById("spectator-leaderboard");list.replaceChildren();
        data.leaderboard.rows.forEach(row => {
            const li = document.createElement("li"), swatch = document.createElement("span"), words = document.createElement("span");
            swatch.className = "spectator-country";swatch.style.backgroundColor = row.color;
            const status = row.status && row.status !== gettext("Aktiv") ? row.status : "";
            words.textContent = interpolate(gettext("%(value1)s. %(value2)s: %(value3)s SC%(value4)s"), {value1: (row.rank), value2: (row.name), value3: (row.sc), value4: (status ? " · " + status : "")}, true);li.append(swatch, words);
            if (row.pending_gain || row.pending_loss) {
                const pending = document.createElement("small"), values = {gain: row.pending_gain || 0, loss: row.pending_loss || 0};
                pending.className = "spectator-pending";
                pending.textContent = " " + (values.gain && values.loss ? interpolate(gettext("Etter høsten hvis stillingen holder: +%(gain)s / −%(loss)s"), values, true)
                    : values.gain ? interpolate(gettext("Etter høsten hvis stillingen holder: +%(gain)s"), values, true) : interpolate(gettext("Etter høsten hvis stillingen holder: −%(loss)s"), values, true));
                li.append(pending);
            }
            list.append(li);
        });
        const victory = document.getElementById("spectator-victory");victory.replaceChildren();
        (data.leaderboard.victory_rules || []).forEach(rule => {const p = document.createElement("p");p.textContent = typeof rule === "string" ? rule : rule.description || rule.label || "";victory.append(p);});
        if (data.leaderboard.sc_target) {const p = document.createElement("p");p.textContent = interpolate(gettext("SC-mål: %(value1)s"), {value1: (data.leaderboard.sc_target)}, true);victory.append(p);}
        const outcomes = document.getElementById("spectator-outcomes");outcomes.replaceChildren();
        text("spectator-outcomes-help", data.fog ? gettext("Partiet spilles med tåke i krigen. Stillingen, ordrene og utfallene vises når partiet er ferdig.") : historic ? gettext("Offentlige ordre og utfall fra den valgte, ferdigbehandlede fasen.") : gettext("Velg en ferdigbehandlet fase over kartet for å lese offentlige ordre og utfall. Nåværende ordre er hemmelige."));
        data.outcomes.forEach(outcome => {const li = document.createElement("li");li.textContent = `${outcome.text} — ${outcome.explanation}`;outcomes.append(li);});
        const select = document.getElementById("spectator-record"), current = select.dataset.record ?? select.value;
        delete select.dataset.record;  // The phase in the address; after that, what the visitor has chosen.
        select.replaceChildren(new Option(gettext("Gjeldende offentlig stilling"), ""), ...data.history.map(record => new Option(record.label, record.id)));
        select.value = current;
        map();
    }
    function zoom(factor, anchor) {
        if (!view) return;
        const width = Math.max(data.map.width / 20, Math.min(data.map.width, view.width * factor));
        const ratio = width / view.width;
        const center = anchor || {x: view.x + view.width / 2, y: view.y + view.height / 2};
        view = {x: center.x - (center.x - view.x) * ratio,
            y: center.y - (center.y - view.y) * ratio, width, height: view.height * ratio};
        applyView();
    }
    document.getElementById("spectator-zoom-in").addEventListener("click", () => zoom(.75));
    document.getElementById("spectator-zoom-out").addEventListener("click", () => zoom(1.33));
    document.getElementById("spectator-zoom-reset").addEventListener("click", () => {if (!data) return;view = {x: 0, y: 0, width: data.map.width, height: data.map.height};applyView();});
    svg.addEventListener("wheel", event => {
        if (!event.ctrlKey || !view || drag) return;
        const matrix = svg.getScreenCTM();
        if (!matrix) return;
        event.preventDefault();
        zoom(event.deltaY < 0 ? .8 : 1.25,
            new DOMPoint(event.clientX, event.clientY).matrixTransform(matrix.inverse()));
    }, {passive: false});
    svg.addEventListener("pointerdown", event => {if (event.button !== 0 || !view) return;drag = {x: event.clientX, y: event.clientY, original: {...view}, moved: false};});
    window.addEventListener("pointermove", event => {if (!drag || !event.buttons) return;const matrix = svg.getScreenCTM();if (!matrix) return;const dx = (event.clientX - drag.x) / matrix.a, dy = (event.clientY - drag.y) / matrix.d;if (Math.abs(event.clientX - drag.x) + Math.abs(event.clientY - drag.y) > 5) drag.moved = true;if (drag.moved) {view.x = drag.original.x - dx;view.y = drag.original.y - dy;applyView();}});
    window.addEventListener("pointerup", () => {setTimeout(() => {drag = null;}, 0);});
    window.addEventListener("resize", applyView);
    async function refresh() {
        // One request at a time; sooner again while there is no map yet.
        const again = () => setTimeout(refresh, data ? 10000 : 3000);
        if (document.hidden && data) return again();
        try {
            const url = new URL(document.getElementById("spectator-status").dataset.url, location.origin);url.search = location.search;
            // Revalidate with the ETag: an unchanged public position costs a 304.
            const response = await fetch(url, {credentials: "same-origin", cache: "no-cache"});
            if ([403, 404].includes(response.status)) {svg.replaceChildren();text("spectator-status", gettext("Dette partiet er ikke lenger tilgjengelig for offentlige tilskuere."));return;}
            if (!response.ok) throw new Error(response.status);
            // A huge map that the map worker is drawing (status 202): keep the old picture.
            if (response.status === 202) text("spectator-status", gettext("Kartet tegnes … Store kart tar litt tid første gang, og kartet kommer av seg selv."));
            else {
                // Draw again only when something is new: a large map takes a moment, and the chosen region would lose its focus.
                const tag = response.headers.get("ETag") || "";
                if (!data || !tag || tag !== shown) {data = await response.json();render();shown = tag;}
                text("spectator-status", gettext("Offentlig stilling oppdatert."));
            }
        } catch (_) {text("spectator-status", gettext("Kunne ikke oppdatere akkurat nå. Prøver igjen automatisk."));}
        again();
    }
    refresh();
})();
