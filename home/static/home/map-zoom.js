(() => {
    "use strict";
    // Only marked maps participate. Game, spectator and import screens keep
    // their specialised controls, and map geometry is never written here.
    const states = new WeakMap();
    const mounted = new Set();
    const pointers = new Set();
    const supplyCentreZooms = new WeakMap();
    const minZoom = 0.5;
    const maxZoom = 20;
    let nextId = 0;

    function box(value) {
        const numbers = Array.isArray(value) ? value.map(Number) : String(value || "").trim().split(/[\s,]+/).map(Number);
        return numbers.length === 4 && numbers.every(Number.isFinite) && numbers[2] > 0 && numbers[3] > 0 ? numbers : null;
    }

    // Scale the glyph inside its translated holder. The holder remains in map
    // coordinates, including while a supply centre is dragged or saved.
    function refreshSupplyCentres(svg, zoom = null) {
        if (!svg?.isConnected) return;
        const matrix = svg.getScreenCTM();
        const pixelsPerUnit = matrix ? Math.hypot(matrix.a, matrix.b) : 0;
        if (!(pixelsPerUnit > 0)) return;
        const current = box(svg.getAttribute("viewBox"));
        const full = box(svg.dataset.mapFullViewbox || svg.dataset.fullViewbox);
        if (Number.isFinite(zoom) && zoom > 0) supplyCentreZooms.set(svg, zoom);
        const level = Number(zoom ?? (full && current ? full[2] / current[2] : supplyCentreZooms.get(svg) || 1));
        // Game and preview maps carry a natural size (map units): the mark
        // then follows the zoom within the shared limits (map-labels.js).
        // Other maps keep a little growth with zoom, legible at any distance.
        const natural = window.mapSymbols?.natural(svg, "sc");
        const diameter = natural ? window.mapSymbols.pixels("sc", natural, pixelsPerUnit)
            : Math.max(12, Math.min(22, 16 * Math.sqrt(Math.max(.01, level || 1))));
        const scale = diameter / (24 * pixelsPerUnit);
        for (const glyph of svg.querySelectorAll(".sc-star,.sc-star-halo,.map-sc-art")) {
            const transform = `scale(${scale})`;
            if (glyph.getAttribute("transform") !== transform) glyph.setAttribute("transform", transform);
        }
        // Catalogue circles have their own authored radii and absolute centre
        // coordinates. Change only the rendered radius, never cx/cy.
        for (const glyph of svg.querySelectorAll(".catalog-preview-sc")) {
            glyph.setAttribute("r", String(diameter * .25 / pixelsPerUnit));
        }
    }
    window.mapSupplyCentres = {refresh: refreshSupplyCentres};

    function registerSvg(svg) {
        if (states.has(svg)) return states.get(svg);
        const initialView = box(svg.getAttribute("viewBox"));
        const full = box(svg.dataset.mapFullViewbox || svg.dataset.fullViewbox) || initialView;
        if (!full) return null;
        // Retained AJAX viewBoxes must never become the next "fit" boundary.
        if (!svg.dataset.mapFullViewbox && !svg.dataset.fullViewbox) svg.dataset.mapFullViewbox = full.join(" ");
        const aborter = new AbortController();
        const listen = (target, type, handler, options = {}) => target.addEventListener(type, handler, {...options, signal: aborter.signal});
        const previousTabindex = svg.getAttribute("tabindex");
        const previousDescription = svg.getAttribute("aria-describedby");
        let panEnabled = false;
        let drag = null;
        let suppressClick = false;
        let destroyed = false;
        let everConnected = svg.isConnected;
        let updating = false;

        const controls = document.createElement("div");
        controls.className = "map-zoom-controls";
        controls.setAttribute("role", "group");
        controls.setAttribute("aria-label", gettext("Kartzoom"));
        const buttons = {};
        function button(action, text, label) {
            const item = document.createElement("button");
            item.type = "button";
            item.dataset.mapZoomAction = action;
            item.textContent = text;
            item.setAttribute("aria-label", label || text);
            item.title = label || text;
            controls.append(item);
            buttons[action] = item;
            return item;
        }
        button("out", "−", gettext("Zoom ut (−)"));
        const percentage = document.createElement("output");
        percentage.className = "map-zoom-percentage";
        percentage.dataset.mapZoomPercentage = "";
        percentage.setAttribute("aria-label", gettext("Zoomnivå"));
        percentage.setAttribute("aria-live", "polite");
        controls.append(percentage);
        button("in", "+", gettext("Zoom inn (+)"));
        button("fit", gettext("Vis hele kartet"));
        button("pan", gettext("Flytt kartet"));
        buttons.pan.setAttribute("aria-pressed", "false");
        const help = document.createElement("span");
        help.id = `map-zoom-help-${++nextId}`;
        help.className = "map-zoom-help";
        help.textContent = gettext("Ctrl + rullehjul zoomer. Midtknapp eller «Flytt kartet» flytter kartet.");
        controls.append(help);
        const stage = svg.parentElement?.classList.contains("imported-map-stage") ? svg.parentElement : svg;
        stage.parentNode?.insertBefore(controls, stage);
        svg.setAttribute("tabindex", previousTabindex && Number(previousTabindex) >= 0 ? previousTabindex : "0");
        svg.setAttribute("aria-describedby", [previousDescription, help.id].filter(Boolean).join(" "));
        svg.classList.add("map-zoom-enabled");

        const view = () => box(svg.getAttribute("viewBox")) || full.slice();
        const zoomLevel = (current = view()) => full[2] / current[2];
        function clamp(current) {
            const width = Math.max(full[2] / maxZoom, Math.min(full[2] / minZoom, current[2]));
            const height = width * full[3] / full[2];
            const margin = 0.1;
            const x = width >= full[2] ? full[0] + (full[2] - width) / 2
                : Math.max(full[0] - width * margin, Math.min(full[0] + full[2] - width * (1 - margin), current[0]));
            const y = height >= full[3] ? full[1] + (full[3] - height) / 2
                : Math.max(full[1] - height * margin, Math.min(full[1] + full[3] - height * (1 - margin), current[1]));
            return [x, y, width, height];
        }
        function refresh() {
            if (destroyed) return;
            everConnected ||= svg.isConnected;
            const zoom = zoomLevel();
            const text = `${Math.round(zoom * 100)} %`;
            if (percentage.textContent !== text) percentage.textContent = text;
            buttons.out.disabled = zoom <= minZoom + 0.00001 || Boolean(drag);
            buttons.in.disabled = zoom >= maxZoom - 0.00001 || Boolean(drag);
            buttons.fit.disabled = Boolean(drag);
            buttons.pan.setAttribute("aria-pressed", String(panEnabled));
            svg.classList.toggle("map-zoom-pan-enabled", panEnabled);
            refreshSupplyCentres(svg, zoom);
        }
        function apply(next, constrain = true) {
            if (destroyed || updating) return;
            updating = true;
            svg.setAttribute("viewBox", (constrain ? clamp(next) : next).join(" "));
            updating = false;
            refresh();
        }
        function mapPoint(event) {
            const transform = svg.getScreenCTM();
            return transform ? new DOMPoint(event.clientX, event.clientY).matrixTransform(transform.inverse()) : null;
        }
        function zoomBy(factor, point = null) {
            if (destroyed || drag || pointers.size || !Number.isFinite(factor) || factor <= 0) return false;
            const current = view();
            const width = Math.max(full[2] / maxZoom, Math.min(full[2] / minZoom, current[2] / factor));
            const height = width * full[3] / full[2];
            const anchor = point || {x: current[0] + current[2] / 2, y: current[1] + current[3] / 2};
            apply([anchor.x - (anchor.x - current[0]) * width / current[2], anchor.y - (anchor.y - current[1]) * height / current[3], width, height]);
            return true;
        }
        function fit() {
            if (destroyed || drag || pointers.size) return false;
            apply(full.slice(), false);
            return true;
        }
        function finishPan(event, cancelled = false) {
            if (!drag || event?.pointerId !== undefined && event.pointerId !== drag.pointerId) return;
            const ended = drag;
            drag = null;
            pointers.delete(ended.pointerId);
            if (cancelled) apply(ended.original, false);
            svg.classList.remove("map-zoom-dragging");
            if (svg.hasPointerCapture(ended.pointerId)) svg.releasePointerCapture(ended.pointerId);
            // Keep this until its click or a genuinely new pointerdown. A user
            // may hold the mouse down for an arbitrary time after Escape.
            suppressClick = true;
            if (event?.cancelable) event.preventDefault();
            event?.stopImmediatePropagation();
            refresh();
        }
        function setPan(enabled) {
            if (destroyed) return;
            if (!enabled && drag) finishPan(null, true);
            panEnabled = Boolean(enabled);
            refresh();
        }
        function specialTool(event) {
            return svg.matches(".is-placing-sc,.is-placing-layout")
                || Boolean(event.target.closest?.(".supply-marker,[data-sc-marker],[data-map-zoom-ignore]"));
        }
        listen(svg, "pointerdown", event => {
            if (!drag && event.isPrimary !== false) suppressClick = false;
            const middle = event.button === 1;
            if (drag || event.isPrimary === false || !middle && !(event.button === 0 && panEnabled)
                || !middle && specialTool(event) || pointers.size > 1) return;
            const transform = svg.getScreenCTM();
            if (!transform) return;
            // Store the original inverse matrix so changing the viewBox while
            // dragging does not feed back into subsequent pointer deltas.
            const inverse = transform.inverse();
            const start = new DOMPoint(event.clientX, event.clientY).matrixTransform(inverse);
            drag = {pointerId: event.pointerId, original: view(), inverse, start};
            suppressClick = true;
            event.preventDefault();
            event.stopImmediatePropagation();
            svg.setPointerCapture(event.pointerId);
            svg.classList.add("map-zoom-dragging");
            svg.focus({preventScroll: true});
            refresh();
        }, {capture: true});
        listen(window, "pointermove", event => {
            if (!drag || event.pointerId !== drag.pointerId) return;
            const point = new DOMPoint(event.clientX, event.clientY).matrixTransform(drag.inverse);
            apply([drag.original[0] - (point.x - drag.start.x), drag.original[1] - (point.y - drag.start.y), drag.original[2], drag.original[3]]);
            event.preventDefault();
            event.stopImmediatePropagation();
        }, {capture: true, passive: false});
        listen(window, "pointerup", event => finishPan(event), {capture: true, passive: false});
        listen(window, "pointercancel", event => finishPan(event, true), {capture: true, passive: false});
        listen(svg, "lostpointercapture", event => { if (drag?.pointerId === event.pointerId) finishPan(null, true); });
        listen(window, "blur", () => finishPan(null, true));
        listen(svg, "geometry:before-update", () => finishPan(null, true));
        for (const type of ["click", "auxclick", "dblclick"]) {
            listen(svg, type, event => {
                if (event.detail && (suppressClick || panEnabled && !specialTool(event))) {
                    event.preventDefault();
                    event.stopImmediatePropagation();
                    if (type === "click") suppressClick = false;
                }
            }, {capture: true});
        }
        listen(svg, "wheel", event => {
            // Normal scrolling continues down long editor pages. Ctrl also
            // covers trackpad pinch gestures exposed by Chromium as wheel.
            if (!event.ctrlKey) return;
            event.preventDefault();
            if (drag || pointers.size || !event.deltaY) return;
            zoomBy(event.deltaY < 0 ? 1.2 : 1 / 1.2, mapPoint(event));
        }, {passive: false});
        listen(window, "keydown", event => {
            if (event.key === "Escape" && drag) {
                finishPan(null, true);
                event.preventDefault();
                event.stopImmediatePropagation();
            }
        }, {capture: true});
        listen(svg, "keydown", event => {
            if (event.altKey || event.ctrlKey || event.metaKey || event.target.closest?.("input,textarea,select,button,a,[contenteditable]")) return;
            const handled = event.key === "+" || event.key === "=" ? zoomBy(1.25)
                : event.key === "-" || event.key === "−" ? zoomBy(0.8)
                : event.key === "0" ? fit() : false;
            if (handled) { event.preventDefault(); event.stopPropagation(); }
        });
        const runControl = action => event => {
            // Some preview maps are nested inside a setup-choice label. These
            // controls must not choose a different map or submit that form.
            event.preventDefault();
            event.stopPropagation();
            action();
        };
        listen(buttons.in, "click", runControl(() => zoomBy(1.25)));
        listen(buttons.out, "click", runControl(() => zoomBy(0.8)));
        listen(buttons.fit, "click", runControl(fit));
        listen(buttons.pan, "click", runControl(() => setPan(!panEnabled)));

        const viewObserver = new MutationObserver(refresh);
        viewObserver.observe(svg, {attributes: true, attributeFilter: ["viewBox"]});
        const resizeObserver = typeof ResizeObserver === "function" ? new ResizeObserver(refresh) : null;
        resizeObserver?.observe(svg);
        const state = {
            svg, controls, zoomBy, fit, refresh, setPan,
            isPanEnabled: () => panEnabled,
            get panActive() { return panEnabled; },
            get isDragging() { return Boolean(drag); },
            get wasConnected() { return everConnected; },
            snapshot: () => ({viewBox: view().slice(), panEnabled}),
            restore(snapshot) {
                if (!snapshot || destroyed) return;
                const restored = box(snapshot.viewBox);
                if (restored) apply(restored);
                setPan(snapshot.panEnabled);
            },
            destroy() {
                if (destroyed) return;
                finishPan(null, true);
                destroyed = true;
                aborter.abort();
                viewObserver.disconnect();
                resizeObserver?.disconnect();
                controls.remove();
                svg.classList.remove("map-zoom-enabled", "map-zoom-pan-enabled", "map-zoom-dragging");
                if (previousTabindex === null) svg.removeAttribute("tabindex"); else svg.setAttribute("tabindex", previousTabindex);
                if (previousDescription === null) svg.removeAttribute("aria-describedby"); else svg.setAttribute("aria-describedby", previousDescription);
                states.delete(svg);
                mounted.delete(state);
            },
        };
        states.set(svg, state);
        mounted.add(state);
        refresh();
        return state;
    }

    function register(root = document) {
        if (root instanceof SVGSVGElement) return registerSvg(root);
        return Array.from(root.querySelectorAll?.("svg[data-map-zoom]") || [], registerSvg).filter(Boolean);
    }
    window.mapZoom = {register, get: svg => states.get(svg) || null, destroy: svg => states.get(svg)?.destroy()};
    // Track any pointer gesture, including SC placement and selection drags
    // owned by other modules. Wheel/buttons never change its coordinates.
    window.addEventListener("pointerdown", event => pointers.add(event.pointerId), true);
    for (const type of ["pointerup", "pointercancel"]) window.addEventListener(type, event => pointers.delete(event.pointerId), true);
    window.addEventListener("blur", () => pointers.clear());
    document.addEventListener("visibilitychange", () => {
        if (document.hidden) {
            pointers.clear();
            for (const state of mounted) if (state.isDragging) state.setPan(false);
        }
    });
    function initialise() {
        register(document);
        new MutationObserver(records => {
            let visibilityChanged = false;
            for (const record of records) {
                if (record.type === "attributes") {
                    if (record.attributeName === "data-map-zoom" && record.target.matches("svg[data-map-zoom]")) registerSvg(record.target);
                    else visibilityChanged = true;
                }
                for (const node of record.addedNodes || []) {
                    if (node.nodeType !== 1) continue;
                    if (node.matches?.("svg[data-map-zoom]")) registerSvg(node);
                    register(node);
                    if (node.matches?.(".supply-marker,.party-sc,.setup-sc,.sc-star,.sc-star-halo")) {
                        const svg = node.closest("svg");
                        if (svg) states.get(svg)?.refresh();
                    }
                }
            }
            for (const state of mounted) {
                if (!state.svg.isConnected && state.wasConnected) state.destroy();
                else if (visibilityChanged) state.refresh();
            }
        }).observe(document.body, {childList: true, subtree: true, attributes: true, attributeFilter: ["hidden", "open", "data-map-zoom"]});
    }
    if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", initialise, {once: true});
    else initialise();
})();
