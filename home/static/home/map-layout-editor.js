(() => {
    "use strict";
    const panel = document.getElementById("map-layout-tools"), svg = document.getElementById("test-map-svg");
    const api = window.mapEditorLayout;
    if (!panel || !svg || !api) return;
    const $ = id => document.getElementById(id), ns = "http://www.w3.org/2000/svg";
    const coasts = JSON.parse($("map-layout-coasts")?.textContent || "{}"), anchors = JSON.parse($("map-layout-anchors")?.textContent || "{}");
    let graph = JSON.parse($("connection-graph")?.textContent || "null"), preparing = false;
    let placing = false;
    const markerLayer = document.createElementNS(ns, "g"); markerLayer.classList.add("map-decoration"); svg.append(markerLayer);
    const current = () => api.region(api.selectedId);
    const coastName = (region, code) => region.coast_names?.[code] ?? coasts[region.id]?.[code]?.name ?? code;
    // What is shown; coastName stays the stored value, which is what gets saved.
    const shownCoast = (region, code) => window.mapCoastName?.(coastName(region, code)) ?? coastName(region, code);
    function target() {
        const [kind, code] = $("layout-item").value.split(":");
        return {kind, code, visual: current()?.visual || {}};
    }
    function labelElement(kind, code) {
        return Array.from(svg.querySelectorAll(kind === "label" ? "[data-label-for]" : "[data-coast-label]"))
            .find(item => (kind === "label" ? item.dataset.labelFor : item.dataset.coastLabel) === api.selectedId + (code ? "/" + code : ""));
    }
    function styleFor(info) {
        return info.kind === "label" ? {position: info.visual.label_position ? {x: info.visual.label_position[0], y: info.visual.label_position[1]} : null,
            font_size: info.visual.label_font_size, rotation: info.visual.label_rotation || 0}
            : info.visual.coast_label_styles?.[info.code] || {};
    }
    function cancel() { placing = false; $("layout-cancel").hidden = true; svg.classList.remove("is-placing-layout"); }
    function refreshOptions() {
        cancel(); const region = current(); if (!region) return;
        const select = $("layout-item"), previous = select.value;
        select.replaceChildren(new Option(gettext("Regionnavn"), "label"));
        if (region.terrain !== "blocked") select.add(new Option(region.terrain === "sea" ? gettext("Enhet i sjø") : gettext("Hær"), "unit"));
        if (region.terrain === "coast" && !(region.coasts || []).length) select.add(new Option(gettext("Flåte ved kyst"), "fleet"));
        for (const code of region.terrain === "blocked" ? [] : region.coasts || []) {
            const name = shownCoast(region, code);
            select.add(new Option(region.coasts.length > 1 ? gettext("Flåte · ") + name : gettext("Flåte ved kyst"), "coast:" + code));
            if (region.coasts.length > 1) select.add(new Option(gettext("Kystnavn · ") + name, "coastlabel:" + code));
        }
        const canals = region.visual?.canals || [];
        canals.forEach((_, index) => select.add(new Option(canals.length > 1
            ? interpolate(gettext("Kanal %(number)s"), {number: index + 1}, true) : gettext("Kanal"), "canal:" + index)));
        if (Array.from(select.options).some(option => option.value === previous)) select.value = previous;
        $("layout-edit-coasts").hidden = region.terrain !== "coast" && !(region.coasts || []).length;
        const conflicts = (graph?.conflicts || []).filter(item => item.region_id === region.id);
        $("layout-coast-note").textContent = conflicts.length ? conflicts.map(item => item.message).join(" ") : "";
        refreshStyle(); drawMarkers();
    }
    function refreshStyle() {
        const info = target(), style = styleFor(info), name = ["label", "coastlabel"].includes(info.kind);
        const namedCoast = ["coast", "coastlabel"].includes(info.kind) && !!info.code && current()?.coasts?.length > 1;
        $("layout-coast-name-field").hidden = !namedCoast;
        $("layout-coast-name").disabled = !namedCoast;
        $("layout-coast-name").value = namedCoast ? shownCoast(current(), info.code) : "";
        $("layout-name-style").hidden = !name;
        $("layout-font-size").value = style.font_size ?? ""; $("layout-rotation").value = style.rotation || 0;
        // A canal is moved with its own points, not with one map click.
        const canalItem = info.kind === "canal";
        $("layout-canal-tools").hidden = !canalItem;
        $("layout-place").hidden = canalItem; $("layout-reset").hidden = canalItem;
    }
    function drawMarkers() {
        drawCanal();
        markerLayer.replaceChildren(); if (!panel.open || api.step !== 4 || !current()) return;
        const region = current(), visual = region.visual || {}, base = anchors[region.id];
        if (region.terrain === "blocked") return;
        // The unit as it will stand on the map, in the red of a mark that can be moved.
        const items = [{type: region.terrain === "sea" ? "Fleet" : "Army", location: region.id, kind: "unit", position: visual.unit_position || base}, {type: "Fleet", location: region.id, kind: "fleet", position: visual.fleet_position || (base && {x: base.fleet_x, y: base.fleet_y})}];
        if (region.terrain === "sea" || region.terrain === "land") items.splice(1, 1);
        if (region.coasts?.length) { items.splice(1, 1); for (const code of region.coasts) items.push({type: "Fleet", name: region.coasts.length > 1 ? shownCoast(region, code) : "", location: region.id + "/" + code, kind: "coast", position: visual.coast_positions?.[code] || anchors[region.id + "/" + code]}); }
        for (const item of items) {
            if (!item.position) continue;
            const group = document.createElementNS(ns, "g"); group.setAttribute("transform", `translate(${item.position.x} ${item.position.y})`);
            group.setAttribute("class", "map-unit"); group.dataset.unitRegion = region.id;
            group.dataset.layoutLocation = item.location; group.dataset.layoutKind = item.kind;
            group.append(window.mapSymbols.unit(item.type, "#9e2d26"));
            if (item.name) { const text = document.createElementNS(ns, "text"); text.setAttribute("class", "map-unit-name"); text.textContent = item.name; group.append(text); }
            markerLayer.append(group);
        }
    }
    // Canal routes. The blue line is scenery; the merged coast stays the
    // movement rule. Points change only in this page until «Lagre utkast».
    const canalLayer = document.createElementNS(ns, "g"); canalLayer.classList.add("canal-edit-layer"); svg.append(canalLayer);
    const fullView = (svg.dataset.mapFullViewbox || svg.getAttribute("viewBox") || "0 0 0 0").split(/[\s,]+/).map(Number);
    // Same margin as the server check: the ends may reach a little into the water.
    const canalTolerance = Math.max(4, .012 * Math.max(fullView[2] || 0, fullView[3] || 0));
    const canalLimit = 40;
    let canal = null, canalDrag = null;
    function canalPoints(item) {
        if (Array.isArray(item?.points)) return item.points.map(([x, y]) => ({x: Number(x), y: Number(y)}));
        const values = String(item?.path || "").match(/[-+]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][-+]?\d+)?/g) || [];
        const points = [];
        for (let index = 0; index + 1 < values.length; index += 2) points.push({x: Number(values[index]), y: Number(values[index + 1])});
        return points;
    }
    const canalPath = points => "M " + points.map(point => `${point.x.toFixed(2)} ${point.y.toFixed(2)}`).join(" L ");
    const roundPoint = point => ({x: Math.round(point.x * 100) / 100, y: Math.round(point.y * 100) / 100});
    function canalState() {
        const info = target(), region = current();
        if (info.kind !== "canal" || !region || !panel.open || api.step !== 4) return null;
        const index = Number(info.code), item = (region.visual?.canals || [])[index];
        if (!item) return null;
        if (!canal || canal.region !== region.id || canal.index !== index) {
            canal = {region: region.id, index, points: canalPoints(item), selected: null, history: [], checked: "", invalid: new Set()};
        }
        return canal;
    }
    function regionShape(id) { return Array.from(svg.querySelectorAll("[data-region-id]")).find(item => item.dataset.regionId === id); }
    function nearRegion(shape, point) {
        if (shape.isPointInFill(new DOMPoint(point.x, point.y))) return true;
        // Stricter than the server: whatever passes here also passes there.
        for (const radius of [canalTolerance * .4, canalTolerance * .8]) for (let step = 0; step < 8; step++) {
            const angle = step * Math.PI / 4;
            if (shape.isPointInFill(new DOMPoint(point.x + Math.cos(angle) * radius, point.y + Math.sin(angle) * radius))) return true;
        }
        return false;
    }
    function checkCanal(state) {
        const path = canalPath(state.points), shape = regionShape(state.region);
        if (state.checked === path || !shape) return;
        state.checked = path; state.invalid = new Set();
        for (let index = 1; index < state.points.length; index++) {
            const a = state.points[index - 1], b = state.points[index];
            const count = Math.max(1, Math.ceil(Math.hypot(b.x - a.x, b.y - a.y) / (canalTolerance * .3)));
            for (let step = 0; step <= count; step++) {
                if (!nearRegion(shape, {x: a.x + (b.x - a.x) * step / count, y: a.y + (b.y - a.y) * step / count})) { state.invalid.add(index); break; }
            }
        }
    }
    function paintCanalPaths(state) {
        const path = canalPath(state.points);
        for (const element of svg.querySelectorAll("[data-canal-for]")) {
            if (element.dataset.canalFor === state.region && Number(element.dataset.canalIndex) === state.index) element.setAttribute("d", path);
        }
        canalLayer.querySelector(".canal-edit-hit")?.setAttribute("d", path);
    }
    function drawCanal() {
        const state = canalState(), focused = document.activeElement?.dataset?.canalPoint;
        canalLayer.replaceChildren();
        if (!state) { canal = null; return; }
        checkCanal(state); paintCanalPaths(state);
        const last = state.points.length - 1, radius = 7 / (svg.getScreenCTM()?.a || 1);
        const hit = document.createElementNS(ns, "path");
        hit.setAttribute("d", canalPath(state.points)); hit.setAttribute("class", "canal-edit-hit"); hit.dataset.mapZoomIgnore = "true";
        canalLayer.append(hit);
        for (const index of state.invalid) {
            const bad = document.createElementNS(ns, "path"); bad.setAttribute("class", "canal-edit-invalid");
            bad.setAttribute("d", canalPath([state.points[index - 1], state.points[index]])); canalLayer.append(bad);
        }
        state.points.forEach((point, index) => {
            const handle = document.createElementNS(ns, "circle");
            handle.setAttribute("cx", point.x); handle.setAttribute("cy", point.y); handle.setAttribute("r", radius);
            handle.setAttribute("class", "canal-edit-point" + (index === 0 || index === last ? " is-end" : "") + (index === state.selected ? " is-selected" : ""));
            handle.dataset.canalPoint = String(index); handle.dataset.mapZoomIgnore = "true";
            handle.setAttribute("tabindex", "0"); handle.setAttribute("role", "button");
            handle.setAttribute("aria-label", interpolate(index === 0 || index === last ? gettext("Kanalens ende, punkt %(number)s av %(count)s") : gettext("Knekkpunkt %(number)s av %(count)s"), {number: index + 1, count: last + 1}, true));
            canalLayer.append(handle);
        });
        if (focused !== undefined) canalLayer.querySelector(`[data-canal-point="${focused}"]`)?.focus({preventScroll: true});
        $("layout-canal-warning").hidden = !state.invalid.size;
        canalButtons(state);
    }
    function canalButtons(state) {
        const last = state.points.length - 1;
        $("layout-canal-remove").disabled = !(state.selected > 0 && state.selected < last);
        $("layout-canal-undo").disabled = !state.history.length;
        $("layout-canal-add").disabled = state.points.length >= canalLimit;
        $("layout-canal-straight").disabled = state.points.length === 2;
    }
    function selectCanalPoint(state, index) {
        // Marks the chosen point without redrawing, so a click never loses its target.
        state.selected = index;
        for (const handle of canalLayer.querySelectorAll("[data-canal-point]")) handle.classList.toggle("is-selected", Number(handle.dataset.canalPoint) === index);
        canalButtons(state);
    }
    function rememberCanal(state) { state.history.push(state.points.map(point => ({...point}))); if (state.history.length > 50) state.history.shift(); }
    function commitCanal(state, message) {
        const region = current(); if (!region || region.id !== state.region) return;
        const items = (region.visual?.canals || []).map((item, index) =>
            ({points: (index === state.index ? state.points : canalPoints(item)).map(point => [point.x, point.y])}));
        savePatch({canals: items}, message);
    }
    function canalSvgPoint(event) {
        const matrix = svg.getScreenCTM();
        return matrix ? new DOMPoint(event.clientX, event.clientY).matrixTransform(matrix.inverse()) : null;
    }
    function removeCanalPoint(state, index) {
        if (!(index > 0 && index < state.points.length - 1)) return;
        rememberCanal(state); state.points.splice(index, 1); state.selected = null;
        commitCanal(state, gettext("Knekkpunktet er fjernet."));
    }
    canalLayer.addEventListener("pointerdown", event => {
        const state = canal, handle = event.target.closest?.("[data-canal-point]");
        if (!state || !handle || event.button !== 0 || canalDrag) return;
        event.preventDefault(); event.stopPropagation();
        const index = Number(handle.dataset.canalPoint);
        canalDrag = {pointer: event.pointerId, index, handle, before: state.points.map(point => ({...point})), moved: false};
        selectCanalPoint(state, index);
        handle.setPointerCapture(event.pointerId);
    });
    canalLayer.addEventListener("pointermove", event => {
        if (!canalDrag || event.pointerId !== canalDrag.pointer || !canal) return;
        event.preventDefault(); event.stopPropagation();
        const point = canalSvgPoint(event); if (!point) return;
        canal.points[canalDrag.index] = roundPoint(point); canalDrag.moved = true;
        canalDrag.handle.setAttribute("cx", canal.points[canalDrag.index].x); canalDrag.handle.setAttribute("cy", canal.points[canalDrag.index].y);
        paintCanalPaths(canal);
        for (const bad of canalLayer.querySelectorAll(".canal-edit-invalid")) bad.remove();
    });
    function finishCanalDrag(event) {
        if (!canalDrag || event.pointerId !== canalDrag.pointer) return;
        const drag = canalDrag; canalDrag = null;
        if (drag.handle.hasPointerCapture(event.pointerId)) drag.handle.releasePointerCapture(event.pointerId);
        if (!canal) return;
        if (drag.moved && event.type !== "pointercancel") {
            canal.history.push(drag.before); if (canal.history.length > 50) canal.history.shift();
            commitCanal(canal, gettext("Kanalpunktet er flyttet."));
        } else if (drag.moved) {
            canal.points = drag.before; drawCanal();
        }
    }
    canalLayer.addEventListener("pointerup", finishCanalDrag);
    canalLayer.addEventListener("pointercancel", finishCanalDrag);
    canalLayer.addEventListener("click", event => {
        const state = canal; if (!state) return;
        event.preventDefault(); event.stopPropagation();
        if (!event.target.classList?.contains("canal-edit-hit") || state.points.length >= canalLimit) return;
        const point = canalSvgPoint(event); if (!point) return;
        // Insert into the nearest segment, exactly where the author clicked.
        let best = 1, distance = Infinity;
        for (let index = 1; index < state.points.length; index++) {
            const a = state.points[index - 1], b = state.points[index], dx = b.x - a.x, dy = b.y - a.y;
            const t = Math.max(0, Math.min(1, ((point.x - a.x) * dx + (point.y - a.y) * dy) / ((dx * dx + dy * dy) || 1)));
            const gap = Math.hypot(a.x + dx * t - point.x, a.y + dy * t - point.y);
            if (gap < distance) { distance = gap; best = index; }
        }
        rememberCanal(state); state.points.splice(best, 0, roundPoint(point)); state.selected = best;
        commitCanal(state, gettext("Knekkpunktet er lagt til. Dra det dit kanalen skal gå."));
    });
    canalLayer.addEventListener("dblclick", event => {
        const handle = event.target.closest?.("[data-canal-point]"); if (!canal || !handle) return;
        event.preventDefault(); event.stopPropagation();
        removeCanalPoint(canal, Number(handle.dataset.canalPoint));
    });
    canalLayer.addEventListener("keydown", event => {
        const handle = event.target.closest?.("[data-canal-point]"), state = canal; if (!state || !handle) return;
        const index = Number(handle.dataset.canalPoint), size = event.shiftKey ? 10 : 1;
        const steps = {ArrowLeft: [-size, 0], ArrowRight: [size, 0], ArrowUp: [0, -size], ArrowDown: [0, size]};
        if (steps[event.key]) {
            event.preventDefault(); event.stopPropagation();
            rememberCanal(state); state.selected = index;
            state.points[index] = roundPoint({x: state.points[index].x + steps[event.key][0], y: state.points[index].y + steps[event.key][1]});
            commitCanal(state, gettext("Kanalpunktet er flyttet."));
        } else if (event.key === "Delete" || event.key === "Backspace") {
            event.preventDefault(); event.stopPropagation(); removeCanalPoint(state, index);
        } else if (event.key === "Enter" || event.key === " ") {
            event.preventDefault(); selectCanalPoint(state, index);
        }
    });
    $("layout-canal-add").addEventListener("click", () => {
        const state = canalState(); if (!state || state.points.length >= canalLimit) return;
        const last = state.points.length - 1;
        let after = state.selected !== null ? Math.min(state.selected, last - 1) : 0;
        if (state.selected === null) for (let index = 1; index < last; index++) {
            const length = (a, b) => Math.hypot(b.x - a.x, b.y - a.y);
            if (length(state.points[index], state.points[index + 1]) > length(state.points[after], state.points[after + 1])) after = index;
        }
        const a = state.points[after], b = state.points[after + 1];
        rememberCanal(state); state.points.splice(after + 1, 0, roundPoint({x: (a.x + b.x) / 2, y: (a.y + b.y) / 2})); state.selected = after + 1;
        commitCanal(state, gettext("Knekkpunktet er lagt til. Dra det dit kanalen skal gå."));
    });
    $("layout-canal-remove").addEventListener("click", () => { const state = canalState(); if (state) removeCanalPoint(state, state.selected); });
    $("layout-canal-straight").addEventListener("click", () => {
        const state = canalState(); if (!state || state.points.length === 2) return;
        rememberCanal(state); state.points = [state.points[0], state.points.at(-1)]; state.selected = null;
        commitCanal(state, gettext("Kanalen går nå i en rett linje mellom endene."));
    });
    $("layout-canal-undo").addEventListener("click", () => {
        const state = canalState(); if (!state?.history.length) return;
        state.points = state.history.pop(); state.selected = null;
        commitCanal(state, gettext("Den siste endringen av kanalen er angret."));
    });
    $("layout-canal-auto").addEventListener("click", async () => {
        const state = canalState(), connections = window.mapEditorConnections; if (!state || !connections) return;
        const button = $("layout-canal-auto"); button.disabled = true;
        $("layout-status").textContent = gettext("Finner en rute over regionens land …");
        try {
            const response = await fetch($("map-connections").dataset.url, {
                method: "POST", credentials: "same-origin",
                headers: {"Content-Type": "application/json", "X-CSRFToken": $("region-form").querySelector("[name=csrfmiddlewaretoken]").value},
                body: JSON.stringify({action: "canal_route", revision: connections.revision, region_id: state.region,
                    points: [state.points[0], state.points.at(-1)].map(point => [point.x, point.y])}),
            });
            const result = await response.json().catch(() => ({}));
            if (!response.ok || !Array.isArray(result.canal_route?.points)) throw new Error(result.error || gettext("Fant ingen automatisk rute. Kanalen er ikke endret."));
            if (canal !== state) return;
            rememberCanal(state); state.points = result.canal_route.points.map(([x, y]) => ({x, y})); state.selected = null;
            commitCanal(state, gettext("Kanalen følger nå den korteste ruten over regionens land mellom endene."));
        } catch (error) { $("layout-status").textContent = error.message; }
        finally { button.disabled = false; }
    });
    // Handles keep the same size on screen when the map is zoomed.
    new MutationObserver(() => { if (canal && !canalDrag) drawCanal(); }).observe(svg, {attributes: true, attributeFilter: ["viewBox"]});
    window.addEventListener("map-editor:edit-canal", event => {
        const option = Array.from($("layout-item").options).find(item => item.value === "canal:" + event.detail?.index);
        if (!option || api.selectedId !== event.detail?.region) return;
        panel.open = true; $("layout-item").value = option.value; cancel(); refreshStyle(); drawMarkers();
        $("layout-status").textContent = gettext("Kanalen er lagret. Dra punktene på kartet hvis du vil endre ruten.");
    });
    function savePatch(patch, message) { if (api.patch(api.selectedId, patch)) { $("layout-status").textContent = message + gettext(" Ikke lagret ennå."); drawMarkers(); } }
    function paintStyle(info, style) {
        window.mapRegionLabels?.setStyle(labelElement(info.kind, info.code), {position: style.position,
            manual: !!style.position, font_size: style.font_size ?? null, rotation: style.rotation || 0});
    }
    $("layout-coast-name").addEventListener("input", event => {
        const info = target(), region = current();
        if (!region || !["coast", "coastlabel"].includes(info.kind) || !info.code) return;
        const names = Object.fromEntries((region.coasts || []).map(code => [code, coastName(region, code)]));
        names[info.code] = event.target.value;
        savePatch({coast_names: names}, gettext("Kystnavnet er endret."));
        for (const code of region.coasts || []) for (const kind of ["coast", "coastlabel"]) {
            const option = Array.from($("layout-item").options).find(item => item.value === kind + ":" + code);
            if (option) option.textContent = (kind === "coast" ? gettext("Flåte · ") : gettext("Kystnavn · ")) + shownCoast(region, code);
        }
        syncCoastLabels();
    });
    $("layout-place").addEventListener("click", () => { placing = true; $("layout-cancel").hidden = false; svg.classList.add("is-placing-layout"); $("layout-status").textContent = gettext("Klikk inne i den valgte regionen. For flåtekyst må du velge riktig landdel."); });
    $("layout-cancel").addEventListener("click", () => { cancel(); $("layout-status").textContent = gettext("Plasseringen er avbrutt."); });
    $("layout-edit-coasts").addEventListener("click", () => {
        cancel(); const connections = $("map-connections");
        connections.open = true; $("connection-coast-section").open = true;
        connections.scrollIntoView({block: "start", behavior: "smooth"});
    });
    svg.addEventListener("click", event => {
        if (!placing || api.step !== 4) return;
        event.preventDefault(); event.stopImmediatePropagation();
        const matrix = svg.getScreenCTM(); if (!matrix) return;
        const point = new DOMPoint(event.clientX, event.clientY).matrixTransform(matrix.inverse());
        const path = Array.from(svg.querySelectorAll("[data-region-id]")).find(item => item.dataset.regionId === api.selectedId);
        if (!path?.isPointInFill(point)) { $("layout-status").textContent = gettext("Velg et punkt inne i den valgte regionen, utenfor hull og sjø."); return; }
        const position = {x: Math.round(point.x * 100) / 100, y: Math.round(point.y * 100) / 100}, info = target();
        if (info.kind === "label") { savePatch({label_position: [position.x, position.y]}, gettext("Regionnavnet er flyttet.")); paintStyle(info, {...styleFor(info), position}); }
        else if (info.kind === "coastlabel") { const styles = {...info.visual.coast_label_styles, [info.code]: {...styleFor(info), position}}; savePatch({coast_label_styles: styles}, gettext("Kystnavnet er flyttet.")); paintStyle(info, styles[info.code]); }
        else if (info.kind === "coast") savePatch({coast_positions: {...info.visual.coast_positions, [info.code]: position}}, gettext("Flåtens kystmerke er flyttet. Riktig kystdel kontrolleres ved lagring."));
        else savePatch({[info.kind === "fleet" ? "fleet_position" : "unit_position"]: position}, gettext("Enhetsmerket er flyttet."));
        cancel();
    }, true);
    for (const id of ["layout-font-size", "layout-rotation"]) $(id).addEventListener("change", () => {
        const info = target(), size = $("layout-font-size").value === "" ? null : Number($("layout-font-size").value), rotation = Number($("layout-rotation").value);
        if (size !== null && (size < 6 || size > 60) || rotation < -45 || rotation > 45) { $("layout-status").textContent = gettext("Bruk størrelse 6–60 og rotasjon −45° til 45°."); return; }
        if (info.kind === "label") savePatch({label_font_size: size, label_rotation: rotation}, gettext("Navnets utseende er endret."));
        else if (info.kind === "coastlabel") { const style = {...styleFor(info), rotation}; if (size === null) delete style.font_size; else style.font_size = size; savePatch({coast_label_styles: {...info.visual.coast_label_styles, [info.code]: style}}, gettext("Kystnavnets utseende er endret.")); }
        paintStyle(info, {...styleFor(info), font_size: size, rotation});
    });
    $("layout-reset").addEventListener("click", () => {
        const info = target();
        if (info.kind === "label") { savePatch({label_position: null, label_font_size: null, label_rotation: null}, gettext("Regionnavnet bruker automatikk igjen.")); paintStyle(info, {}); }
        else if (info.kind === "coastlabel") { const styles = {...info.visual.coast_label_styles}; delete styles[info.code]; savePatch({coast_label_styles: styles}, gettext("Kystnavnet bruker automatikk igjen.")); paintStyle(info, {}); }
        else if (info.kind === "coast") { const positions = {...info.visual.coast_positions}; delete positions[info.code]; savePatch({coast_positions: positions}, gettext("Kystmerket bruker automatikk igjen.")); }
        else savePatch({[info.kind === "fleet" ? "fleet_position" : "unit_position"]: null}, gettext("Enhetsmerket bruker automatikk igjen."));
        refreshStyle(); drawMarkers();
    });
    $("layout-item").addEventListener("change", () => { cancel(); refreshStyle(); drawCanal(); }); panel.addEventListener("toggle", drawMarkers);
    window.addEventListener("map-editor:selection", refreshOptions); window.addEventListener("map-editor:step", () => { cancel(); drawMarkers(); });
    function syncCoastLabels() {
        const expected = new Set(), layer = svg.querySelector('[data-layer="symbols"]') || svg;
        for (const [base, items] of Object.entries(coasts)) for (const [code, item] of Object.entries(items)) {
            const region = api.region(base); if (!region || (region.coasts || []).length < 2 || item.show_label === false) continue;
            const id = base + "/" + code, name = coastName(region, code);
            // Clearing an unsaved name must not leave a "region /" label.
            // The server still validates names before saving separate coasts.
            if (!String(name ?? "").trim()) continue;
            expected.add(id);
            let label = Array.from(svg.querySelectorAll("[data-coast-label]")).find(element => element.dataset.coastLabel === id);
            if (!label) {
                label = document.createElementNS(ns, "text");
                label.setAttribute("class", "imported-region-label adaptive-region-label map-coast-label");
                label.dataset.regionLabel = id; label.dataset.coastLabel = id; label.dataset.labelKind = "coast";
                label.dataset.labelAreas = "[]"; label.setAttribute("tabindex", "0");
                layer.append(label);
            }
            label.dataset.labelFullName = (region.name || base) + " / " + name;
            label.dataset.labelName = name; label.dataset.labelSize = String(item.label_font_size || 10);
            label.dataset.labelSizeManual = String(!!item.label_size_manual);
            label.setAttribute("aria-label", label.dataset.labelFullName);
            label.toggleAttribute("hidden", $("show-map-labels")?.checked === false);
            window.mapRegionLabels?.setStyle(label, {position: {x: item.label_x, y: item.label_y}, manual: true, rotation: item.label_rotation || 0});
        }
        for (const label of svg.querySelectorAll("[data-coast-label]")) if (!expected.has(label.dataset.coastLabel)) label.remove();
    }
    function applyLayoutResult(result) {
        if (result?.graph) graph = result.graph;
        if (!result?.visual_layout) { refreshOptions(); return; }
        Object.assign(coasts, result.coast_display || {}); Object.assign(anchors, result.unit_anchors || {});
        for (const item of result.visual_layout) {
            const label = Array.from(svg.querySelectorAll("[data-label-for]")).find(element => element.dataset.labelFor === item.id);
            if (!label) continue;
            label.dataset.labelAreas = item.label_areas;
            window.mapRegionLabels?.setStyle(label, {position: {x: item.label_x, y: item.label_y}, manual: item.label_manual,
                font_size: item.label_size_manual ? item.label_font_size : null, rotation: item.label_rotation});
        }
        syncCoastLabels(); refreshOptions();
        $("layout-status").textContent = gettext("Plasseringer og navn er lagret.");
    }
    window.addEventListener("map-editor:saved", event => applyLayoutResult(event.detail?.result));
    window.addEventListener("map-editor:server-result", event => applyLayoutResult(event.detail));
    async function prepareOldDraft() {
        if (api.step !== 4 || api.coastsReady || preparing) return;
        preparing = true; $("layout-place").disabled = true;
        $("layout-status").textContent = gettext("Klargjør flåtekyster og plasseringer …");
        try {
            if (!await api.prepareCoasts()) {
                $("layout-status").textContent = gettext("Kystene kunne ikke klargjøres. Kontroller lagringsmeldingen og prøv «Lagre utkast» igjen.");
            } else $("layout-status").textContent = gettext("Automatisk plassering brukes til du velger en egen.");
        } finally { preparing = false; $("layout-place").disabled = false; }
    }
    syncCoastLabels();
    refreshOptions();
    prepareOldDraft();
})();
