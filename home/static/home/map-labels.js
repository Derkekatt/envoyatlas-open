(() => {
    "use strict";
    // One copy per page: two copies each hid the tooltip the other showed.
    if (window.mapRegionLabels) return;
    const namespace = "http://www.w3.org/2000/svg";
    const labels = new Set();
    const markers = new Set();
    const unitMaps = new Set();
    const watchedMaps = new WeakSet(), hoverAreas = new WeakMap(), supplyAreas = new WeakMap();
    let tooltip, tooltipLabel, suppressedFocusLabel, hoverFrame = 0, pendingHover, layoutRevision = 0;
    let frame = 0;
    // Symbol sizes shared by the game, spectator and preview maps. Such a map
    // gives each symbol a natural size in map units (data-symbol-unit, -sc and
    // -label on the <svg>, from a typical province of that map), so symbols
    // grow when zooming in and shrink when zooming out, but always stay
    // between these screen sizes (CSS pixels): readable far out, and never
    // covering a whole province close up.
    const LIMITS = {unit: [16, 40], sc: [8, 18], label: [9, 20], coast: [8, 13]};
    // A shore nobody has named has only its technical ID (kyst1, kyst2 …) as its
    // name in the map data. The data keep the ID; on screen it is written as
    // words in the reader's language (27 December 2026). Own names are never changed.
    const coastText = name => {
        const number = /^kyst(\d+)$/.exec(name || "")?.[1];
        return number ? interpolate(gettext("Kyst %(number)s"), {number}, true) : name;
    };
    window.mapCoastName = coastText;
    // What a shore faces: seas, and the water inside amphibious regions (home/inner_shores.py).
    window.mapShoreSeas = (component, nameOf) => [...(component.sea_ids || []).map(nameOf),
        ...(component.water_ids || []).map((id) => interpolate(gettext("vannet i %(name)s"), {name: nameOf(id)}, true))];
    function natural(svg, kind) {
        const value = Number(svg?.dataset?.["symbol" + kind[0].toUpperCase() + kind.slice(1)]);
        return value > 0 ? value : null;
    }
    function symbolPixels(kind, size, pixelsPerUnit) {
        const [low, high] = LIMITS[kind];
        if (!(size > 0) || !(pixelsPerUnit > 0)) return null;
        return Math.max(low, Math.min(high, size * pixelsPerUnit));
    }
    // Supply centre tooltip (22 Nov 2026): the game and spectator maps put
    // this text on each mark (data-sc-tip), and hovering the mark shows it.
    function supplyTip(region) {
        const lines = [interpolate(gettext("SC · %(region)s"), {region: region?.name || ""}, true),
            region?.sc_owner_name ? interpolate(gettext("Eier: %(owner)s"), {owner: region.sc_owner_name}, true) : gettext("Nøytralt – ingen eier ennå")];
        if (region?.occupier_name) lines.push(interpolate(gettext("Besatt av %(occupier)s. Eieren skifter etter høsten hvis enheten blir stående."), {occupier: region.occupier_name}, true));
        return lines.join("\n");
    }
    // The symbol of an army (a shield) or a fleet (a sailing boat), 1 January
    // 2027, centred on 0,0 and UNIT_SPAN units across with its white rim. The
    // same shapes as home/unit_symbols.py, which draws them on the server.
    const UNIT_SPAN = 23;
    const UNIT_SHAPES = {Army: "M -7 -8 L 7 -8 L 7 1 Q 6 6 0 9 Q -6 6 -7 1 Z", Fleet: "M -9 3 L 9 3 L 5 8 L -5 8 Z M 0 -9 L 0 2 L -8 1 Z M 2 -7 L 8 1 L 2 1 Z"};
    const ARMY_MARK = "M -3 -3 L 3 3 M 3 -3 L -3 3";
    function isLight(colour) {
        const value = /^#([0-9a-f]{3}|[0-9a-f]{6})$/i.exec(colour || "")?.[1];
        if (!value) return false;
        const [red, green, blue] = (value.length === 3 ? [...value].map(digit => digit + digit) : value.match(/../g)).map(part => {
            const level = parseInt(part, 16) / 255;
            return level <= .04045 ? level / 12.92 : ((level + .055) / 1.055) ** 2.4;
        });
        return .2126 * red + .7152 * green + .0722 * blue > .45;
    }
    function unitSymbol(type, colour) {
        const kind = type === "Fleet" ? "Fleet" : "Army", symbol = document.createElementNS(namespace, "g");
        symbol.setAttribute("class", "map-unit-symbol" + (isLight(colour) ? " is-light" : ""));
        symbol.dataset.unitType = kind;
        const path = (name, d) => {
            const item = document.createElementNS(namespace, "path");
            item.setAttribute("class", name); item.setAttribute("d", d); symbol.append(item);
            return item;
        };
        path("map-unit-rim", UNIT_SHAPES[kind]);
        path("map-unit-body", UNIT_SHAPES[kind]).setAttribute("fill", colour || "#698d78");
        if (kind === "Army") path("map-unit-mark", ARMY_MARK);
        return symbol;
    }
    // Units in the lobby and the editors: a .map-unit in map coordinates with
    // the symbol inside it, here given its size on screen. (The game and the
    // spectator map do this themselves, with the same limits.) The editors
    // draw supply centres larger, without a natural size, so a unit is there
    // at least 22 pixels: beside a 16 pixel ring a smaller one was hard to see.
    function scaleUnits(svg) {
        const matrix = svg.getScreenCTM(), scale = matrix ? Math.hypot(matrix.a, matrix.b) : 0;
        if (!(scale > 0)) return;
        const pixels = Math.max(natural(svg, "sc") ? 0 : 22, symbolPixels("unit", natural(svg, "unit"), scale) ?? 22);
        const transform = `scale(${pixels / UNIT_SPAN / scale})`;
        svg.querySelectorAll(".map-unit > .map-unit-symbol").forEach(symbol => {
            if (symbol.getAttribute("transform") !== transform) symbol.setAttribute("transform", transform);
        });
        svg.querySelectorAll(".map-unit > .map-unit-name").forEach(name => {
            name.style.fontSize = 12 / scale + "px"; name.setAttribute("y", -(pixels / 2 + 5) / scale);
        });
    }
    window.mapSymbols = {LIMITS, natural, pixels: symbolPixels, supplyTip, unit: unitSymbol, UNIT_SPAN};
    // Units and supply centres of the label's own province, as screen boxes.
    // The server already keeps names off them at their natural size; this
    // also holds when the zoom makes them larger than that. The marks are
    // found once per map and frame: searching the whole map again for every
    // name took most of a second on maps with hundreds of provinces.
    let obstacleIndex = null;
    function obstacleBoxes(label) {
        const svg = label.ownerSVGElement;
        obstacleIndex ||= new Map();
        let index = obstacleIndex.get(svg);
        if (!index) {
            index = new Map();
            svg.querySelectorAll("[data-supply-for],[data-setup-sc],[data-unit-region]").forEach(item => {
                const region = item.dataset.supplyFor || item.dataset.setupSc || item.dataset.unitRegion;
                if (!index.has(region)) index.set(region, []);
                index.get(region).push(item);
            });
            obstacleIndex.set(svg, index);
        }
        return (index.get(label.dataset.regionLabel) || []).filter(item => !item.hasAttribute("hidden"))
            .map(item => item.getBoundingClientRect()).filter(box => box.width > 0 && box.height > 0);
    }
    // Width of a line of text per unit of font size, per font. A name is
    // laid out again at every zoom step; measuring its lines again each time
    // (text shaping and a forced layout per line) was the slowest part of
    // zooming a big map. SVG text grows in proportion to its font size
    // (measured in Edge: within 0.2 % from 7 to 26 screen pixels).
    const textWidths = new Map();
    function shortName(name) {
        const letters = name.match(/\p{L}/gu) || [];
        if (letters.length <= 3) return name;
        const initials = name.split(/\s+/).map(word => word.match(/\p{L}/u)?.[0] || "");
        return (initials.filter(Boolean).length >= 3 ? initials.filter(Boolean).slice(0, 4).join("") : letters.slice(0, 3).join("")) + "…";
    }
    function fullName(label) {
        if (label.dataset.labelKind === "coast" && label.hasAttribute("data-label-name") && !label.dataset.labelName.trim()) return "";
        const name = label.dataset.labelFullName || label.dataset.labelName || label.getAttribute("aria-label") || "";
        return label.dataset.labelKind === "coast" ? name.replace(/(^| \/ )(kyst\d+)$/, (_, before, code) => before + coastText(code)) : name;
    }
    function hideTooltip() {
        if (tooltip && !tooltip.hidden) tooltip.hidden = true;
        if (tooltipLabel && tooltip) {
            const descriptions = (tooltipLabel.getAttribute("aria-describedby") || "").split(/\s+/).filter(value => value && value !== tooltip.id);
            if (descriptions.length) tooltipLabel.setAttribute("aria-describedby", descriptions.join(" "));
            else tooltipLabel.removeAttribute("aria-describedby");
        }
        tooltipLabel = null;
    }
    function showTooltip(label, x, y, text = null) {
        const name = text ?? fullName(label);
        if (!name || !label.isConnected) { hideTooltip(); return; }
        if (!tooltip) {
            tooltip = document.createElement("div");
            tooltip.id = "map-label-tooltip";
            tooltip.className = "map-label-tooltip";
            tooltip.setAttribute("role", "tooltip");
            // It must never capture map clicks, order selection or drag gestures.
            tooltip.style.pointerEvents = "none";
            document.body.append(tooltip);
        }
        if (tooltipLabel !== label) hideTooltip();
        tooltipLabel = label;
        if (label.hasAttribute("data-region-label")) {
            const descriptions = new Set((label.getAttribute("aria-describedby") || "").split(/\s+/).filter(Boolean));
            descriptions.add(tooltip.id); label.setAttribute("aria-describedby", Array.from(descriptions).join(" "));
        }
        // Names are user content, including punctuation and HTML-like text:
        // only text nodes. A text with several lines gets a bold first line.
        const [first, ...rest] = String(name).split("\n");
        if (rest.length) {
            const heading = document.createElement("strong");
            heading.textContent = first;
            tooltip.replaceChildren(heading, document.createTextNode(rest.join("\n")));
        } else tooltip.textContent = name;
        tooltip.hidden = false;
        const bounds = tooltip.getBoundingClientRect();
        tooltip.style.left = Math.max(8, Math.min(x + 12, window.innerWidth - bounds.width - 8)) + "px";
        tooltip.style.top = Math.max(8, y + 12 + bounds.height <= window.innerHeight - 8 ? y + 12 : y - bounds.height - 12) + "px";
    }
    function showFocusedName(label) {
        // A pending resize/layout frame must not reopen a tooltip dismissed
        // with Escape. Only another pointer/focus interaction restores it.
        if (label === suppressedFocusLabel) return;
        if (!label.isConnected || label.hidden || !label.getClientRects().length) { hideTooltip(); return; }
        const bounds = label.getBoundingClientRect();
        showTooltip(label, bounds.left + bounds.width / 2, bounds.bottom);
    }
    function hoverSupply(svg, x, y) {
        // Marks stay pointer-transparent like the names, so a click still
        // reaches the province; the hover is found from each mark's circle.
        let cached = supplyAreas.get(svg);
        if (!cached || cached.revision !== layoutRevision || cached.areas.some(area => !area.marker.isConnected)) {
            cached = {revision: layoutRevision, areas: []};
            svg.querySelectorAll("[data-sc-tip]").forEach(marker => {
                const box = (marker.querySelector(".sc-star-halo") || marker).getBoundingClientRect();
                if (box.width > 0 && marker.dataset.scTip) cached.areas.push({marker, x: box.left + box.width / 2, y: box.top + box.height / 2, r: Math.max(6, box.width / 2) + 2});
            });
            supplyAreas.set(svg, cached);
        }
        let best = null;
        for (const area of cached.areas) {
            const distance = Math.hypot(x - area.x, y - area.y);
            if (distance <= area.r && (!best || distance < best.distance)) best = {marker: area.marker, distance};
        }
        return best?.marker || null;
    }
    function hoverName(svg, x, y) {
        const supply = hoverSupply(svg, x, y);
        if (supply) { showTooltip(supply, x, y, supply.dataset.scTip); return; }
        let cached = hoverAreas.get(svg);
        if (!cached || cached.revision !== layoutRevision) {
            // Read font rectangles once after layout/zoom, not on every mouse
            // move. No geometry decoding or neighbour calculation is involved.
            cached = {revision: layoutRevision, areas: []};
            labels.forEach(label => {
                if (label.ownerSVGElement !== svg || !label.isConnected || label.hidden || !label.getClientRects().length) return;
                const spans = Array.from(label.querySelectorAll("tspan"));
                const rectangles = (spans.length ? spans : [label]).map(item => item.getBoundingClientRect());
                cached.areas.push({label, rectangles});
            });
            hoverAreas.set(svg, cached);
        }
        const match = cached.areas.find(({rectangles}) => rectangles.some(rect =>
            x >= rect.left && x <= rect.right && y >= rect.top && y <= rect.bottom));
        if (match) showTooltip(match.label, x, y);
        else if (document.activeElement?.hasAttribute("data-region-label")) showFocusedName(document.activeElement);
        else hideTooltip();
    }
    function watchMap(svg) {
        if (!svg || watchedMaps.has(svg)) return;
        watchedMaps.add(svg);
        // Text remains pointer-transparent. Listen on the SVG underneath it so
        // region selection, box selection, SC dragging and panning keep working.
        svg.addEventListener("pointermove", event => {
            if (event.buttons || event.pointerType === "touch") { pendingHover = null; hideTooltip(); return; }
            suppressedFocusLabel = null;
            pendingHover = {svg, x: event.clientX, y: event.clientY};
            if (!hoverFrame) hoverFrame = requestAnimationFrame(() => {
                hoverFrame = 0;
                if (pendingHover) hoverName(pendingHover.svg, pendingHover.x, pendingHover.y);
                pendingHover = null;
            });
        }, {passive: true});
        const clearHover = () => { pendingHover = null; hideTooltip(); };
        svg.addEventListener("pointerdown", clearHover, {passive: true, capture: true});
        svg.addEventListener("pointerleave", clearHover, {passive: true});
        svg.addEventListener("wheel", clearHover, {passive: true});
        svg.addEventListener("focusin", event => {
            suppressedFocusLabel = null;
            if (event.target.hasAttribute("data-region-label")) showFocusedName(event.target);
        });
        svg.addEventListener("focusout", event => {
            if (event.target === suppressedFocusLabel) suppressedFocusLabel = null;
            if (event.target === tooltipLabel) hideTooltip();
        });
    }
    function wrap(name, count) {
        const words = name.split(/\s+/), lines = [""];
        const target = Math.ceil(name.length / count);
        words.forEach(word => {
            if (lines.at(-1) && lines.at(-1).length + word.length + 1 > target && lines.length < count) lines.push(word);
            else lines[lines.length - 1] = (lines.at(-1) + " " + word).trim();
        });
        return lines;
    }
    // Reads only: what a name needs, or null when it is hidden or already laid
    // out for this zoom. All names are read first and written afterwards, so
    // the browser lays out the map once per frame, not once per name.
    function prepare(label) {
        if (!label.isConnected) return null;
        // A cleared coast name has no text, title or tooltip. Falling back to
        // its old accessible name would draw the stale "region /" instead.
        if (label.dataset.labelKind === "coast" && label.hasAttribute("data-label-name") && !label.dataset.labelName.trim()) {
            if (label.childNodes.length) label.replaceChildren();
            label.removeAttribute("aria-label");
            delete label.dataset.labelLayoutKey;
            if (tooltipLabel === label) hideTooltip();
            return null;
        }
        if (label.hidden || !label.getClientRects().length) return null;
        const matrix = label.ownerSVGElement.getScreenCTM();
        const scale = matrix ? Math.hypot(matrix.a, matrix.b) : 1;
        if (!scale) return null;
        const coast = label.dataset.labelKind === "coast";
        const ownName = label.dataset.labelName || label.getAttribute("aria-label") || gettext("(Mangler navn)");
        const name = coast ? coastText(ownName) : ownName;
        const manual = label.dataset.labelManual === "true", manualSize = label.dataset.labelSizeManual === "true";
        const rotation = Number(label.dataset.labelRotation) || 0;
        const obstacles = coast ? [] : obstacleBoxes(label);
        // Positions relative to the map's own origin on screen: moving the
        // map or scrolling the page keeps every name as it is, and only a new
        // zoom or a moved unit or supply centre lays a name out again.
        const origin = new DOMPoint(0, 0).matrixTransform(matrix || undefined);
        const placed = obstacles.map(box => [box.left - origin.x, box.top - origin.y, box.width].map(Math.round).join(",")).join(";");
        const key = name + ":" + scale.toFixed(3) + ":" + placed + ":" + [manual, manualSize, rotation, label.dataset.labelSize, manual ? label.getAttribute("x") : "", manual ? label.getAttribute("y") : ""].join(":");
        if (label.dataset.labelLayoutKey === key) return null;
        const style = getComputedStyle(label);
        return {label, matrix, scale, name, manual, manualSize, coast, rotation, obstacles, key,
            font: [style.fontFamily, style.fontWeight, style.fontStyle, style.fontStretch].join("|")};
    }
    function draw({label, matrix, scale, name, manual, manualSize, coast, rotation, obstacles, key, font}) {
        const svg = label.ownerSVGElement;
        let areas;
        try { areas = JSON.parse(label.dataset.labelAreas || "[]"); } catch (_) { return; }
        // A tiny SC province may have no room for a full text rectangle. Its
        // abbreviation still needs the screen-pixel floor, rather than the
        // backend's map-unit fallback font size.
        if (!areas.length) areas = [[Number(label.getAttribute("x")), Number(label.getAttribute("y")), 0, 0]];
        const measure = document.createElementNS(namespace, "tspan");
        label.replaceChildren(measure);
        // A line is measured in the name itself the first time only.
        const lineWidth = (line, size) => {
            const cached = font + "\u0000" + line;
            if (!textWidths.has(cached)) {
                label.style.fontSize = size + "px";
                measure.textContent = line;
                textWidths.set(cached, measure.getComputedTextLength() / size);
            }
            return textWidths.get(cached) * size;
        };
        // Actual SVG font metrics. A map with a natural name size lets names
        // grow with the zoom up to 20 CSS pixels and shrink to 9; other maps
        // keep 10-15 pixels, capped at 18 map units.
        const naturalSize = natural(svg, "label");
        const [low, high] = LIMITS[coast ? "coast" : "label"];
        const minimum = (naturalSize ? low : coast ? 9 : 10) / scale;
        const maximum = Math.max(minimum, naturalSize ? Math.min(naturalSize * (coast ? .7 : 1), high / scale)
            : Math.min(coast ? 12 : 18, (coast ? 11 : 15) / scale));
        // Is a name box (map units, centred on x, y) clear of the units and
        // the supply centre on screen?
        const clear = (x, y, width, height) => {
            if (!obstacles.length) return true;
            const a = new DOMPoint(x - width / 2, y - height / 2).matrixTransform(matrix);
            const b = new DOMPoint(x + width / 2, y + height / 2).matrixTransform(matrix);
            const left = Math.min(a.x, b.x), right = Math.max(a.x, b.x), top = Math.min(a.y, b.y), bottom = Math.max(a.y, b.y);
            return obstacles.every(box => right < box.left - 2 || left > box.right + 2 || bottom < box.top - 2 || top > box.bottom + 2);
        };
        let choice;
        if (manual || manualSize || coast) {
            const size = manualSize ? Math.max(minimum, Number(label.dataset.labelSize) || minimum) : Math.min(maximum, Math.max(minimum, Number(label.dataset.labelSize) || maximum));
            choice = {area: [Number(label.getAttribute("x")), Number(label.getAttribute("y"))], size,
                lines: wrap(name, name.length > 35 ? 3 : name.length > 20 ? 2 : 1)};
        }
        for (let size = maximum; size >= minimum - .01 && !choice; size -= Math.max(1, (maximum - minimum) / 4)) {
            for (const count of [1, 2, 3]) {
                const lines = wrap(name, count);
                const width = Math.max(...lines.map(line => lineWidth(line, size))) + 2 / scale;
                const height = lines.length * size * 1.18;
                const area = areas.find(area => width <= area[2] && height <= area[3] && clear(area[0], area[1], width, height));
                if (area) { choice = {area, size, lines}; break; }
            }
        }
        let abbreviated = false;
        if (!choice) {
            const short = shortName(name);
            abbreviated = short !== name;
            // The short name prefers a spot clear of the units and supply centre.
            const width = lineWidth(short, minimum) + 2 / scale, height = minimum * 1.18;
            const clearAreas = areas.filter(area => clear(area[0], area[1], width, height));
            const area = (clearAreas.length ? clearAreas : areas).reduce((best, area) => Math.min(area[2], area[3] * 2) > Math.min(best[2], best[3] * 2) ? area : best);
            choice = {area, size: minimum, lines: [short]};
        }
        label.style.fontSize = choice.size + "px";
        label.classList.toggle("is-abbreviated", abbreviated);
        label.dataset.labelAbbreviated = String(abbreviated);
        label.dataset.labelLayoutKey = key;
        label.setAttribute("x", choice.area[0]); label.setAttribute("y", choice.area[1]);
        label.setAttribute("transform", `rotate(${rotation} ${choice.area[0]} ${choice.area[1]})`);
        label.removeAttribute("dy");
        const title = document.createElementNS(namespace, "title"); title.textContent = fullName(label) || name;
        label.replaceChildren(title);
        choice.lines.forEach((line, index) => {
            const span = document.createElementNS(namespace, "tspan");
            span.setAttribute("x", choice.area[0]); span.setAttribute("y", choice.area[1]);
            span.setAttribute("dy", (index - (choice.lines.length - 1) / 2) * choice.size * 1.18);
            span.textContent = line; label.append(span);
        });
        label.setAttribute("aria-label", fullName(label) || name);
    }
    function refresh() {
        if (frame) return;
        frame = requestAnimationFrame(() => {
            frame = 0;
            layoutRevision += 1;
            obstacleIndex = null;
            // Before the names, which keep clear of the units.
            unitMaps.forEach(svg => { if (svg.isConnected) scaleUnits(svg); else unitMaps.delete(svg); });
            const pending = [];
            labels.forEach(label => {
                if (!label.isConnected) { labels.delete(label); return; }
                const plan = prepare(label);
                if (plan) pending.push(plan);
            });
            pending.forEach(draw);
            obstacleIndex = null;
            const markerMaps = new Set();
            markers.forEach(marker => {
                if (!marker.isConnected) { markers.delete(marker); return; }
                if (window.mapSupplyCentres) { markerMaps.add(marker.ownerSVGElement); return; }
                const matrix = marker.ownerSVGElement.getScreenCTM();
                const scale = matrix ? Math.hypot(matrix.a, matrix.b) : 1;
                if (!scale) return;
                // Change only the glyph size. The marker group's translate,
                // its saved map coordinates and drag handlers stay untouched.
                const pixels = symbolPixels("sc", natural(marker.ownerSVGElement, "sc"), scale) ?? 20;
                const displayScale = String(pixels / (24 * scale));
                if (marker.dataset.scDisplayScale === displayScale) return;
                marker.querySelectorAll(".sc-star,.sc-star-halo").forEach(path => path.setAttribute("transform", "scale(" + displayScale + ")"));
                marker.dataset.scDisplayScale = displayScale;
            });
            markerMaps.forEach(svg => window.mapSupplyCentres.refresh(svg));
            if (document.activeElement?.hasAttribute("data-region-label")) showFocusedName(document.activeElement);
            else hideTooltip();
        });
    }
    function register(root = document) {
        const found = [...root.querySelectorAll("[data-region-label]")];
        if (root.matches?.("[data-region-label]")) found.push(root);
        found.forEach(label => {
            if (label.dataset.labelKind === "coast" && !label.dataset.labelFullName) {
                const regionId = label.dataset.regionLabel.split("/")[0];
                const regionLabel = Array.from(label.ownerSVGElement.querySelectorAll("[data-region-label]"))
                    .find(item => item.dataset.regionLabel === regionId);
                label.dataset.labelFullName = label.getAttribute("aria-label") ||
                    (regionLabel ? fullName(regionLabel) + " / " + label.dataset.labelName : label.dataset.labelName || "");
            }
            if (!label.hasAttribute("tabindex")) label.setAttribute("tabindex", "0");
            labels.add(label); observer.observe(label.ownerSVGElement); watchMap(label.ownerSVGElement);
        });
        const stars = [...root.querySelectorAll(".supply-marker,.setup-sc,.party-sc")];
        if (root.matches?.(".supply-marker,.setup-sc,.party-sc")) stars.push(root);
        stars.forEach(marker => { markers.add(marker); observer.observe(marker.ownerSVGElement); });
        const units = [...root.querySelectorAll(".map-unit")];
        if (root.matches?.(".map-unit")) units.push(root);
        new Set(units.map(unit => unit.ownerSVGElement)).forEach(svg => { unitMaps.add(svg); observer.observe(svg); });
        refresh();
    }
    window.mapRegionLabels = {
        refresh, register,
        setStyle(label, style = {}) {
            if (!label) return;
            if (style.position) { label.setAttribute("x", style.position.x); label.setAttribute("y", style.position.y); }
            if (style.manual !== undefined) label.dataset.labelManual = String(style.manual);
            if (style.font_size !== undefined) { label.dataset.labelSize = style.font_size || 12; label.dataset.labelSizeManual = String(style.font_size !== null); }
            if (style.rotation !== undefined) label.dataset.labelRotation = style.rotation || 0;
            delete label.dataset.labelLayoutKey; labels.add(label); refresh();
        },
        setName(label, name) {
            if (!label || !label.hasAttribute("data-region-label")) return false;
            label.dataset.labelName = name; labels.add(label); refresh(); return true;
        },
    };
    const observer = new ResizeObserver(refresh);
    register();
    new MutationObserver(mutations => {
        if (tooltipLabel && !tooltipLabel.isConnected) hideTooltip();
        mutations.forEach(mutation => {
            if (mutation.target === tooltip) return;
            if (mutation.type === "attributes") refresh();
            else mutation.addedNodes.forEach(node => {
                // A map drawn twice at once has already lost its first names.
                if (node.nodeType === Node.ELEMENT_NODE && node.isConnected &&
                    (node.matches("[data-region-label],.supply-marker,.setup-sc,.party-sc,.map-unit") || node.querySelector("[data-region-label],.supply-marker,.setup-sc,.party-sc,.map-unit"))) register(node);
            });
        });
    }).observe(document.body, {childList: true, subtree: true, attributes: true, attributeFilter: ["hidden", "viewBox"]});
    window.addEventListener("resize", refresh);
    window.addEventListener("scroll", () => { layoutRevision += 1; hideTooltip(); }, {passive: true, capture: true});
    window.addEventListener("blur", hideTooltip);
    document.addEventListener("keydown", event => {
        if (event.key !== "Escape") return;
        suppressedFocusLabel = document.activeElement?.hasAttribute("data-region-label") ? document.activeElement : null;
        pendingHover = null; hideTooltip();
        // Do not preventDefault/stopPropagation: Escape still cancels map tools.
    });
    // Browser zoom and a hidden wizard step becoming visible both trigger a
    // fresh measurement; changing selection never recalculates map topology.
    window.addEventListener("map-editor:step", refresh);
    window.addEventListener("map-editor:saved", refresh);
    document.fonts?.ready.then(refresh);
})();
