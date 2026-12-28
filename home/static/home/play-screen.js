(() => {
    "use strict";
    const bootstrapNode = document.getElementById("play-bootstrap");
    if (!bootstrapNode) return;
    let bootstrap;
    try { bootstrap = JSON.parse(bootstrapNode.textContent); } catch (_) { return; }
    if (!bootstrap?.data_url || !bootstrap?.action_url) return;
    const $ = id => document.getElementById(id);
    // Solo: one player gives the orders for every country (practice.py).
    const solo = !!bootstrap.solo;
    const screen = $("play-screen"), svg = $("play-map");
    if (!screen || !svg || screen.dataset.playConnected) return;
    screen.dataset.playConnected = "true";
    $("play-loading").hidden = false;
    const NS = "http://www.w3.org/2000/svg";
    const names = {hold: gettext("Hold"), move: gettext("Flytt"), move_via_convoy: gettext("Flytt med konvoi"), support: gettext("Støtt"), support_hold: gettext("Støtt hold"), support_move: gettext("Støtt flytting"), convoy: gettext("Konvoier hær"), retreat: gettext("Retrett"), build: gettext("Bygg enhet"), disband: gettext("Fjern enhet"), core: gettext("Coring")};
    // Unit glyphs (glyph units, about 23 across), shared by the map and the order ring.
    const GLYPHS = {Fleet: "M -9 3 L 9 3 L 5 8 L -5 8 Z M 0 -9 L 0 2 L -8 1 Z M 2 -7 L 8 1 L 2 1 Z", Army: "M -7 -8 L 7 -8 L 7 1 Q 6 6 0 9 Q -6 6 -7 1 Z", ArmyMark: "M -3 -3 L 3 3 M 3 -3 L -3 3"};
    const state = {data: null, selected: "", guide: null, options: null, optionRevision: 0, dataRevision: 0, refreshQueued: false, refreshFailed: false, view: null, busy: false, loading: false, startValues: {}, startDirty: false, selectedStart: "", drag: null, wasDragged: false, history: "", historyStage: "before", saveState: ""};
    const historyDisabled = new Map();
    Object.assign(state, {static: null, staticLocations: new Map(), etag: "", etagKey: ""});
    state.startEditing = false;
    state.popupSuppressed = false;
    state.focusOrder = "";
    state.flash = "";
    Object.assign(state, {startDrafts: new Map(), nextPlace: null, pickCountry: false});
    if ($("play-leaderboard") && window.matchMedia("(max-width: 850px)").matches) $("play-leaderboard").open = false;
    const base = value => String(value || "").split("/")[0];
    const node = (tag, attrs = {}, content) => {
        const item = document.createElement(tag);
        for (const [key, value] of Object.entries(attrs)) item.setAttribute(key, value);
        if (content !== undefined) item.textContent = content;
        return item;
    };
    const shape = (tag, attrs = {}, content) => {
        const item = document.createElementNS(NS, tag);
        for (const [key, value] of Object.entries(attrs)) if (value !== undefined && value !== null) item.setAttribute(key, value);
        if (content !== undefined) item.textContent = content;
        return item;
    };
    const button = (text, handler, attrs = {}) => {
        const item = node("button", {type: "button", ...attrs}, text);
        item.addEventListener("click", event => { event.stopPropagation(); handler(event); });
        return item;
    };
    // The game master decides the battles (home/battles.py, play-battles.js):
    // what the current phase waits for, or null.
    const battleList = window.playBattles({node, save: fields => saveAction(fields), changed: () => battleStatus()});
    const waitingBattles = () => state.history ? null : state.data?.battles || null;
    function url(parameters = {}) {
        const result = new URL(bootstrap.data_url, window.location.origin);
        if (bootstrap.nation) result.searchParams.set("nation", bootstrap.nation);
        for (const [key, value] of Object.entries(parameters)) if (value !== "" && value !== null && value !== undefined) result.searchParams.set(key, value);
        return result;
    }
    function csrf() {
        const match = document.cookie.split(";").map(value => value.trim()).find(value => value.startsWith("csrftoken="));
        return match ? decodeURIComponent(match.slice(10)) : document.querySelector("[name=csrfmiddlewaretoken]")?.value || "";
    }
    function saveStatus(message, kind = "saved") {
        state.saveState = message;
        $("play-save-state").textContent = message;
        $("play-save-state").dataset.state = kind;
    }
    function showError(message) {
        $("play-error-text").textContent = message;
        $("play-error").hidden = !message;
    }
    async function request(endpoint, options = {}, conditional = false) {
        const controller = new AbortController();
        const timeout = window.setTimeout(() => controller.abort(), 25000);
        // A conditional state poll sends the last ETag for the same URL; the
        // server then answers 304 when nothing changed, and nothing is redrawn.
        const key = String(endpoint), headers = {...(options.headers || {})};
        if (conditional && state.etag && state.etagKey === key) headers["If-None-Match"] = state.etag;
        try {
            const response = await fetch(endpoint, {credentials: "same-origin", signal: controller.signal, ...options, headers, ...(conditional ? {cache: "no-store"} : {})});
            if (conditional && response.status === 304) return null;
            // An expired login sends the request on to the login page (HTML).
            if (response.redirected && !(response.headers.get("Content-Type") || "").includes("json")) {
                throw new Error(gettext("Du er ikke logget inn lenger. Trykk «Last inn på nytt» for å logge inn igjen."));
            }
            let result;
            try { result = await response.json(); } catch (_) { throw new Error(gettext("Serveren ga ikke et lesbart svar. Kontroller innloggingen og prøv igjen.")); }
            if (!response.ok || result.ok === false) throw Object.assign(new Error(result.error || gettext("Serveren kunne ikke utføre handlingen. Ingen endring er bekreftet.")), {busy: result.busy === true});
            if (conditional) { state.etag = response.headers.get("ETag") || ""; state.etagKey = key; }
            return result;
        } catch (error) {
            if (error.name === "AbortError") throw new Error(gettext("Serveren svarte ikke i tide. Oppdater og kontroller om endringen ble lagret før du prøver igjen."));
            if (error instanceof TypeError) throw new Error(gettext("Forbindelsen til serveren er brutt. Endringen er ikke bekreftet. Kontroller forbindelsen og prøv igjen."));
            throw error;
        } finally { window.clearTimeout(timeout); }
    }
    async function loadStatic() {
        // The locked map never changes during a game: load it once. Its URL
        // carries a content key, so the browser can keep it between visits.
        if (state.static || !bootstrap.map_url) return state.static;
        let response, result = null;
        for (let checks = 0; ; checks++) {
            response = await fetch(bootstrap.map_url, {credentials: "same-origin"});
            try { result = await response.json(); } catch (_) { result = null; }
            // A huge map is drawn by the map worker the first time (status 202,
            // stored_layout_queue.py): say so, and ask again by itself.
            if (response.status !== 202 || !result?.pending) break;
            $("play-loading").textContent = gettext("Kartet tegnes … Store kart tar litt tid første gang, og kartet kommer av seg selv.");
            $("play-loading").hidden = false;
            await new Promise(resolve => window.setTimeout(resolve, checks < 20 ? 3000 : 10000));
        }
        if (!response.ok || !result?.map) throw new Error((result?.failed && result.error) || gettext("Spillet kunne ikke lastes. Prøv «Oppdater», eller åpne ordre uten kart."));
        state.static = result;
        state.staticLocations = new Map((result.locations || []).map(item => [item.id, item]));
        // Lets narrow screens size the map frame to the map's own shape.
        const ratio = Number(result.map.width) / Number(result.map.height);
        if (Number.isFinite(ratio) && ratio > 0) $("play-map-frame").style.setProperty("--play-map-ratio", ratio.toFixed(3));
        return result;
    }
    function compose(data) {
        // Compact states carry only regions whose colours differ from the
        // static map, and units/sources without coordinates.
        if (!data || data.map || !state.static) return data;
        const overrides = data.regions || {}, map = state.static.map;
        data.map = {...map, regions: map.regions.map(item => overrides[item.id] ? {...item, ...overrides[item.id]} : item)};
        data.locations = state.static.locations;
        data.warnings = state.static.warnings || [];
        const anchor = (id, type = "") => {
            const point = state.staticLocations.get(id) || state.staticLocations.get(base(id)) || {};
            const fleet = type === "Fleet" && !String(id).includes("/");
            return {x: Number((fleet ? point.fleet_x : point.x) ?? point.x ?? 0), y: Number((fleet ? point.fleet_y : point.y) ?? point.y ?? 0), name: point.name || id};
        };
        for (const unit of [...(data.units || []), ...(data.history_view?.before_units || [])]) {
            if (unit.x !== undefined) continue;
            const point = anchor(unit.location, unit.type);
            Object.assign(unit, {x: point.x, y: point.y, name: unit.name || point.name});
        }
        for (const item of data.sources || []) {
            if (item.x !== undefined) continue;
            const point = anchor(item.id);
            Object.assign(item, {x: point.x, y: point.y});
        }
        return data;
    }
    const region = id => state.data?.map?.regions?.find(item => item.id === base(id));
    const location = id => state.data?.locations?.find(item => item.id === id);
    const locationName = id => location(id)?.name || region(id)?.name || id;
    const source = id => state.data?.sources?.find(item => item.id === id);
    const locationPoint = (id, unitType = "", units = state.data?.units || [], dislodged = false) => {
        const unit = units.find(item => item.location === id && !!item.dislodged === dislodged && (!unitType || item.type === unitType));
        if (unit && (!unitType || unit.type === unitType)) {
            if (!unit.dislodged) return {x: unit.x, y: unit.y};
            const factor = unitFactor();
            return {x: unit.x + DISLODGED_OFFSET.x * factor, y: unit.y + DISLODGED_OFFSET.y * factor};
        }
        const point = location(id) || source(id) || region(id);
        const fleet = unitType === "Fleet" && !String(id).includes("/");
        return point ? {x: Number((fleet ? point.fleet_x : point.x) ?? point.x ?? point.sc_x ?? point.label_x ?? 0), y: Number((fleet ? point.fleet_y : point.y) ?? point.y ?? point.sc_y ?? point.label_y ?? 0)} : null;
    };
    function dateText(value) {
        if (!value) return gettext("Ingen frist");
        const date = new Date(value);
        if (!Number.isFinite(date.getTime())) return gettext("Ingen frist");
        return new Intl.DateTimeFormat(document.documentElement.lang === "nb" ? "nb-NO" : "en-GB", {timeZone: "Europe/Oslo", day: "2-digit", month: "2-digit", year: "numeric", hour: "2-digit", minute: "2-digit"}).format(date);
    }
    function countdown() {
        const phase = state.data?.current_phase || state.data?.phase;
        if (!phase?.deadline) { $("play-countdown").textContent = state.history ? gettext("Resultatkart – skrivebeskyttet") : ""; return; }
        const clockOffset = state.clockOffset || 0;
        let seconds = Math.max(0, Math.ceil((new Date(phase.deadline).getTime() - Date.now() - clockOffset) / 1000));
        if (seconds === 0) { $("play-countdown").textContent = gettext("Fristen er nådd. Serveren avgjør når fasen låses."); return; }
        const days = Math.floor(seconds / 86400); seconds %= 86400;
        const hours = Math.floor(seconds / 3600); seconds %= 3600;
        const minutes = Math.floor(seconds / 60); seconds %= 60;
        $("play-countdown").textContent = interpolate(gettext("%(value1)s%(value2)s%(value3)s min %(value4)s s igjen%(value5)s"), {value1: (days ? days + gettext(" d ") : ""), value2: (hours ? hours + gettext(" t ") : ""), value3: (minutes), value4: (seconds), value5: (state.history ? gettext(" i gjeldende fase") : "")}, true);
    }
    function localViewKey() { return `diplomacy-play-view:${state.data?.party?.id || ""}`; }
    function fitView() {
        const map = state.data?.map;
        if (!map) return;
        state.view = {x: 0, y: 0, width: Number(map.width) || 400, height: Number(map.height) || 300};
        applyView();
    }
    function applyView() {
        const view = state.view;
        if (!view) return;
        svg.setAttribute("viewBox", `${view.x} ${view.y} ${view.width} ${view.height}`);
        updateUnitScale();
        updateSupplyCentreScale();
        positionRing();
        try { localStorage.setItem(localViewKey(), JSON.stringify(view)); } catch (_) { /* The view also works when storage is disabled. */ }
    }
    // Map units per glyph unit for a unit symbol (its halo is 23 glyph units
    // across). The size grows and shrinks with the zoom, between the screen
    // limits in map-labels.js (window.mapSymbols), from the map's natural size.
    // A dislodged unit shares its province with the unit that took its place:
    // it is drawn a little to the lower right (in symbol units), so both show.
    const DISLODGED_OFFSET = {x: 15, y: 11};
    function unitFactor() {
        const matrix = svg.getScreenCTM(), scale = matrix ? Math.hypot(matrix.a, matrix.b) : 0;
        if (!scale) return mapScale();
        const pixels = window.mapSymbols?.pixels("unit", Number(state.data?.map?.symbol_sizes?.unit), scale) ?? 23;
        return pixels / 23 / scale;
    }
    function updateUnitScale() {
        const matrix = svg.getScreenCTM(), scale = matrix ? Math.hypot(matrix.a, matrix.b) : 0;
        if (!scale) return;
        const factor = unitFactor();
        svg.querySelectorAll(".play-unit,.play-unit-scaled").forEach(unit => {
            unit.setAttribute("transform", `translate(${unit.dataset.anchorX} ${unit.dataset.anchorY}) scale(${factor})${unit.dataset.offset ? ` translate(${unit.dataset.offset})` : ""}`);
        });
    }
    function updateSupplyCentreScale() {
        window.mapSupplyCentres?.refresh(svg, Number(state.data?.map?.width || 1) / (state.view?.width || 1));
    }
    function ensureView() {
        if (state.view) return;
        try {
            const saved = JSON.parse(localStorage.getItem(localViewKey()));
            if (saved && [saved.x, saved.y, saved.width, saved.height].every(Number.isFinite) && saved.width > 0 && saved.height > 0) state.view = saved;
        } catch (_) { /* An invalid saved view falls back to the whole map. */ }
        if (!state.view) fitView(); else applyView();
    }
    function pointAt(clientX, clientY) {
        const matrix = svg.getScreenCTM();
        return matrix ? new DOMPoint(clientX, clientY).matrixTransform(matrix.inverse()) : {x: 0, y: 0};
    }
    function zoom(factor, point) {
        if (!state.view || !state.data) return;
        const view = state.view;
        const maxWidth = Number(state.data.map.width) * 2;
        const minWidth = Number(state.data.map.width) / 35;
        const width = Math.min(maxWidth, Math.max(minWidth, view.width * factor));
        factor = width / view.width;
        const center = point || {x: view.x + view.width / 2, y: view.y + view.height / 2};
        state.view = {x: center.x - (center.x - view.x) * factor, y: center.y - (center.y - view.y) * factor, width, height: view.height * factor};
        applyView();
    }
    function mapScale() { return Math.max(Number(state.data?.map?.width || 400), Number(state.data?.map?.height || 300)) / 600; }
    function historyOrderForUnit(unit, ghost = false) {
        const after = state.data.history_view?.stage === "after" && !ghost;
        const beforeUnits = state.data.history_view?.before_units || [];
        const retreat = state.data.history_view?.phase_type === "Retreat";
        return state.data.orders.find(item => {
            const order = item.order || {};
            const issuer = beforeUnits.find(value => value.location === order.from && !!value.dislodged === retreat);
            // Builds have no unit before the phase; their site and type identify
            // the new unit. Ordinary orders match the original owner and type.
            if ((issuer?.nation || item.nation_id || (order.kind === "build" ? unit.nation : "")) !== unit.nation || (issuer?.type || order.unit_type) !== unit.type) return false;
            const moved = item.succeeded === true && ["move", "move_via_convoy", "retreat"].includes(order.kind);
            const place = after && moved ? order.to : order.from;
            return place === unit.location && (!retreat || ghost || !after || !unit.dislodged);
        });
    }
    function icon(unit, {preview = false, ghost = false} = {}) {
        const scale = mapScale();
        const selected = state.history ? !!state.selected && historyOrderForUnit(unit, ghost)?.order?.from === state.selected : state.selected === unit.location;
        const supported = !state.history && !ghost && !!state.guide?.supported_from && state.guide.supported_from === unit.location;
        const g = shape("g", {class: `play-unit${unit.dislodged ? " is-dislodged" : ""}${selected ? " is-selected" : ""}${preview ? " play-start-preview" : ""}${ghost ? " play-origin-ghost" : ""}${state.options?.units?.includes(unit.location) ? " is-option" : ""}${supported ? " is-supported" : ""}`, transform: `translate(${unit.x} ${unit.y}) scale(${scale})${unit.dislodged ? ` translate(${DISLODGED_OFFSET.x} ${DISLODGED_OFFSET.y})` : ""}`, ...(unit.dislodged ? {"data-offset": `${DISLODGED_OFFSET.x} ${DISLODGED_OFFSET.y}`} : {}), "data-unit": unit.location, "data-unit-region": base(unit.location), "data-nation": unit.nation, "data-anchor-x": unit.x, "data-anchor-y": unit.y, role: "button", tabindex: "0", "aria-label": `${unit.type === "Fleet" ? gettext("Flåte") : gettext("Hær")} · ${locationName(unit.location)} · ${unit.nation_name || ""}${unit.dislodged ? gettext(" · Fordrevet") : ""}${ghost ? gettext(" · Utgangspunkt før flytting") : ""}`});
        const coreHint = unit.core_progress === 1 ? gettext("Coring: 1 av 2.") : unit.core_progress === 2 ? gettext("Coring fullført: byggesenter for dette landet.") : "";
        g.append(shape("title", {}, [interpolate(gettext("%(value1)s i %(value2)s%(value3)s"), {value1: (unit.type === "Fleet" ? gettext("Flåte") : gettext("Hær")), value2: (locationName(unit.location)), value3: (unit.dislodged ? gettext(" (fordrevet)") : "")}, true), coreHint].filter(Boolean).join(". ")));
        g.append(shape("circle", {class: "play-unit-halo", r: 11.5, fill: "transparent"}));
        // The player's drawn troops (home/cosmetics.py, map-skins.js), else the usual symbol.
        const art = window.mapSkins?.unit?.(state.mapDefs, state.data.unit_skins?.[unit.nation], unit.type, unit.color, "play");
        if (art) {
            g.append(art);
        } else if (unit.type === "Fleet") {
            g.append(shape("path", {class: "play-unit-symbol play-unit-outline", fill: unit.color || "#698d78", d: GLYPHS.Fleet}));
        } else {
            g.append(shape("path", {class: "play-unit-symbol play-unit-outline", fill: unit.color || "#698d78", d: GLYPHS.Army}));
            g.append(shape("path", {d: GLYPHS.ArmyMark, fill: "none", stroke: "#fff", "stroke-width": 1.5, "pointer-events": "none"}));
        }
        g.addEventListener("click", event => { event.stopPropagation(); handleMapChoice(unit.location, unit, ghost); });
        g.addEventListener("keydown", event => { if (event.key === "Enter" || event.key === " ") { event.preventDefault(); handleMapChoice(unit.location, unit, ghost, {keyboard: true}); } });
        return g;
    }
    function showOutcome(row) {
        const order = row?.order || {};
        state.selected = order.from || row?.location || "";
        state.focusOrder = order.from || row?.location || "";
        const outcome = state.data?.history_view?.outcomes?.find(item => item.location === state.selected);
        $("play-result-explanation").textContent = [row?.text, row?.explanation || outcome?.text || gettext("Velg en behandlet ordre i listen for å se utfallet.")].filter(Boolean).join(". ");
        focusLocation(state.selected); drawMap(); renderOrders();
    }
    function drawOrder(row, preview = false) {
        const order = row.order || row;
        // Historical arrows keep their original unit's anchors even after the
        // source is empty or occupied by a different type of unit.
        const units = state.history ? state.data.history_view?.before_units || [] : state.data.units || [];
        const dislodged = (state.history ? state.data.history_view?.phase_type : state.data.phase.type) === "Retreat";
        const issuingUnit = units.find(unit => unit.location === order.from && !!unit.dislodged === dislodged);
        const issuingType = issuingUnit?.type || order.unit_type;
        const start = locationPoint(order.from, issuingType, units, dislodged);
        if (!start) return null;
        const scale = mapScale();
        const type = order.kind.startsWith("support") ? "support" : order.kind === "convoy" || order.kind === "move_via_convoy" ? "convoy" : order.kind === "retreat" ? "retreat" : "move";
        const active = state.selected && base(state.selected) === base(order.from);
        const outcome = state.history && !preview ? row.succeeded === true ? " is-successful" : row.succeeded === false ? " is-failed" : "" : "";
        const g = shape("g", {class: `play-order play-order-${type}${active ? " is-selected" : state.selected ? " is-muted" : ""}${outcome}${preview ? " is-preview" : ""}`, "data-order-from": order.from});
        if (state.history) {
            g.setAttribute("role", "button"); g.setAttribute("tabindex", "0"); g.setAttribute("aria-label", [row.text, row.explanation].filter(Boolean).join(". "));
            g.append(shape("title", {}, [row.text, row.explanation].filter(Boolean).join(". ")));
            g.addEventListener("click", event => { event.stopPropagation(); showOutcome(row); });
            g.addEventListener("keydown", event => { if (["Enter", " "].includes(event.key)) { event.preventDefault(); showOutcome(row); } });
        }
        const supportedId = order.supported_from || order.target;
        const supportedType = units.find(unit => unit.location === supportedId && !unit.dislodged)?.type;
        const movingType = supportedType || issuingType;
        let target = locationPoint(order.to || order.target || order.from, movingType, units);
        if (["support_move", "convoy"].includes(order.kind) && order.supported_from) {
            const supported = locationPoint(order.supported_from, supportedType, units);
            if (supported) {
                g.append(shape("path", {class: "play-order-line", d: `M ${start.x} ${start.y} L ${supported.x} ${supported.y}`}));
                if (target) g.append(shape("path", {class: "play-order-line", d: `M ${supported.x} ${supported.y} L ${target.x} ${target.y}`, "marker-end": `url(#play-arrow-${type})`}));
            }
        } else if (["move", "move_via_convoy", "retreat", "support_hold"].includes(order.kind) && target) {
            g.append(shape("path", {class: "play-order-line", d: `M ${start.x} ${start.y} L ${target.x} ${target.y}`, "marker-end": `url(#play-arrow-${type})`}));
        } else if (["core", "hold", "build", "disband"].includes(order.kind)) {
            // Drawn in the unit's own glyph units, so they always fit the unit.
            const holder = shape("g", {class: "play-unit-scaled", "data-anchor-x": start.x, "data-anchor-y": start.y,
                transform: `translate(${start.x} ${start.y}) scale(${unitFactor()})`});
            if (order.kind === "core") {
                holder.append(shape("circle", {class: "play-order-symbol play-hold-ring", r: 16, fill: "none"}));
                holder.append(shape("text", {class: "play-order-letter", x: 14, y: -12, style: "font-size:12px"}, "C"));
            } else if (order.kind === "hold") {
                holder.append(shape("circle", {class: "play-order-symbol play-hold-ring", r: 14, fill: "none"}));
            } else {
                holder.append(shape("circle", {class: "play-order-symbol", cx: 13, cy: -11, r: 8}));
                holder.append(shape("text", {class: "play-order-letter", x: 13, y: -7.5, style: "font-size:12px"}, order.kind === "build" ? "+" : "×"));
            }
            g.append(holder);
        }
        if (state.history) for (const path of [...g.querySelectorAll("path")]) {
            const hit = path.cloneNode(); hit.setAttribute("class", "play-order-hit"); hit.removeAttribute("marker-end"); g.insertBefore(hit, path);
        }
        if (row.succeeded === false && target) {
            const x = target.x, y = target.y, size = 5 * scale;
            g.append(shape("path", {class: "play-order-failure", d: `M ${x-size} ${y-size} L ${x+size} ${y+size} M ${x+size} ${y-size} L ${x-size} ${y+size}`}));
        }
        return g;
    }
    function drawMap() {
        const data = state.data;
        if (!data) return;
        svg.replaceChildren();
        // Natural symbol sizes of this map (map units), read by map-labels.js
        // and map-zoom.js when names and supply centres are scaled.
        for (const [kind, value] of Object.entries(data.map.symbol_sizes || {})) {
            if (["unit", "sc", "label"].includes(kind)) svg.dataset[`symbol${kind[0].toUpperCase()}${kind.slice(1)}`] = value;
        }
        const defs = shape("defs");
        state.mapDefs = defs;
        const blockedPattern = shape("pattern", {id: "play-blocked-region-hatch", width: 10, height: 10, patternUnits: "userSpaceOnUse"});
        blockedPattern.append(shape("rect", {width: 10, height: 10, fill: "#b6b7b0"}), shape("path", {d: "M-2 2 2-2 M0 10 10 0 M8 12 12 8", stroke: "#969b92", "stroke-width": .8}));
        defs.append(blockedPattern);
        for (const [type, color] of Object.entries({move: "#63304d", support: "#245d9b", convoy: "#74509b", retreat: "#bf6034"})) {
            const marker = shape("marker", {id: `play-arrow-${type}`, viewBox: "0 0 10 10", refX: 9, refY: 5, markerWidth: 6, markerHeight: 6, orient: "auto-start-reverse", markerUnits: "strokeWidth"});
            marker.append(shape("path", {d: "M 0 0 L 10 5 L 0 10 Z", fill: color})); defs.append(marker);
        }
        svg.append(defs);
        // Fog of war: the server sends only what this country can see; the
        // regions outside that view are covered and described as hidden.
        const fogVisible = data.fog ? new Set(data.fog.visible || []) : null;
        const fogged = item => !!fogVisible && !fogVisible.has(item.id) && item.terrain !== "blocked";
        const areas = shape("g", {class: "play-map-regions"});
        for (const item of data.map.regions || []) {
            const blocked = item.terrain === "blocked" || item.region_kind === "blocked";
            let description = item.name + (blocked ? gettext(" – blokkert område, utilgjengelig for enheter") : "") + (fogged(item) ? gettext(" – skjult av tåke i krigen") : "");
            // Official rule: a centre changes owner only after autumn, so an
            // occupied centre keeps its owner's colour and gets stripes.
            if (item.occupier_name && item.sc_owner_name) description += " – " + interpolate(gettext("forsyningssenter eid av %(owner)s, besatt av %(occupier)s. Skifter eier etter høsten hvis enheten fortsatt står her."), {owner: item.sc_owner_name, occupier: item.occupier_name}, true);
            else if (item.occupier_name) description += " – " + interpolate(gettext("nøytralt forsyningssenter, besatt av %(occupier)s. Blir landets etter høsten hvis enheten fortsatt står her."), {occupier: item.occupier_name}, true);
            else if (item.sc_owner_name) description += " – " + interpolate(gettext("forsyningssenter eid av %(owner)s"), {owner: item.sc_owner_name}, true);
            const path = shape("path", {d: item.path, fill: item.fill || "#d3dfc5", "fill-rule": "evenodd", class: `play-region${blocked ? " terrain-blocked" : ""}${item.open_sea_slot ? (item.open_area_kind === "land" ? " open-sea-slot open-land-slot" : " open-sea-slot") : ""}`, "data-region": item.id, tabindex: "0", role: "button", "aria-label": description});
            path.append(shape("title", {}, description));
            path.addEventListener("click", () => handleMapChoice(item.id));
            path.addEventListener("keydown", event => { if (event.key === "Enter" || event.key === " ") { event.preventDefault(); handleMapChoice(item.id, undefined, false, {keyboard: true}); } });
            areas.append(path);
        }
        svg.append(areas);
        // The players' chosen country patterns (map-skins.js), under the occupation stripes.
        if (window.mapSkins) svg.append(window.mapSkins.layer(defs, data.map.regions, data.skins, 1.2 * mapScale(), "play"));
        // Water in an amphibious region (like the Danish straits) stays water, over the owner's colour.
        const water = shape("g", {class: "play-map-water", "pointer-events": "none", "aria-hidden": "true"});
        for (const item of data.map.regions || []) for (const d of item.water || []) water.append(shape("path", {d, "fill-rule": "evenodd", fill: "#a7d5ea", stroke: "#526459", "stroke-width": .6, "vector-effect": "non-scaling-stroke", class: "play-water-area", "data-water-for": item.id}));
        if (water.childNodes.length) svg.append(water);
        const occupied = (data.map.regions || []).filter(item => item.occupier_color && item.path);
        if (occupied.length) {
            const spacing = 9 * mapScale(), layer = shape("g", {class: "play-map-occupation", "pointer-events": "none"});
            for (const item of occupied) {
                const id = `play-occupied-${String(item.occupier_color).replace(/[^0-9a-z]/gi, "")}`;
                if (!defs.querySelector(`#${id}`)) {
                    const pattern = shape("pattern", {id, width: spacing, height: spacing, patternUnits: "userSpaceOnUse", patternTransform: "rotate(45)"});
                    pattern.append(shape("rect", {width: spacing * .42, height: spacing, fill: item.occupier_color, "fill-opacity": .9}));
                    defs.append(pattern);
                }
                layer.append(shape("path", {d: item.path, "fill-rule": "evenodd", fill: `url(#${id})`, class: "play-occupied-centre", "data-occupied-region": item.id}));
            }
            svg.append(layer);
        }
        if (fogVisible) {
            const layer = shape("g", {class: "play-map-fog", "pointer-events": "none", "aria-hidden": "true"});
            for (const item of data.map.regions || []) if (item.path && fogged(item)) layer.append(shape("path", {d: item.path, "fill-rule": "evenodd", class: "play-fog-region", "data-fog-region": item.id}));
            svg.append(layer);
        }
        const boundaries = shape("g", {"pointer-events": "none"});
        if (data.map.border_path) boundaries.append(shape("path", {d: data.map.border_path, fill: "none", stroke: "#526459", "stroke-width": .9, "vector-effect": "non-scaling-stroke"}));
        // Canals are scenery across land; the merged coast is the movement rule.
        for (const item of data.map.regions || []) for (const d of item.canals || []) boundaries.append(shape("path", {d, class: "map-canal-edge"}), shape("path", {d, class: "map-canal-water"}));
        svg.append(boundaries);
        const highlights = shape("g", {"pointer-events": "none", class: "play-map-highlights"});
        const marked = new Set();
        for (const id of [...(state.options?.targets || []), ...(state.options?.units || [])]) {
            const r = region(id);
            if (!r || marked.has(r.id)) continue;
            marked.add(r.id);
            highlights.append(shape("path", {d: r.path, "fill-rule": "evenodd", class: "play-target-mark"}));
        }
        if (data.phase?.type === "StartUnits" && !state.history) for (const row of data.start?.rows || []) {
            if (marked.has(row.id)) continue;
            const r = region(row.id);
            if (r) highlights.append(shape("path", {d: r.path, "fill-rule": "evenodd", class: "play-target-mark"}));
        }
        if (data.phase?.type === "Adjustment" && !state.history && data.adjustment?.remaining > 0) for (const item of data.sources || []) {
            if (item.unit_type !== "build" || marked.has(base(item.id))) continue;
            const r = region(item.id); if (r) { highlights.append(shape("path", {d: r.path, "fill-rule": "evenodd", class: "play-target-mark"})); marked.add(r.id); }
        }
        // Supporting a chosen unit: its own province (support to hold) is marked in the support colour.
        if (!state.history && state.guide?.kind === "support" && state.guide.supported_from && state.options?.can_hold) {
            const held = region(state.guide.supported_from);
            if (held) highlights.append(shape("path", {d: held.path, "fill-rule": "evenodd", class: "play-target-mark is-hold-option"}));
        }
        for (const row of data.battles?.rows || []) for (const place of row.places) {
            const fought = region(place);
            if (fought) highlights.append(shape("path", {d: fought.path, "fill-rule": "evenodd", class: `play-battle-mark${row.choice ? " is-decided" : ""}`}));
        }
        const selectedRegion = region(state.selected || state.selectedStart);
        if (selectedRegion) highlights.append(shape("path", {d: selectedRegion.path, "fill-rule": "evenodd", class: "play-selection"}));
        const coastIds = new Set([state.selected, ...(state.options?.targets || [])].filter(value => value?.includes("/")));
        for (const id of coastIds) {
            const loc = location(id), r = base(id), code = String(id).split("/")[1];
            const coast = data.map.coasts?.[r]?.[code];
            if (coast?.path || loc?.path) highlights.append(shape("path", {d: coast?.path || loc.path, fill: "none", stroke: id === state.selected ? "#a1286e" : "#067853", "stroke-width": 4, "vector-effect": "non-scaling-stroke"}));
        }
        svg.append(highlights);
        const labels = shape("g", {"pointer-events": "none"});
        const scale = mapScale();
        for (const item of data.map.regions || []) {
            const x = Number(item.label_x ?? item.x), y = Number(item.label_y ?? item.y);
            if (item.open_sea_slot && Number.isFinite(x) && Number.isFinite(y)) {
                // An open-area circle shows only its number; the full name is in its tooltip.
                labels.append(shape("text", {x, y, class: "open-sea-slot-label", style: `font-size:${Number(item.label_font_size) || 9 * scale}px`, "aria-hidden": "true"}, String(item.slot_index || String(item.id).match(/--o[sl](\d+)$/)?.[1] || "")));
            } else if (Number.isFinite(x) && Number.isFinite(y)) {
                const text = shape("text", {x, y, transform: `rotate(${Number(item.label_rotation) || 0} ${x} ${y})`, class: "play-region-name adaptive-region-label", "data-region-label": item.id, "data-label-for": item.id, "data-label-name": item.name, "data-label-rotation": Number(item.label_rotation) || 0, "data-label-manual": String(!!item.label_manual), "data-label-size-manual": String(!!item.label_size_manual), "data-label-size": Number(item.label_font_size) || 9 * scale, "data-label-areas": typeof item.label_areas === "string" ? item.label_areas : JSON.stringify(item.label_areas || []), "aria-label": item.name, style: `font-size:${Number(item.label_font_size) || 9 * scale}px`});
                text.append(shape("title", {}, item.name));
                const lines = item.label_lines || [];
                if (lines.length) for (const line of lines) text.append(shape("tspan", {x, y, dy: line.dy}, line.text)); else text.append(shape("tspan", {x, y}, item.name));
                labels.append(text);
            }
            if (item.supply_center) {
                const x = Number(item.sc_x ?? item.x), y = Number(item.sc_y ?? item.y);
                // Hovering the mark shows "SC", the province and its owner (map-labels.js).
                const marker = shape("g", {class: "party-sc", "data-supply-for": item.id, "data-sc-tip": window.mapSymbols?.supplyTip?.(item) || "", transform: `translate(${x} ${y})`, style: `--sc-fill: ${item.sc_color || "#fff"}`});
                marker.append(shape("circle", {class: "sc-star-halo", r: 12}), shape("circle", {class: "sc-star", r: 9.2}));
                labels.append(marker);
            }
        }
        for (const [id, coastMap] of Object.entries(data.map.coasts || {})) for (const [code, coast] of Object.entries(coastMap || {})) {
            if (coast.show_label === false) continue;
            const loc = location(`${id}/${code}`), x = Number(coast.label_x ?? loc?.x), y = Number(coast.label_y ?? loc?.y);
            if (!Number.isFinite(x) || !Number.isFinite(y)) continue;
            const name = coast.name || coast.label || loc?.name || code;
            const label = shape("text", {x, y, class: "play-coast-name", transform: `rotate(${Number(coast.label_rotation) || 0} ${x} ${y})`, "data-coast-label": `${id}/${code}`, "data-region-label": `${id}/${code}`, "data-label-kind": "coast", "data-label-name": name, "data-label-manual": "true", "data-label-size-manual": String(!!coast.label_size_manual), "data-label-size": Number(coast.label_font_size) || 7 * scale, "data-label-rotation": Number(coast.label_rotation) || 0, style: `font-size:${7 * scale}px`}, name);
            label.append(shape("title", {}, loc?.name || code)); labels.append(label);
        }
        svg.append(labels);
        const orderLayer = shape("g", {class: "play-map-orders"});
        // The units that meet are shown to everyone while the round waits for its battles.
        const meeting = waitingBattles()?.orders || [], met = new Set(meeting.map(row => row.order.from));
        if (!state.history || state.historyStage !== "before") for (const row of [...meeting, ...(data.orders || []).filter(item => !met.has(item.order?.from))]) { const g = drawOrder(row); if (g) orderLayer.append(g); }
        svg.append(orderLayer);
        const units = shape("g", {class: "play-map-units"});
        if (state.history && state.historyStage === "after") for (const row of data.orders || []) {
            if (!["move", "move_via_convoy", "retreat"].includes(row.order?.kind) || row.succeeded === false) continue;
            const before = data.history_view?.before_units?.find(unit => unit.location === row.order.from && !!unit.dislodged === (row.order.kind === "retreat"));
            if (before) units.append(icon(before, {ghost: true}));
        }
        for (const unit of data.units || []) units.append(icon(unit));
        if (data.phase?.type === "Adjustment" && !state.history) for (const row of data.orders || []) {
            const order = row.order;
            if (order?.kind !== "build" || row.nation_id !== data.nation.id) continue;
            const point = locationPoint(order.from, order.unit_type);
            if (point) units.append(icon({location: order.from, type: order.unit_type, nation: data.nation.id, color: data.nation.color, ...point}, {preview: true}));
        }
        if (data.phase?.type === "StartUnits" && !state.history) {
            for (const value of Object.values(state.startValues)) {
                if (!value) continue;
                const [type, id] = value.split("|"), point = locationPoint(id, type);
                if (point) units.append(icon({location: id, base: base(id), type, nation: data.nation.id, nation_name: data.nation.name, color: data.nation.color || "#507d69", ...point}, {preview: true}));
            }
        }
        svg.append(units);
        svg.append(battleBadges(data.battles?.rows || []));
        ensureView();
        // New unit symbols get the size for the current zoom at once, not
        // only at the next zoom (they were drawn at the natural size before).
        updateUnitScale();
        updateSupplyCentreScale();
        positionRing();
    }
    // The numbers of the battles, beside the units; the same numbers are in the list.
    function battleBadges(rows) {
        const layer = shape("g", {class: "play-map-battles"}), corners = ["-13 -12", "13 -12", "-13 12", "13 12"], used = {};
        for (const row of rows) {
            const points = row.places.map(place => locationPoint(place)).filter(Boolean);
            if (!points.length) continue;
            const spot = row.places.join("|"), name = `${row.number}. ${row.title}. ${row.outcome || gettext("Ikke avgjort ennå")}`;
            used[spot] = (used[spot] ?? -1) + 1;
            const open = event => { event.stopPropagation(); if (!state.wasDragged) battleList.show(row.id); };
            const badge = shape("g", {class: `play-battle-badge play-unit-scaled${row.choice ? " is-decided" : ""}`, "data-battle": row.id, role: "button", tabindex: "0", "aria-label": name,
                "data-anchor-x": points.reduce((sum, point) => sum + point.x, 0) / points.length, "data-anchor-y": points.reduce((sum, point) => sum + point.y, 0) / points.length,
                "data-offset": points.length > 1 ? "0 0" : corners[used[spot] % corners.length]});
            badge.append(shape("title", {}, name), shape("circle", {r: 7.5}), shape("text", {y: 3.4}, row.number));
            badge.addEventListener("click", open);
            badge.addEventListener("keydown", event => { if (event.key === "Enter" || event.key === " ") { event.preventDefault(); battleList.show(row.id, {focus: true}); } });
            layer.append(badge);
        }
        return layer;
    }
    function battleStatus() {
        if (battleList.unsaved()) saveStatus(gettext("Valgene er ikke lagret"), "pending"); else saveStatus(gettext("Lagret på serveren"));
    }
    function renderBattles() {
        const waiting = waitingBattles(), note = $("play-battles-note");
        battleList.render(state.data?.battles, {history: !!state.history, busy: state.busy});
        $("play-command-section").hidden = !!waiting;
        // On a phone the list is below the map.
        note.hidden = !waiting;
        if (waiting) note.querySelector("span").textContent = waiting.status;
    }
    function usefulKinds(current) {
        if (!current) return [];
        const result = (state.data.order_kinds || []).filter(item => {
            if (current.unit_type === "build") return item.id === "build";
            if (item.id === "build") return false;
            if (item.id === "core") return !!current.can_core;
            if (item.id === "convoy") return current.unit_type === "Fleet" && current.terrain === "sea";
            if (item.id === "move_via_convoy") return current.unit_type === "Army" && current.terrain === "coast";
            return item.id !== "support_hold";
        });
        return result.map(item => item.id === "support_move" ? {id: "support", name: gettext("Støtt")} : item);
    }
    function editAllowed() { return !!state.data?.phase?.can_edit && !state.history && !state.busy; }
    function startChoiceLocked() { return !!state.data?.start?.saved && !state.startEditing && !state.startDirty; }
    function selectSource(id, {focus = false, keyboard = false} = {}) {
        if (state.history) {
            const row = state.data.orders.find(item => item.order?.from === id)
                || state.data.orders.find(item => base(item.order?.from) === base(id))
                || state.data.orders.find(item => base(item.order?.to) === base(id));
            if (row) showOutcome(row); else { state.selected = id; drawMap(); renderOrders(); }
            return;
        }
        quiet();
        state.selected = id; state.guide = null; state.options = null; state.optionRevision++;
        state.popupSuppressed = false;
        if (source(id)?.unit_type === "build") state.guide = {kind: "build", stage: "build_type"};
        if (focus) focusLocation(id);
        renderCommand(); drawMap(); renderOrders();
        if (keyboard) focusRing();
    }
    function focusLocation(id) {
        const point = locationPoint(id);
        if (!point || !state.view) return;
        const view = state.view;
        if (point.x < view.x + view.width * .08 || point.x > view.x + view.width * .92 || point.y < view.y + view.height * .08 || point.y > view.y + view.height * .92) {
            state.view = {...view, x: point.x - view.width / 2, y: point.y - view.height / 2}; applyView();
        }
    }
    function renderCommand() {
        renderCommandPanel(); renderCoring(); renderRing(); renderHint();
    }
    function renderFog() {
        const note = $("play-fog-note"), fog = state.data?.fog;
        if (!note) return;
        note.hidden = !fog;
        if (!fog) return;
        if (!state.data.nation?.id) note.textContent = gettext("Tåke i krigen: stillingen vises når partiet er ferdig.");
        else if (fog.mode === "units") note.textContent = gettext("Tåke i krigen: du ser bare områdene der du har en enhet, områdene rundt dem og dine egne forsyningssentre. Grå områder er skjult.");
        else note.textContent = gettext("Tåke i krigen: du ser områdene landet ditt kontrollerer, områdene rundt dem og enhetene dine. Grå områder er skjult.");
    }
    function renderCoring() {
        const panel = $("play-coring"), core = state.data?.coring;
        if (!panel) return;
        panel.hidden = !core?.enabled;
        if (panel.hidden) return;
        const list = $("play-coring-progress"); list.replaceChildren();
        for (const item of core.progress || []) {
            const unit = state.data.units?.find(value => value.location === item.location && value.nation === item.nation);
            list.append(node("li", {"data-core-region": item.region}, interpolate(gettext("%(region)s · %(nation)s: %(count)s av %(required)s bevegelsesfaser."), {region: locationName(item.region), nation: unit?.nation_name || item.nation, count: item.count, required: item.required}, true)));
        }
        const completed = core.completed?.[state.data.nation.id] || [];
        if (completed.length) list.append(node("li", {"data-core-completed": "yes"}, interpolate(gettext("Dine nye byggesentre: %(regions)s. Bygging krever fortsatt eierskap, ledig plass og et tillatt bygg."), {regions: completed.map(locationName).join(", ")}, true)));
        const imperialNote = $("play-coring-imperial");
        if (imperialNote) imperialNote.hidden = !core.imperial;
        const revoked = core.revoked?.[state.data.nation.id] || [];
        if (revoked.length) list.append(node("li", {"data-core-revoked": "yes"}, interpolate(gettext("Byggesentre andre land har tatt over fra deg: %(regions)s. Eie senteret igjen og utfør coring der for å kunne bygge der."), {regions: revoked.map(locationName).join(", ")}, true)));
        for (const item of core.last_results || []) {
            list.append(node("li", {"data-core-result": item.region}, `${item.name} · ${item.nation_name}: ${item.text}`));
        }
        const current = source(state.selected), status = $("play-core-status");
        status.hidden = !current || !current.can_core;
        status.textContent = current?.core_progress === 1 ? gettext("Coring: 1 av 2. Velg coring på nytt denne bevegelsesfasen for å fullføre.") : gettext("Coring: 0 av 2. Velg handlingen nedenfor for å begynne.");
    }
    // Order ring (22 Nov 2026). The actions for the selected unit stand as
    // separate buttons around it on the map, instead of a box that covered
    // much of the map. Once an action is chosen the ring closes, the allowed
    // targets are marked on the map and a short step line at the bottom of
    // the map says what to click next. The panel beside the map keeps the
    // same choices as a list (keyboard, small or overlapping units).
    const RING_ICONS = {
        hold: [["circle", {r: 5.6, "stroke-width": 2.3}]],
        move: [["path", {d: "M-7 0H5M1-4.5 5.5 0 1 4.5", "stroke-width": 2.3}]],
        move_via_convoy: [["path", {d: "M-7-2.5H5M1-7 5.5-2.5 1 2", "stroke-width": 2.1}], ["path", {d: "M-8 5.5q2-2.4 4 0t4 0 4 0 4 0", "stroke-width": 1.6}]],
        support: [["path", {d: "M-7 0H3.5", "stroke-width": 2.3, "stroke-dasharray": "2.6 2.2"}], ["path", {d: "M1-4.5 5.5 0 1 4.5", "stroke-width": 2.3}]],
        convoy: [["path", {d: "M-8-2q2-2.6 4 0t4 0 4 0 4 0M-8 4q2-2.6 4 0t4 0 4 0 4 0", "stroke-width": 1.9}]],
        retreat: [["path", {d: "M5.5 6.5V1.5a5 5 0 0 0-5-5h-6M-2-7-5.5-3.5-2 0", "stroke-width": 2.2}]],
        disband: [["path", {d: "M-5-5 5 5M5-5-5 5", "stroke-width": 2.4}]],
        core: [["path", {d: "M-4.5 8.5V-8", "stroke-width": 1.9}], ["path", {d: "M-4.5-7.5H5l-2.4 3.4L5-.7h-9.5Z", fill: "currentColor", "stroke-width": 1.2}]],
        undo: [["path", {d: "M-6.5-4.5h13M-3.5-4.5v-2.5h7v2.5M-4.8-4.5l.9 11.5h7.8l.9-11.5", "stroke-width": 1.7}]],
        back: [["path", {d: "M6 0H-5M-1-4.5-5.5 0-1 4.5", "stroke-width": 2.2}]],
    };
    const RING_TONES = {hold: "move", move: "move", support: "support", convoy: "convoy", move_via_convoy: "convoy", retreat: "retreat", disband: "danger", undo: "danger", core: "core"};
    function ringIcon(kind) {
        const holder = shape("svg", {class: "play-ring-icon", viewBox: "-10 -10 20 20", width: 20, height: 20, "aria-hidden": "true", focusable: "false"});
        if (kind === "Army" || kind === "Fleet") {
            const glyph = shape("g", {transform: "scale(.82)"});
            glyph.append(shape("path", {d: GLYPHS[kind], fill: state.data?.nation?.color || "#698d78", stroke: "#172d2b", "stroke-width": 1.1, "stroke-linejoin": "round"}));
            if (kind === "Army") glyph.append(shape("path", {d: GLYPHS.ArmyMark, fill: "none", stroke: "#fff", "stroke-width": 1.5}));
            holder.append(glyph);
            return holder;
        }
        for (const [tag, attrs] of RING_ICONS[kind] || RING_ICONS.hold) holder.append(shape(tag, {fill: "none", stroke: "currentColor", "stroke-linecap": "round", "stroke-linejoin": "round", ...attrs}));
        return holder;
    }
    function ringPlan() {
        // What the ring offers now: {anchor, key, name, items}, or null.
        const data = state.data;
        if (!data || state.popupSuppressed || state.history || !editAllowed()) return null;
        if (data.phase.type === "StartUnits") {
            const id = state.selectedStart, row = data.start?.rows?.find(item => item.id === id);
            if (!row || startChoiceLocked()) return null;
            const choices = row.choices || [], armies = choices.filter(item => item.value.startsWith("Army|")), fleets = choices.filter(item => item.value.startsWith("Fleet|"));
            if (state.startCoastChoices) return {anchor: id, key: `${id}|start-coast`, name: row.name, items: [
                ...state.startCoastChoices.map(choice => ({label: choice.label, icon: "Fleet", handler: () => chooseStartValue(choice.value), attrs: {"data-start-coast": choice.value.split("|")[1]}})),
                {label: gettext("Tilbake"), icon: "back", handler: () => { state.startCoastChoices = null; renderRing({focus: ringHasFocus()}); }, attrs: {"data-ring-back": "yes"}}]};
            const items = [];
            if (armies.length) items.push({label: gettext("Hær"), icon: "Army", handler: () => chooseStartValue(armies[0].value), attrs: {"data-start-type": "Army"}});
            if (fleets.length) items.push({label: gettext("Flåte"), icon: "Fleet", handler: () => { if (fleets.length === 1) chooseStartValue(fleets[0].value); else { state.startCoastChoices = fleets; renderRing({focus: ringHasFocus()}); } }, attrs: {"data-start-type": "Fleet"}});
            if (state.startValues[row.id]) items.push({label: gettext("Angre plassering"), icon: "undo", handler: () => chooseStartValue(""), attrs: {"data-start-undo": "yes"}});
            return {anchor: id, key: `${id}|start`, name: row.name, items};
        }
        const current = source(state.selected), guide = state.guide;
        if (!current) return null;
        const saved = data.orders?.find(row => base(row.order?.from) === base(state.selected) && row.nation_id === data.nation.id);
        const undo = saved ? [{label: saved.order.kind === "build" ? gettext("Angre bygg") : gettext("Slett ordren"), icon: "undo", handler: () => { quiet(); saveAction({action: "delete", province: saved.province || base(state.selected)}); }, attrs: {"data-action": "undo"}}] : [];
        // Clockwise from the top in a fixed order: the commonest first.
        const order = ["hold", "move", "support", "move_via_convoy", "convoy", "retreat", "core", "disband", "build"];
        const kinds = usefulKinds(current).sort((a, b) => (order.indexOf(a.id) + 1 || 99) - (order.indexOf(b.id) + 1 || 99));
        if (!guide) return {anchor: state.selected, key: `${state.selected}|actions`, name: current.name, items: [
            ...kinds.map(item => ({label: names[item.id] || item.name, icon: item.id, handler: () => beginAction(item.id), attrs: {"data-action": item.id}})), ...undo]};
        if (guide.stage === "build_type") return {anchor: state.selected, key: `${state.selected}|build`, name: current.name, items: [
            {label: gettext("Bygg hær"), icon: "Army", handler: () => chooseBuildType("Army"), attrs: {"data-build-type": "Army"}},
            ...(current.terrain !== "land" ? [{label: gettext("Bygg flåte"), icon: "Fleet", handler: () => chooseBuildType("Fleet"), attrs: {"data-build-type": "Fleet"}}] : []), ...undo]};
        if (guide.coastChoices?.length) {
            const anchor = guide.coastAnchor || state.selected;
            return {anchor, key: `${anchor}|coast`, name: locationName(base(anchor)), items: guide.coastChoices.map(id => ({label: locationName(id), icon: "Fleet", handler: () => chooseOption(id), attrs: {"data-coast-choice": id}}))};
        }
        return null;
    }
    function ringHasFocus() { return $("play-map-command").contains(document.activeElement); }
    function focusRing() { $("play-map-command").querySelector(".play-ring-button")?.focus({preventScroll: true}); }
    function renderRing({focus = false} = {}) {
        const ring = $("play-map-command"), plan = ringPlan();
        const opening = !!plan && (ring.hidden || ring.dataset.key !== plan.key);
        // A refresh while the same buttons are open keeps the keyboard focus and does not animate again.
        const focused = !opening && ring.contains(document.activeElement) ? [...ring.children].indexOf(document.activeElement) : -1;
        ring.replaceChildren();
        ring.hidden = !plan?.items.length;
        if (ring.hidden) { delete ring.dataset.anchor; delete ring.dataset.key; return; }
        ring.dataset.anchor = plan.anchor; ring.dataset.key = plan.key;
        ring.classList.toggle("is-settled", !opening);
        ring.setAttribute("aria-label", interpolate(gettext("Valg for %(place)s"), {place: plan.name}, true));
        for (const item of plan.items) {
            const control = button("", item.handler, {class: "play-ring-button", ...item.attrs});
            if (RING_TONES[item.icon]) control.dataset.tone = RING_TONES[item.icon];
            control.append(ringIcon(item.icon), node("span", {class: "play-ring-label"}, item.label));
            ring.append(control);
        }
        positionRing({pan: opening});
        if (focus) focusRing();
        else if (focused >= 0) ring.children[Math.min(focused, ring.children.length - 1)]?.focus({preventScroll: true});
    }
    function ringAnchor(id) {
        // The unit's own symbol when it is drawn, otherwise the place's point.
        const box = $("play-map-frame").getBoundingClientRect();
        const units = [...svg.querySelectorAll(".play-unit:not(.play-origin-ghost)")], matches = units.filter(item => item.dataset.unit === id);
        // In a retreat the dislodged unit shares its province with the attacker.
        const icon = (state.data?.phase?.type === "Retreat" ? matches.find(item => item.classList.contains("is-dislodged")) : null) || matches[0]
            || units.find(item => item.classList.contains("play-start-preview") && item.dataset.unitRegion === base(id));
        const halo = icon?.querySelector(".play-unit-halo")?.getBoundingClientRect();
        if (halo?.width) return {x: halo.left + halo.width / 2 - box.left, y: halo.top + halo.height / 2 - box.top, r: halo.width / 2};
        const point = locationPoint(id), matrix = svg.getScreenCTM();
        if (!point || !matrix) return null;
        const screenPoint = new DOMPoint(point.x, point.y).matrixTransform(matrix);
        return {x: screenPoint.x - box.left, y: screenPoint.y - box.top, r: 10};
    }
    function positionRing({pan = false} = {}) {
        const ring = $("play-map-command"), frame = $("play-map-frame");
        if (!ring || ring.hidden) return;
        const items = [...ring.querySelectorAll(".play-ring-button")], anchor = ringAnchor(ring.dataset.anchor);
        if (!anchor || !items.length) return;
        // Buttons start at the top and go clockwise, each just outside the
        // unit; the circle widens until no two buttons touch.
        const sizes = items.map(item => ({w: item.offsetWidth / 2, h: item.offsetHeight / 2}));
        let places = [];
        for (let attempt = 0, gap = anchor.r + 6; attempt < 24; attempt++, gap += 4) {
            places = sizes.map((size, index) => {
                const angle = -Math.PI / 2 + index * 2 * Math.PI / items.length, cos = Math.cos(angle), sin = Math.sin(angle);
                const reach = gap + size.w * Math.abs(cos) + size.h * Math.abs(sin);
                return {x: anchor.x + cos * reach, y: anchor.y + sin * reach, ...size};
            });
            if (places.every((a, i) => places.every((b, j) => j <= i || Math.abs(a.x - b.x) >= a.w + b.w + 5 || Math.abs(a.y - b.y) >= a.h + b.h + 5))) break;
        }
        // Keep clear of the zoom buttons along the top of the map.
        const margin = 8, width = frame.clientWidth, height = frame.clientHeight;
        const bar = frame.querySelector(".play-map-toolbar [role=group]")?.getBoundingClientRect();
        const topMargin = bar?.height ? Math.max(margin, bar.bottom - frame.getBoundingClientRect().top + 6) : margin;
        const left = Math.min(...places.map(item => item.x - item.w)), right = Math.max(...places.map(item => item.x + item.w));
        const top = Math.min(...places.map(item => item.y - item.h)), bottom = Math.max(...places.map(item => item.y + item.h));
        const shiftX = left < margin ? margin - left : right > width - margin ? width - margin - right : 0;
        const shiftY = top < topMargin ? topMargin - top : bottom > height - margin ? height - margin - bottom : 0;
        const matrix = svg.getScreenCTM(), scale = matrix ? Math.hypot(matrix.a, matrix.b) : 0;
        if (pan && (shiftX || shiftY) && scale && state.view && right - left <= width - 2 * margin && bottom - top <= height - topMargin - margin) {
            // When the ring opens at the edge, move the map a little so the
            // whole ring is visible around the unit.
            state.view = {...state.view, x: state.view.x - shiftX / scale, y: state.view.y - shiftY / scale};
            applyView();
            return;
        }
        items.forEach((item, index) => {
            const place = places[index];
            item.style.left = `${Math.min(width - margin - place.w, Math.max(margin + place.w, place.x))}px`;
            item.style.top = `${Math.min(height - margin - place.h, Math.max(topMargin + place.h, place.y))}px`;
        });
    }
    function hintPlan() {
        // The step line at the bottom of the map while an action is chosen.
        const guide = state.guide, current = source(state.selected), options = state.options;
        if (!guide || !current || state.history || !editAllowed() || guide.stage === "build_type") return null;
        const title = `${names[guide.kind] || guide.kind} · ${current.name}`;
        const back = !!(guide.supported_from || guide.coastChoices?.length || guide.unit_type);
        if (guide.stage === "loading") return {title, text: gettext("Finner tillatte valg …")};
        if (guide.stage === "confirm_core") return {title, text: gettext("Coring tar to bevegelsesfaser på rad. Mens enheten gjør coring, forsvarer den seg med styrke én og kan ikke få støtte."),
            actions: [{label: current.core_progress === 1 ? gettext("Bekreft coring – fullfør forsøk") : gettext("Bekreft coring – begynn forsøk"), handler: () => loadOptions(), attrs: {"data-confirm-core": "yes", class: "is-primary"}}]};
        if (guide.coastChoices?.length) return {title, back, text: gettext("Velg kyst med knappene på kartet.")};
        const choices = options?.stage === "unit" ? options.units || [] : options?.targets || [];
        const holdSupport = guide.kind === "support" && !!guide.supported_from && !!options?.can_hold;
        if (!choices.length && !holdSupport) return {title, back, text: gettext("Ingen tillatte valg ble funnet for denne handlingen.")};
        if (options?.stage === "unit") return {title, back, text: guide.kind === "convoy" ? gettext("Klikk hæren som skal fraktes over sjøen.") : gettext("Klikk enheten du vil støtte. Det kan også være et annet lands enhet.")};
        if (guide.kind === "support") return {title, back, text: !holdSupport ? gettext("Klikk hvor enheten skal flytte.") : choices.length ? gettext("Klikk hvor enheten skal flytte, eller klikk den igjen for å støtte at den holder.") : gettext("Klikk enheten igjen for å støtte at den holder."),
            actions: holdSupport ? [{label: gettext("Støtt hold"), handler: saveSupportHold, attrs: {"data-support-hold": "yes"}}] : []};
        if (guide.kind === "convoy") return {title, back, text: gettext("Klikk kysten hæren skal fraktes til.")};
        return {title, back, text: gettext("Klikk et markert område på kartet.")};
    }
    function renderHint() {
        const box = $("play-map-hint");
        if (!box) return;
        const plan = hintPlan(), message = state.flash || "";
        box.hidden = !plan && !message;
        if (box.hidden) return;
        box.dataset.kind = message ? "notice" : "step";
        $("play-map-hint-title").textContent = plan?.title || "";
        $("play-map-hint-title").hidden = !plan;
        $("play-map-hint-text").textContent = message || plan.text;
        const actions = $("play-map-hint-actions"); actions.replaceChildren();
        actions.hidden = !plan;
        if (!plan) return;
        for (const item of plan.actions || []) actions.append(button(item.label, item.handler, item.attrs));
        if (plan.back) actions.append(button(gettext("Tilbake"), backOneChoice, {"data-hint-back": "yes"}));
        actions.append(button(gettext("Avbryt"), cancelGuide, {"data-hint-cancel": "yes"}));
    }
    // A short message on the map (a saved order, a click that is not allowed).
    let flashTimer = 0;
    function flash(message) {
        window.clearTimeout(flashTimer);
        state.flash = message || "";
        if (state.flash) flashTimer = window.setTimeout(() => { state.flash = ""; renderHint(); }, 4500);
        renderHint();
    }
    function quiet() { window.clearTimeout(flashTimer); state.flash = ""; }
    function tell(message) { $("play-instruction").textContent = message; flash(message); }
    function cancelGuide() {
        quiet();
        // A build site has no step before its choice of unit: cancelling closes it.
        if (source(state.selected)?.unit_type === "build") { closeRing(); return; }
        const refocus = $("play-map-hint").contains(document.activeElement);
        state.guide = null; state.options = null; state.optionRevision++; state.popupSuppressed = false;
        renderCommand(); drawMap();
        if (refocus) focusRing();
    }
    function closeRing() {
        quiet();
        state.selected = ""; state.selectedStart = ""; state.startCoastChoices = null;
        state.guide = null; state.options = null; state.optionRevision++;
        renderCommand(); renderStartRows(); drawMap(); renderOrders();
    }
    function renderCommandPanel() {
        const data = state.data;
        if (!data) return;
        const select = $("play-source"), previous = state.selected;
        select.replaceChildren(node("option", {value: ""}, gettext("Velg enhet / sted")));
        for (const item of data.sources || []) select.append(node("option", {value: item.id}, `${item.name} · ${item.unit_type === "Fleet" ? gettext("Flåte") : item.unit_type === "build" ? gettext("Byggested") : gettext("Hær")}`));
        select.value = previous;
        select.disabled = !editAllowed() || data.phase.type === "StartUnits";
        const actions = $("play-actions"); actions.replaceChildren();
        const targets = $("play-target-options"); targets.replaceChildren();
        $("play-cancel").hidden = !state.guide;
        $("play-back").hidden = !state.guide || state.guide.stage === "loading";
        const adjustment = data.adjustment;
        $("play-adjustment-summary").hidden = data.phase.type !== "Adjustment" || !!state.history;
        if (data.phase.type === "Adjustment" && adjustment) {
            const summary = adjustment.required_disbands > 0
                ? interpolate(ngettext("Du må fjerne %(count)s enhet.", "Du må fjerne %(count)s enheter.", adjustment.required_disbands), {count: adjustment.required_disbands}, true)
                : interpolate(ngettext("%(count)s tillatt bygg", "%(count)s tillatte bygg", adjustment.allowed_builds), {count: adjustment.allowed_builds}, true) + "; " + interpolate(ngettext("%(count)s ledig byggested.", "%(count)s ledige byggesteder.", adjustment.available_sites), {count: adjustment.available_sites}, true);
            $("play-adjustment-summary").textContent = summary + " " + interpolate(gettext("%(chosen)s valgt, %(remaining)s gjenstår."), {chosen: adjustment.chosen, remaining: adjustment.remaining}, true) + (adjustment.unusable_builds ? " " + interpolate(gettext("%(count)s bygg kan ikke brukes fordi det mangler ledige, eide byggesentre."), {count: adjustment.unusable_builds}, true) : "");
        }
        const current = source(state.selected);
        $("play-command-title").textContent = current ? current.name : state.history ? gettext("Tidligere fase") : data.phase.type === "StartUnits" ? gettext("Velg et hjemområde") : gettext("Velg en enhet");
        if (state.history) { $("play-instruction").textContent = gettext("Du ser en ferdigbehandlet fase. Klikk en ordre for å fremheve den. Historikken kan ikke endres."); return; }
        if (data.phase.type === "StartUnits") { $("play-instruction").textContent = startChoiceLocked() ? gettext("Startenhetene dine er lagret. Velg «Endre startenheter» hvis du vil justere dem før fristen.") : data.start?.problem || gettext("Klikk et markert hjemområde og velg hær eller flåte i kartmenyen. Oppstartslisten er alternativ betjening."); return; }
        if (!editAllowed()) { $("play-instruction").textContent = data.party.status === "waiting" ? gettext("Partiet må startes før du kan gi ordre.") : data.party.status === "finished" ? gettext("Partiet er avsluttet. Kart og historikk kan fortsatt undersøkes.") : gettext("Denne fasen er stengt for endringer. Oppdater for å se neste fase."); return; }
        if (!current) { $("play-instruction").textContent = solo ? data.sources?.length ? gettext("Klikk en enhet på kartet, uansett land, eller velg den i listen.") : gettext("Dette landet har ingenting å velge i denne fasen.") : data.sources?.length ? gettext("Klikk en egen enhet på kartet, eller velg den i listen. Små og overlappende enheter kan alltid velges her.") : gettext("Ingen enheter eller byggesteder for landet ditt i denne fasen."); return; }
        if (!state.guide) for (const item of usefulKinds(current)) actions.append(button(item.name || names[item.id], () => beginAction(item.id), {"data-action": item.id}));
        const saved = data.orders?.find(row => base(row.order?.from) === base(state.selected) && row.nation_id === data.nation.id);
        if (saved && (!state.guide || state.guide.stage === "build_type")) actions.append(button(saved.order.kind === "build" ? gettext("Angre bygg") : gettext("Slett lagret ordre"), () => saveAction({action: "delete", province: saved.province || base(state.selected)}), {"data-action": "undo"}));
        if (!state.guide) { $("play-instruction").textContent = gettext("Velg hva enheten skal gjøre. Valget endrer ingen ordre før du velger handling og eventuelt mål."); return; }
        if (state.guide.stage === "confirm_core") {
            $("play-instruction").textContent = gettext("Velg coring i to bevegelsesfaser på rad. Angrep fra et annet land avbryter forsøket. Enheten kan ikke motta støtte mens den utfører coring.");
            targets.append(button(current.core_progress === 1 ? gettext("Bekreft coring – fullfør forsøk") : gettext("Bekreft coring – begynn forsøk"), () => loadOptions(), {"data-confirm-core": "yes", class: "play-target-choice"}));
            return;
        }
        if (state.guide.stage === "build_type") {
            $("play-instruction").textContent = gettext("Velg hvilken enhetstype du vil bygge.");
            targets.append(button(gettext("Bygg hær"), () => chooseBuildType("Army"), {"data-build-type": "Army"}));
            if (current.terrain !== "land") targets.append(button(gettext("Bygg flåte"), () => chooseBuildType("Fleet"), {"data-build-type": "Fleet"}));
            return;
        }
        $("play-instruction").textContent = state.options?.explanation || (state.guide.stage === "loading" ? gettext("Finner tillatte valg …") : gettext("Velg et markert område."));
        if (state.guide.stage === "loading") return;
        const choices = state.options?.stage === "unit" ? state.options.units || [] : state.options?.targets || [];
        if (state.guide.kind === "support" && state.guide.supported_from && state.options?.can_hold) targets.append(button(gettext("Støtt enheten i å holde"), saveSupportHold, {"data-support-hold": "yes", class: "play-target-choice"}));
        if (!choices.length) { if (!state.options?.can_hold) targets.append(node("p", {}, gettext("Ingen tillatte valg ble funnet for denne handlingen."))); return; }
        const label = node("label", {for: "play-target-select"}, state.options.stage === "unit" ? gettext("Velg enheten som støttes / konvoieres") : gettext("Velg mål eller separat kyst"));
        const list = node("select", {id: "play-target-select"});
        list.append(node("option", {value: ""}, gettext("Velg på kartet eller i listen")));
        for (const id of choices) list.append(node("option", {value: id}, locationName(id)));
        list.addEventListener("change", () => { if (list.value) chooseOption(list.value); });
        targets.append(label, list);
        if (state.guide.coastChoices?.length) {
            targets.append(node("p", {}, gettext("Velg riktig kyst. Flåten kan ikke bytte kyst gjennom land.")));
            for (const id of state.guide.coastChoices) targets.append(button(locationName(id), () => chooseOption(id), {class: "play-target-choice", "data-coast-choice": id}));
        }
    }
    async function loadOptions() {
        if (!state.guide) return;
        const revision = ++state.optionRevision;
        state.guide.stage = "loading"; state.options = null; renderCommand(); drawMap();
        try {
            const parameters = {options: 1, from: state.selected, kind: state.guide.kind, supported_from: state.guide.supported_from || "", unit_type: state.guide.unit_type || ""};
            const result = await request(url(parameters));
            if (revision !== state.optionRevision || !state.guide) return;
            state.options = result; state.guide.stage = result.stage;
            if (result.stage === "none") {
                const order = {kind: state.guide.kind, from: state.selected};
                if (state.guide.unit_type) order.unit_type = state.guide.unit_type;
                await saveAction({action: "save", order});
                return;
            }
            if (state.guide.kind === "build") {
                result.targets = (result.targets || []).filter(id => base(id) === base(state.selected));
                if (result.targets.length === 1) { chooseOption(result.targets[0]); return; }
                state.guide.coastChoices = result.targets;
            }
            renderCommand(); drawMap();
        } catch (error) {
            if (revision !== state.optionRevision) return;
            showError(error.message); state.guide = null; state.options = null; renderCommand(); drawMap();
        }
    }
    function beginAction(kind) {
        if (!editAllowed() || !source(state.selected)) return;
        showError(""); quiet();
        if (kind === "hold" || kind === "disband") {
            state.guide = null; state.options = null;
            saveAction({action: "save", order: {kind, from: state.selected}}); return;
        }
        if (kind === "core") { state.guide = {kind, stage: "confirm_core"}; state.options = null; renderCommand(); drawMap(); return; }
        state.guide = {kind, stage: kind === "build" ? "build_type" : "loading"};
        if (kind === "build") { state.options = null; renderCommand(); drawMap(); return; }
        loadOptions();
    }
    function chooseBuildType(type) {
        if (!state.guide) return;
        quiet();
        state.guide.unit_type = type;
        loadOptions();
    }
    function saveSupportHold() {
        // Support to hold: the supporting unit's order names the unit it helps.
        const guide = state.guide;
        if (!guide || guide.kind !== "support" || !guide.supported_from || !state.options?.can_hold) return;
        saveAction({action: "save", order: {kind: "support_hold", from: state.selected, target: guide.supported_from}});
    }
    function backOneChoice() {
        const guide = state.guide;
        if (!guide) return;
        quiet();
        if (guide.kind === "build" && guide.unit_type) { delete guide.unit_type; guide.coastChoices = null; guide.stage = "build_type"; state.options = null; renderCommand(); drawMap(); return; }
        if (guide.coastChoices?.length) { guide.coastChoices = null; delete guide.coastAnchor; renderCommand(); drawMap(); return; }
        if (guide.supported_from) { delete guide.supported_from; loadOptions(); return; }
        cancelGuide();
    }
    function chooseStartValue(value) {
        const id = state.selectedStart;
        if (!id || !editAllowed() || startChoiceLocked()) return;
        state.startValues[id] = value; state.startCoastChoices = null; state.startDirty = true;
        // The new unit is drawn on the map; the ring closes until the place is clicked again.
        state.popupSuppressed = true;
        saveStatus(gettext("Startvalg ikke bekreftet"), "pending"); renderStartRows(); renderReady(); drawMap(); renderRing();
        if (Object.values(state.startValues).filter(Boolean).length === Number(state.data.start.count)) submitStartValues();
    }
    function submitStartValues() {
        if (!editAllowed() || startChoiceLocked()) return;
        const units = Object.values(state.startValues).filter(Boolean).map(value => { const [type, id] = value.split("|"); return {type, region: id, nation: state.data.nation.id}; });
        saveAction({action: "start_units", units});
    }
    function chooseOption(id) {
        if (!state.guide || !state.options || !editAllowed()) return;
        const guide = state.guide;
        if (state.options.stage === "unit") {
            if (!(state.options.units || []).includes(id)) return;
            if (guide.kind === "support_hold") { saveAction({action: "save", order: {kind: guide.kind, from: state.selected, target: id}}); return; }
            guide.supported_from = id; guide.coastChoices = null; loadOptions(); return;
        }
        if (!(state.options.targets || []).includes(id)) return;
        quiet();
        if (guide.kind === "support") { saveAction({action: "save", order: {kind: "support_move", from: state.selected, supported_from: guide.supported_from, to: id}}); return; }
        const order = {kind: guide.kind, from: state.selected, to: id};
        if (guide.supported_from) order.supported_from = guide.supported_from;
        if (guide.unit_type) order.unit_type = guide.unit_type;
        if (guide.kind === "build") { order.from = id; delete order.to; }
        saveAction({action: "save", order});
    }
    function handleMapChoice(id, unit, ghost = false, {keyboard = false} = {}) {
        if (state.wasDragged) return;
        const chosenRegion = region(id);
        if (chosenRegion?.terrain === "blocked" || chosenRegion?.region_kind === "blocked") {
            tell(interpolate(gettext("%(value1)s er blokkert. Hærer og flåter kan ikke stå eller flytte her; området kan ikke eies eller erobres."), {value1: (chosenRegion.name)}, true));
            return;
        }
        if (waitingBattles()) {
            const battle = battleList.at(unit?.location || id);
            if (battle) battleList.show(battle.id, {focus: keyboard}); else tell(interpolate(gettext("%(place)s: Her er det ikke noe slag i denne runden."), {place: locationName(id)}, true));
            return;
        }
        const other = countryAt(id, unit);
        if (state.data?.phase?.type === "StartUnits" && !state.history) {
            if (other) { switchCountry(other.id, {place: id, keyboard}); return; }
            if (startChoiceLocked()) { tell(gettext("Startenhetene dine er lagret. Velg «Endre startenheter» hvis du vil justere dem før fristen.")); return; }
            const row = state.data.start?.rows?.find(item => item.id === base(id));
            // Clicking the open place again closes its buttons.
            if (row && row.id === state.selectedStart && !state.popupSuppressed && !state.startCoastChoices) { closeRing(); return; }
            if (row) { quiet(); state.selectedStart = row.id; state.startCoastChoices = null; state.popupSuppressed = false; renderStartRows(); drawMap(); renderRing({focus: keyboard}); }
            else {
                state.popupSuppressed = true; state.selectedStart = ""; renderStartRows(); drawMap(); renderRing();
                tell(solo ? nothingHere(id) : interpolate(gettext("%(region)s er ikke et tillatt startsted for landet ditt. Velg et markert startsted eller et sted i listen."), {region: chosenRegion?.name || locationName(id)}, true));
            }
            return;
        }
        if (state.history) {
            if (!unit) { selectSource(id); return; }
            const row = historyOrderForUnit(unit, ghost);
            if (row) showOutcome(row);
            else {
                state.selected = id; state.focusOrder = "";
                $("play-result-explanation").textContent = gettext("Denne enheten har ingen behandlet ordre i den valgte fasen.");
                drawMap(); renderOrders();
            }
            return;
        }
        if (state.guide && state.options) {
            const guide = state.guide;
            // Supporting: clicking the chosen unit (or its province) again supports it in holding.
            if (guide.kind === "support" && guide.supported_from && state.options.stage === "target" && (unit?.location === guide.supported_from || base(id) === base(guide.supported_from))) {
                if (state.options.can_hold) saveSupportHold();
                else tell(gettext("Denne enheten kan ikke få støtte til å holde herfra. Klikk et markert mål."));
                return;
            }
            const candidates = state.options.stage === "unit" ? state.options.units || [] : state.options.targets || [];
            const matches = candidates.filter(value => value === id || base(value) === base(id));
            if (unit && matches.includes(unit.location)) { chooseOption(unit.location); return; }
            if (matches.length === 1) { chooseOption(matches[0]); return; }
            if (matches.length > 1) { quiet(); guide.coastChoices = matches; guide.coastAnchor = base(id); renderCommand(); focusLocation(id); if (keyboard) focusRing(); return; }
            tell(gettext("Dette området er ikke et tillatt valg for handlingen. Velg et markert område, eller avbryt og velg en annen enhet."));
            return;
        }
        // Clicking the selected unit again closes its buttons.
        if (unit && !ghost && unit.location === state.selected && !state.guide && !state.popupSuppressed) { closeRing(); return; }
        if (other) { switchCountry(other.id, {place: id, keyboard}); return; }
        const own = (state.data?.sources || []).filter(item => base(item.id) === base(id));
        if (unit && state.data.phase.type === "Retreat" && !unit.dislodged) { tell(gettext("Dette er en vanlig enhet. Bare markerte, fordrevne enheter kan gi retrettordre.")); return; }
        const buildSource = own.find(item => item.unit_type === "build" && !item.id.includes("/"));
        if (buildSource) { selectSource(buildSource.id, {keyboard}); return; }
        if (unit && source(unit.location)) { selectSource(unit.location, {keyboard}); return; }
        if (own.length === 1) { selectSource(own[0].id, {keyboard}); return; }
        if (own.length > 1) {
            quiet(); state.selected = id; state.guide = null; state.options = null; renderCommand(); drawMap();
            tell(gettext("Flere enheter eller kyster finnes her. Velg den nøyaktige enheten eller byggestedet i listen."));
            $("play-source").focus({preventScroll: true}); return;
        }
        // Someone else's unit or an empty province: the open buttons close.
        if (state.selected || state.guide) closeRing();
        tell(solo ? nothingHere(id) : interpolate(gettext("%(value1)s. Du kan bare gi ordre til egne enheter. Andre lands enheter kan velges når du gir støtte eller konvoi."), {value1: (locationName(id))}, true));
    }
    // Solo games. The server sends one country's choices at a time, and
    // ``countries`` says what the others lack and where they can act: a click
    // on one of those places changes country and opens the place.
    const nothingHere = id => interpolate(gettext("%(place)s: Her er det ingenting å velge i denne fasen."), {place: locationName(id)}, true);
    function countryAt(id, unit) {
        if (!solo || state.history || (unit && !unit.dislodged && state.data.phase.type === "Retreat")) return null;
        const here = (state.data.countries || []).filter(item => item.places.some(place => base(place) === base(id)));
        return here.some(item => item.id === state.data.nation.id) ? null : here[0] || null;
    }
    function nextCountry() {
        const rows = state.data?.countries || [], shown = rows.findIndex(item => item.id === state.data.nation.id);
        return [...rows.slice(shown + 1), ...rows.slice(0, Math.max(shown, 0))].find(item => item.missing > 0) || null;
    }
    const ordersMissing = () => (state.data?.countries || []).reduce((sum, item) => sum + item.missing, 0);
    function switchCountry(id, {place = "", keyboard = false} = {}) {
        if (!solo || state.busy || state.history || id === state.data?.nation?.id) return;
        // Start units that are placed but not saved yet are kept for later.
        if (state.startDirty) state.startDrafts.set(state.data.nation.id, {...state.startValues});
        Object.assign(state, {startDirty: false, startEditing: false, selected: "", selectedStart: "", startCoastChoices: null, guide: null, options: null});
        state.optionRevision++;
        quiet(); renderRing(); renderHint();
        bootstrap.nation = id;
        state.nextPlace = place ? {nation: id, place, keyboard} : null;
        state.dataRevision++;
        refresh();
    }
    function openNextPlace() {
        const next = state.nextPlace;
        state.nextPlace = null;
        if (!next || next.nation !== state.data.nation.id || state.history) return;
        const retreat = state.data.phase.type === "Retreat";
        const unit = (state.data.units || []).find(item => base(item.location) === base(next.place) && !!item.dislodged === retreat);
        focusLocation(unit?.location || next.place);
        handleMapChoice(unit?.location || next.place, unit, false, {keyboard: next.keyboard});
    }
    function renderCountries() {
        const select = $("play-nation-select");
        if (!select) return;
        const rows = state.data?.countries || [], locked = !!waitingBattles(), labels = rows.map(item => state.history || locked ? item.name
            : item.out ? interpolate(gettext("%(country)s · ute av spillet"), {country: item.name}, true)
            : item.missing ? interpolate(gettext("%(country)s · %(count)s gjenstår"), {country: item.name, count: item.missing}, true)
            : item.name + (item.places.length ? " ✓" : ""));
        // An open list is only rebuilt when something in it has changed.
        if (select.dataset.labels !== labels.join("|")) {
            select.dataset.labels = labels.join("|");
            select.replaceChildren(...rows.map((item, index) => node("option", {value: item.id}, labels[index])));
        }
        select.value = state.data?.nation?.id || "";
        select.disabled = state.busy || !!state.history || locked;
        $("play-next-nation").hidden = !editAllowed() || !nextCountry();
    }
    function renderOrders() {
        const list = $("play-order-list"); list.replaceChildren();
        const orders = state.data?.orders || [];
        $("play-orders-title").textContent = state.history ? gettext("Behandlede ordre") : solo ? gettext("Lagrede ordre for alle landene") : state.data?.party?.is_test ? gettext("Ordre i testpartiet") : gettext("Dine lagrede ordre");
        $("play-order-explanation").textContent = state.history ? gettext("Disse ordrene er ferdigbehandlet og kan ikke endres. Utfallet vises under historikken.") : waitingBattles() ? solo || !state.data.nation?.id ? gettext("Ordrene er låst.") : gettext("Ordrene er låst. De andre ser bare ordrene til enheter som er med i et slag.") : solo ? gettext("En tillatt ordre kan mislykkes når alle lands ordre beregnes samlet.") : state.data?.party?.is_test ? gettext("Administrator ser testlandenes ordre. Bytt land i testkontrollen for å endre et annet lands ordre.") : gettext("Ordrene er hemmelige før behandling. En tillatt ordre kan mislykkes når alle lands ordre beregnes samlet.");
        if (!orders.length) { list.append(node("li", {class: "play-order-empty"}, gettext("Ingen lagrede ordre."))); return; }
        for (const row of orders) {
            const order = row.order || {}, id = order.from || row.province;
            const selected = state.selected && base(state.selected) === base(id);
            const li = node("li", {class: selected ? "is-selected" : "", "data-order-province": row.province || base(id)});
            const prefix = state.data.party.is_test || state.history || solo ? (row.nation ? row.nation + ": " : "") : "";
            li.append(button(prefix + row.text, () => { if (solo && !state.history && row.nation_id !== state.data.nation.id) switchCountry(row.nation_id, {place: id}); else selectSource(id, {focus: true}); }, {class: "play-order-select", "aria-pressed": String(!!selected)}));
            if (editAllowed() && (solo || row.nation_id === state.data.nation.id)) li.append(button("×", () => saveAction({action: "delete", nation: row.nation_id, province: row.province || base(id)}), {class: "play-order-delete", "aria-label": gettext("Slett ordren: ") + row.text}));
            list.append(li);
        }
    }
    function renderStartRows() {
        const data = state.data, startup = data?.phase?.type === "StartUnits" && !!data?.nation?.id && !state.history;
        $("play-start-section").hidden = !startup;
        if (!startup) return;
        const rows = $("play-start-rows"); rows.replaceChildren();
        const confirmed = startChoiceLocked();
        $("play-start-confirm").hidden = confirmed;
        if (confirmed) {
            $("play-start-summary").textContent = gettext("Startenhetene dine er lagret. Du trenger ikke bekrefte dem på nytt.");
            rows.append(button(gettext("Endre startenheter"), () => {
                state.startEditing = true;
                renderStartRows(); renderCommand(); drawMap();
                rows.querySelector("select")?.focus({preventScroll: true});
            }, {class: "button button-secondary", "data-start-edit": "yes", ...(!editAllowed() ? {disabled: ""} : {})}));
            return;
        }
        const chosen = Object.values(state.startValues).filter(Boolean).length;
        $("play-start-summary").textContent = interpolate(ngettext("Velg nøyaktig %(count)s enhet. %(placed)s er plassert%(status)s.", "Velg nøyaktig %(count)s enheter. %(placed)s er plassert%(status)s.", data.start.count), {count: data.start.count, placed: chosen, status: state.startDirty ? gettext(" – ikke bekreftet") : ""}, true);
        if (data.start.problem) $("play-start-summary").textContent += " " + data.start.problem;
        for (const item of data.start.rows || []) {
            const wrapper = node("div", {class: `play-start-row${state.selectedStart === item.id ? " is-selected" : ""}`, "data-start-base": item.id});
            const select = node("select", {id: `play-start-${item.id}`, "aria-label": gettext("Startenhet i ") + item.name});
            if (!(item.choices || []).some(choice => choice.value === "")) select.append(node("option", {value: ""}, gettext("Ingen enhet")));
            for (const choice of item.choices || []) select.append(node("option", {value: choice.value}, choice.label));
            select.value = state.startValues[item.id] || ""; select.disabled = !editAllowed();
            const label = node("label", {for: select.id}, item.name);
            label.addEventListener("click", () => { state.selectedStart = item.id; focusLocation(item.id); drawMap(); });
            select.addEventListener("change", () => { state.startValues[item.id] = select.value; state.startDirty = true; state.selectedStart = item.id; saveStatus(gettext("Startvalg ikke bekreftet"), "pending"); renderStartRows(); renderReady(); drawMap(); });
            wrapper.append(label, select); rows.append(wrapper);
        }
        if (data.start.saved) rows.append(button(gettext("Behold lagrede startenheter"), () => {
            state.startEditing = false; state.startDirty = false; state.selectedStart = "";
            state.startValues = {};
            for (const item of data.start.rows || []) state.startValues[item.id] = "";
            for (const unit of data.start.selection || []) state.startValues[base(unit.region)] = `${unit.type}|${unit.region}`;
            state.startCoastChoices = null; state.popupSuppressed = true;
            saveStatus(gettext("Lagret på serveren"));
            renderStartRows(); renderReady(); renderCommand(); drawMap();
        }, {class: "button button-secondary", "data-start-cancel-edit": "yes", ...(!editAllowed() ? {disabled: ""} : {})}));
        $("play-start-confirm").disabled = !editAllowed() || chosen !== Number(data.start.count);
    }
    function renderHistory() {
        const select = $("play-history-select"); select.replaceChildren(node("option", {value: ""}, gettext("Nåværende fase")));
        for (const row of state.data?.history || []) select.append(node("option", {value: row.id}, row.label + " · " + dateText(row.processed_at)));
        select.value = state.history;
        $("play-history-moment").value = state.historyStage;
        $("play-history-moment").disabled = !state.history;
        $("play-history-live").hidden = !state.history;
        const results = $("play-history-results"); results.replaceChildren();
        const view = state.data?.history_view;
        $("play-result-review").hidden = !view;
        document.querySelectorAll("[data-result-stage]").forEach(item => item.setAttribute("aria-pressed", String(item.dataset.resultStage === state.historyStage)));
        if (!view) return;
        $("play-result-title").textContent = gettext("Resultat: ") + view.label;
        const current = state.data.current_phase;
        $("play-result-current").textContent = interpolate(gettext("Dette er en gjennomgang, ikke en ekstra spillfase. Gjeldende fase: %(value1)s.%(value2)s"), {value1: (current?.label || gettext("se overskriften")), value2: (current?.deadline && !bootstrap.practice ? gettext(" Fristen løper allerede: ") + dateText(current.deadline) + "." : "")}, true);
        results.append(node("p", {class: "party-notice"}, gettext("Historisk kart – ingen ordre eller enheter her kan endres.")));
        const outcomes = view.outcomes || [];
        if (outcomes.length) {
            const ul = node("ul");
            for (const row of outcomes) {
                const li = node("li"); li.append(button(row.text || `${locationName(row.location)}: ${row.result}`, () => { const order = state.data.orders.find(item => item.order?.from === row.location); showOutcome(order || row); }, {class: "play-link-button"})); ul.append(li);
            }
            results.append(ul);
        }
    }
    function renderPracticeRound(data, startupConfirmed) {
        // Against the computer (practice.py) there is no deadline: this button
        // lets it choose for the other countries and plays the phase at once.
        renderCountries();
        const waiting = state.busy && state.playingRound;
        $("play-ready").hidden = !data?.phase?.can_edit || !startupConfirmed || !!state.history;
        $("play-ready").disabled = state.busy;
        $("play-ready").textContent = waiting ? roundText() : solo ? gettext("Avgjør runden") : gettext("Send ordrene og spill runden");
        const missing = solo ? ordersMissing() : Number(data?.phase?.missing_orders || 0);
        $("play-ready-explanation").textContent = state.history || $("play-ready").hidden ? "" : (missing && data.phase.type === "Movement" ? interpolate(ngettext("%(missing)s enhet har ingen ordre og blir stående.", "%(missing)s enheter har ingen ordre og blir stående.", missing), {missing}, true) + " " : "") + (solo ? "" : gettext("Datamaskinen velger for de andre landene, og runden avgjøres med en gang."));
    }
    const roundText = () => solo ? gettext("Avgjør runden …") : gettext("Datamaskinen tenker …");
    function renderReady() {
        const data = state.data, readiness = data?.readiness || {};
        const ready = (readiness.ready_nations || []).includes(data?.nation?.id);
        const startupConfirmed = data?.phase?.type !== "StartUnits" || !state.startDirty && (solo || !!data?.start?.saved);
        if (bootstrap.practice) { renderPracticeRound(data, startupConfirmed); return; }
        const allowed = !!data?.phase?.can_edit && startupConfirmed && !state.history && !!data?.nation?.id && (readiness.required_nations || []).includes(data.nation.id);
        $("play-ready").hidden = !allowed;
        $("play-ready").disabled = state.busy;
        $("play-ready").textContent = ready ? gettext("Angre klar – jeg vil endre ordre") : gettext("Jeg er klar");
        $("play-ready").setAttribute("aria-pressed", String(ready));
        $("play-ready-explanation").textContent = state.history || waitingBattles() ? "" : interpolate(gettext("%(value1)s av %(value2)s land er klare. %(value3)s"), {value1: ((readiness.ready_nations || []).length), value2: ((readiness.required_nations || []).length), value3: (readiness.early_finish_enabled ? gettext("Fasen kan avsluttes tidlig når alle er klare. Du kan angre frem til fasen låses.") : gettext("Fasen følger fristen selv om alle er klare."))}, true);
    }
    function renderInactivity() {
        // The warning before automatic surrender (an optional party rule). It
        // goes away as soon as you act in this phase: an order, start units
        // or "I'm ready" resets the count when the phase is processed.
        const box = $("play-inactivity-warning");
        if (!box) return;
        const data = state.data || {}, info = data.inactivity || {}, nation = data.nation?.id;
        const missed = Number(info.missed || 0), limit = Number(info.limit || 0);
        const acted = (data.orders || []).some(row => row.nation_id === nation)
            || (data.readiness?.ready_nations || []).includes(nation)
            || (data.phase?.type === "StartUnits" && !!data.start?.saved);
        const show = !state.history && !!nation && limit > 0 && missed > 0 && !acted && data.party?.status === "running" && !!data.phase?.can_edit;
        box.hidden = !show;
        box.textContent = show ? interpolate(ngettext("Du har ikke gitt ordre i %(missed)s bevegelsesrunde. Etter %(limit)s runder på rad uten ordre overgir du deg automatisk. Gi ordre eller trykk «Jeg er klar» i denne fasen.", "Du har ikke gitt ordre i %(missed)s bevegelsesrunder på rad. Etter %(limit)s runder på rad uten ordre overgir du deg automatisk. Gi ordre eller trykk «Jeg er klar» i denne fasen.", missed), {missed, limit}, true) : "";
    }
    function renderSurrender() {
        const control = $("play-surrender");
        if (!control) return;
        control.hidden = !!state.history || state.data?.party?.status !== "running" || !!state.data?.party?.is_test || !state.data?.nation?.id;
    }
    function renderHeader() {
        const data = state.data, phase = data.current_phase || data.phase;
        $("play-nation").textContent = data.nation?.name || gettext("Ingen spillerplass");
        $("play-phase").textContent = phase.label || phase.type;
        const pagePhase = $("play-page-phase");
        if (pagePhase) pagePhase.textContent = phase.label || phase.type;
        $("play-deadline").textContent = phase.battles ? gettext("Venter på slagene") : dateText(phase.deadline);
        const missing = solo ? ordersMissing() : Number(data.phase.missing_orders || 0);
        $("play-missing").textContent = state.history ? gettext("Resultatkart – kan ikke redigeres") : phase.battles ? gettext("Ordrene er låst.") : phase.type === "StartUnits" ? (solo ? !missing : data.start?.saved) && !state.startDirty ? gettext("Startenheter lagret") : gettext("Velg startenheter") : interpolate(ngettext("%(count)s enhet mangler ordre", "%(count)s enheter mangler ordre", missing), {count: missing}, true);
        $("play-map-title").textContent = state.history ? `${state.historyStage === "before" ? gettext("Før") : state.historyStage === "orders" ? gettext("Ordre og utfall") : gettext("Etter")}: ${data.history_view?.label || gettext("behandlet fase")}` : phase.type === "Retreat" ? gettext("Retrett – bare fordrevne enheter") : gettext("Kart og ordre");
        // The floating title only adds information in history and retreats.
        $("play-map-title").classList.toggle("is-routine", !state.history && phase.type !== "Retreat");
        const victory = data.party?.victory_rules;
        $("play-victory").textContent = Array.isArray(victory) ? gettext("Seier: ") + victory.join(" · ") : typeof victory === "string" ? gettext("Seier: ") + victory : "";
        countdown();
        // The practice page has the closing section ready; it shows when the game ends.
        const closing = document.querySelector("[data-party-result]");
        if (closing) closing.hidden = data.party.status !== "finished";
        const notice = $("play-phase-notice");
        if (data.party.status === "finished") { notice.hidden = false; notice.textContent = gettext("Partiet er avsluttet. ") + (data.result?.summary || gettext("Se resultat og ferdigbehandlede faser nedenfor.")); }
        else if (!state.history) { notice.hidden = true; }
        const warnings = data.warnings || [];
        $("play-map-warnings").hidden = !warnings.length;
        $("play-map-warning-title").textContent = interpolate(ngettext("Kartkontroll: %(count)s merknad", "Kartkontroll: %(count)s merknader", warnings.length), {count: warnings.length}, true);
        const warningList = $("play-map-warning-list"); warningList.replaceChildren();
        for (const item of warnings) {
            const li = node("li");
            if (item.region_ids?.length) li.append(button(item.message, () => { state.selected = item.region_ids[0]; focusLocation(state.selected); drawMap(); renderOrders(); }, {class: "play-link-button"}));
            else li.textContent = item.message || item;
            warningList.append(li);
        }
    }
    function applyData(data) {
        if (!data?.map || !data?.phase) throw new Error(gettext("Spillet kunne ikke lastes. Prøv «Oppdater», eller åpne ordre uten kart."));
        const previousKey = state.data?.phase?.key;
        const changed = previousKey && previousKey !== data.phase.key && !state.history;
        // The deadline passed and the round waits for its battles: an unfinished order is dropped.
        const locked = !state.history && !!data.battles && !state.data?.battles;
        state.data = data;
        setHistoryMode();
        if (!state.history) document.querySelectorAll("input[name=phase_key]").forEach(input => { input.value = data.phase.key; });
        if (data.phase.server_now) state.clockOffset = new Date(data.phase.server_now).getTime() - Date.now();
        if (changed) { state.selected = ""; state.selectedStart = ""; state.startCoastChoices = null; state.guide = null; state.options = null; state.optionRevision++; state.startDirty = false; state.startEditing = false; showError(state.playingRound ? "" : gettext("Fasen er endret. Kart og ordre viser nå den nye fasen.")); }
        if (locked) { state.selected = ""; state.guide = null; state.options = null; state.optionRevision++; }
        if (!state.startDirty || changed) {
            state.startValues = {};
            for (const item of data.start?.rows || []) state.startValues[item.id] = "";
            for (const unit of data.start?.selection || []) state.startValues[base(unit.region)] = `${unit.type}|${unit.region}`;
        }
        if (solo) {
            bootstrap.nation = data.nation.id;
            if (changed || !previousKey) { state.pickCountry = true; state.startDrafts.clear(); }
            const draft = state.startDrafts.get(data.nation.id);
            if (draft && !state.history) {
                state.startDrafts.delete(data.nation.id);
                state.startValues = draft; state.startDirty = true; saveStatus(gettext("Startvalg ikke bekreftet"), "pending");
            }
        }
        screen.hidden = false; $("play-loading").hidden = true; $("play-load-fallback").hidden = true;
        renderHeader(); renderFog(); renderBattles(); renderLeaderboard(); renderCommand(); renderOrders(); renderStartRows(); renderReady(); renderInactivity(); renderHistory(); drawMap();
        const latest = data.newest_movement_record;
        // Opening or reloading a game always starts in its current phase.
        // A result review can still open when a live session observes a change.
        if (changed && !state.history && latest?.id) {
            const key = `diplomacy-reviewed-movement:${data.party.id}:${data.nation.id || "spectator"}`;
            let seen = state.reviewedMovement;
            try { seen = localStorage.getItem(key); } catch (_) { /* In-memory review works with storage disabled. */ }
            if (String(seen || "") !== String(latest.id)) {
                state.reviewedMovement = String(latest.id);
                try { localStorage.setItem(key, String(latest.id)); } catch (_) { /* No persistent storage. */ }
                fitView(); openHistory(String(latest.id), "orders");
            }
        }
        if (!solo || state.history) return;
        // A new phase opens on a country that has something to decide.
        const pick = state.pickCountry && !data.countries.find(item => item.id === data.nation.id)?.places.length && nextCountry();
        state.pickCountry = false;
        if (pick) switchCountry(pick.id); else openNextPlace();
    }
    function pendingText(country) {
        const values = {gain: country.pending_gain || 0, loss: country.pending_loss || 0};
        if (values.gain && values.loss) return interpolate(gettext("Etter høsten hvis stillingen holder: +%(gain)s / −%(loss)s"), values, true);
        return values.gain ? interpolate(gettext("Etter høsten hvis stillingen holder: +%(gain)s"), values, true) : interpolate(gettext("Etter høsten hvis stillingen holder: −%(loss)s"), values, true);
    }
    function renderLeaderboard() {
        const panel = $("play-leaderboard"), data = state.data?.leaderboard;
        if (!panel) return;
        panel.hidden = !data;
        if (!data) return;
        $("play-leaderboard-moment").textContent = data.label;
        $("play-leaderboard-target").textContent = data.sc_target
            ? interpolate(gettext("SC-krav for seier: %(value1)s."), {value1: (data.sc_target)}, true) : gettext("Seier avgjøres av betingelsene nedenfor; det er ikke valgt et eget SC-mål.");
        const rows = $("play-leaderboard-rows"); rows.replaceChildren();
        for (const country of data.rows) {
            const row = node("li", {class: country.is_own ? "is-own" : "", "data-leaderboard-nation": country.nation});
            const swatch = node("span", {class: "play-country-swatch", "aria-hidden": "true"}); swatch.style.backgroundColor = country.color;
            row.append(node("span", {class: "play-country-rank"}, `${country.rank}.`), swatch,
                node("strong", {}, country.name + (country.is_own ? gettext(" (du)") : "")),
                node("span", {class: "play-country-sc"}, data.sc_target ? interpolate(gettext("%(value1)s / %(value2)s SC"), {value1: (country.sc), value2: (data.sc_target)}, true) : interpolate(gettext("%(value1)s SC"), {value1: (country.sc)}, true)));
            if (country.status !== gettext("Aktiv")) row.append(node("small", {}, country.status));
            if (country.pending_gain || country.pending_loss) row.append(node("small", {class: "play-country-pending", "data-pending-gain": country.pending_gain || 0, "data-pending-loss": country.pending_loss || 0}, pendingText(country)));
            rows.append(row);
        }
        $("play-leaderboard-victories").replaceChildren(...data.victory_rules.map(text => node("li", {}, text)));
    }
    function setHistoryMode() {
        renderSurrender();
        if (state.history) {
            document.querySelectorAll('form[method="post"] button, form[method="post"] select, form[method="post"] textarea, form[method="post"] input:not([type="hidden"])').forEach(input => {
                if (!historyDisabled.has(input)) historyDisabled.set(input, input.disabled);
                input.disabled = true;
            });
        } else {
            historyDisabled.forEach((disabled, input) => { if (input.isConnected) input.disabled = disabled; });
            historyDisabled.clear();
        }
    }
    async function refresh({quiet = false} = {}) {
        if (state.loading || state.busy) { if (!quiet) state.refreshQueued = true; return; }
        state.loading = true;
        const revision = state.dataRevision;
        try {
            const parameters = state.history ? {record: state.history, stage: state.historyStage} : {};
            let data;
            if (bootstrap.map_url) {
                await loadStatic();
                data = await request(url({...parameters, format: "state"}), {}, true);
            } else data = await request(url(parameters));
            if (revision !== state.dataRevision || state.busy) return;
            if (data !== null) applyData(compose(data.data || data));
            if (!state.startDirty) battleStatus();
            // A failed automatic update (for example while the phone woke up)
            // is cleared by the next one that works; a failed save is not.
            if (!quiet || state.refreshFailed) showError("");
            state.refreshFailed = false;
        } catch (error) {
            showError(error.message); saveStatus(gettext("Kunne ikke hente spillet"), "error");
            state.refreshFailed = true;
            if (!state.data) { $("play-loading").textContent = error.message; $("play-load-fallback").hidden = false; }
        } finally {
            state.loading = false;
            if (state.refreshQueued && !state.busy) { state.refreshQueued = false; refresh(); }
        }
    }
    async function saveAction(fields) {
        const battles = fields.action === "battles";
        if (battles ? state.busy || !waitingBattles()?.can_decide : !editAllowed()) return;
        state.playingRound = battles ? fields.step === "complete" : !!bootstrap.practice && fields.action === "ready";
        state.busy = true; state.dataRevision++; saveStatus(state.playingRound && !battles ? roundText() : gettext("Lagrer …"), "saving"); showError("");
        renderReady(); renderInactivity(); renderRing(); renderHint(); renderBattles();
        try {
            const format = state.static ? {format: "state"} : {};
            const body = JSON.stringify({nation: state.data.nation?.id || bootstrap.nation, phase_key: state.data.phase.key, ...format, ...fields});
            let result = null;
            for (let attempt = 1; !result; attempt++) {
                try {
                    result = await request(bootstrap.action_url, {method: "POST", headers: {"Content-Type": "application/json", "X-CSRFToken": csrf()}, body});
                } catch (error) {
                    // The computer is thinking for another practice game: wait here, not on the server.
                    if (!error.busy || attempt >= 20) throw error;
                    await new Promise(resolve => window.setTimeout(resolve, 1000));
                }
            }
            state.guide = null; state.options = null; state.optionRevision++;
            if (fields.action === "start_units") { state.startDirty = false; state.startEditing = false; }
            if (["save", "delete", "start_units"].includes(fields.action)) {
                // A successful save ends this editing action. Keep the order,
                // but do not reopen its menu during applyData or later polls.
                state.selected = ""; state.selectedStart = "";
                state.startCoastChoices = null; state.popupSuppressed = true;
            }
            state.busy = false;
            applyData(compose(result.data || result));
            const message = result.message ? result.message : fields.action === "start_units" ? gettext("Startenheter bekreftet og lagret") : fields.action === "delete" ? gettext("Ordren er slettet") : state.playingRound ? gettext("Runden er avgjort") : fields.action === "ready" ? fields.ready ? gettext("Klar er lagret") : gettext("Klar er angret") : gettext("Ordren er lagret");
            saveStatus(waitingBattles() && !battles ? gettext("Lagret på serveren") : message);
            // Confirm on the map where the player is looking, with the order as saved.
            if (fields.action === "save") {
                const from = base(fields.order?.from), row = (state.data.orders || []).find(item => base(item.order?.from) === from && item.nation_id === state.data.nation?.id);
                flash(row?.text ? interpolate(gettext("Lagret: %(order)s"), {order: row.text}, true) : message);
            } else if (fields.action !== "ready" || result.message) flash(message);
            if (waitingBattles()) { battleList.say(result.message); if (!battles) battleList.reveal(); }
        } catch (error) {
            state.busy = false; showError(error.message); saveStatus(gettext("Ikke lagret – prøv igjen"), "error");
            renderCommand(); renderReady(); renderStartRows(); renderBattles();
            // Another window may have changed the battles: fetch them, and keep the message.
            if (battles) window.setTimeout(() => refresh({quiet: true}), 0);
        } finally {
            if (state.refreshQueued && !state.loading) { state.refreshQueued = false; refresh(); }
        }
    }
    $("play-source").addEventListener("change", event => selectSource(event.target.value, {focus: true}));
    for (const layer of [$("play-map-command"), $("play-map-hint")]) {
        layer.addEventListener("click", event => event.stopPropagation());
        layer.addEventListener("pointerdown", event => event.stopPropagation());
        // The mouse wheel still zooms the map over the buttons.
        layer.addEventListener("wheel", event => { event.preventDefault(); zoom(event.deltaY > 0 ? 1.15 : 1 / 1.15, pointAt(event.clientX, event.clientY)); }, {passive: false});
    }
    $("play-back").addEventListener("click", backOneChoice);
    $("play-cancel").addEventListener("click", cancelGuide);
    $("play-refresh").addEventListener("click", () => refresh());
    $("play-ready").addEventListener("click", () => saveAction({action: "ready", ready: !(state.data.readiness?.ready_nations || []).includes(state.data.nation.id)}));
    $("play-start-confirm").addEventListener("click", submitStartValues);
    $("play-nation-select")?.addEventListener("change", event => switchCountry(event.target.value));
    $("play-next-nation")?.addEventListener("click", () => switchCountry(nextCountry()?.id || state.data.nation.id));
    $("play-zoom-in").addEventListener("click", () => zoom(.75));
    $("play-zoom-out").addEventListener("click", () => zoom(1 / .75));
    $("play-fit").addEventListener("click", fitView);
    function openHistory(id, stage = "orders") { state.history = id; state.historyStage = stage; state.dataRevision++; state.selected = ""; state.selectedStart = ""; state.focusOrder = ""; state.guide = null; state.options = null; state.optionRevision++; setHistoryMode(); refresh(); }
    function returnLive() { state.history = ""; state.dataRevision++; state.selected = ""; $("play-result-explanation").textContent = gettext("Klikk en enhet, pil eller ordre for å se utfallet."); setHistoryMode(); refresh(); }
    $("play-history-select").addEventListener("change", event => openHistory(event.target.value));
    $("play-history-moment").addEventListener("change", event => { state.historyStage = event.target.value; state.dataRevision++; refresh(); });
    $("play-history-live").addEventListener("click", returnLive);
    $("play-result-continue").addEventListener("click", returnLive);
    document.querySelectorAll("[data-result-stage]").forEach(item => item.addEventListener("click", () => { state.historyStage = item.dataset.resultStage; state.dataRevision++; refresh(); }));
    document.querySelectorAll('form[method="post"]').forEach(form => form.addEventListener("submit", event => { if (state.history) { event.preventDefault(); showError(gettext("Historikken kan ikke endres. Gå tilbake til nåværende fase før du bruker spill- eller testkontroller.")); } }));
    svg.addEventListener("wheel", event => { event.preventDefault(); zoom(event.deltaY > 0 ? 1.15 : 1 / 1.15, pointAt(event.clientX, event.clientY)); }, {passive: false});
    svg.addEventListener("pointerdown", event => {
        if (event.button !== 0 || !state.view) return;
        state.wasDragged = false;
        state.drag = {id: event.pointerId, x: event.clientX, y: event.clientY, view: {...state.view}, matrix: svg.getScreenCTM()};
    });
    svg.addEventListener("pointermove", event => {
        const drag = state.drag;
        if (!drag || drag.id !== event.pointerId || !drag.matrix) return;
        if (Math.hypot(event.clientX - drag.x, event.clientY - drag.y) < 6 && !state.wasDragged) return;
        state.wasDragged = true; svg.classList.add("is-panning");
        if (!svg.hasPointerCapture(event.pointerId)) svg.setPointerCapture(event.pointerId);
        const inverse = drag.matrix.inverse(), start = new DOMPoint(drag.x, drag.y).matrixTransform(inverse), end = new DOMPoint(event.clientX, event.clientY).matrixTransform(inverse);
        state.view = {...drag.view, x: drag.view.x - (end.x - start.x), y: drag.view.y - (end.y - start.y)}; applyView();
    });
    function endDrag(event) {
        if (!state.drag || state.drag.id !== event.pointerId) return;
        state.drag = null; svg.classList.remove("is-panning");
        if (svg.hasPointerCapture(event.pointerId)) svg.releasePointerCapture(event.pointerId);
        if (state.wasDragged) window.setTimeout(() => { state.wasDragged = false; }, 100);
    }
    svg.addEventListener("pointerup", endDrag); svg.addEventListener("pointercancel", endDrag);
    document.addEventListener("keydown", event => {
        // Escape steps back: from a chosen action to the unit's buttons, then closes them.
        if (event.key !== "Escape" || !state.data || state.history) return;
        if (state.guide && state.guide.stage !== "build_type") { const refocus = !!document.activeElement?.closest?.("#play-map-frame"); cancelGuide(); if (refocus) focusRing(); return; }
        if ($("play-map-command").hidden && !state.selected && !state.selectedStart) return;
        const id = state.selected || state.selectedStart, refocus = ringHasFocus();
        closeRing();
        if (refocus) [...svg.querySelectorAll(".play-unit:not(.play-origin-ghost)")].find(item => item.dataset.unit === id || item.dataset.unitRegion === base(id))?.focus({preventScroll: true});
    });
    window.addEventListener("offline", () => { showError(gettext("Nettleseren er frakoblet. Nye ordre er ikke bekreftet lagret før serveren svarer.")); saveStatus(gettext("Frakoblet"), "error"); });
    window.addEventListener("online", () => refresh());
    new ResizeObserver(() => { updateUnitScale(); updateSupplyCentreScale(); positionRing(); }).observe(svg);
    window.addEventListener("beforeunload", event => { if (state.startDirty || state.startDrafts.size || state.busy || battleList.unsaved()) { event.preventDefault(); event.returnValue = ""; } });
    window.setInterval(countdown, 1000);
    window.setInterval(() => { if (!document.hidden && !state.guide && !state.startDirty) refresh({quiet: true}); }, 15000);
    // Back in the app or the tab: fetch the game at once instead of waiting
    // for the next automatic update (9 December 2026).
    let hiddenAt = 0;
    document.addEventListener("visibilitychange", () => {
        if (document.hidden) { hiddenAt = Date.now(); return; }
        if (hiddenAt && Date.now() - hiddenAt > 3000 && !state.guide && !state.startDirty) refresh({quiet: true});
    });
    window.addEventListener("pageshow", event => { if (event.persisted && !state.guide && !state.startDirty) refresh({quiet: true}); });
    refresh();
})();
