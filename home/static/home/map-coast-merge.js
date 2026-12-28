/* An explicit coast merge changes movement choices, never polygon geometry. */
(() => {
    "use strict";
    const $ = id => document.getElementById(id), api = window.mapEditorConnections;
    const layout = window.mapEditorLayout, panel = $("layout-merge-panel"), svg = $("test-map-svg");
    if (!api || !layout || !panel || !svg) return;
    let graph = JSON.parse($("connection-graph")?.textContent || "null");
    let activeRegion = api.selectedId, busy = false, proposal = null;
    const namespace = "http://www.w3.org/2000/svg";
    const overlay = document.createElementNS(namespace, "g");
    overlay.classList.add("map-decoration", "coast-merge-preview");
    overlay.dataset.coastMergePreview = "true"; overlay.setAttribute("aria-hidden", "true"); svg.append(overlay);
    const current = () => layout.region(api.selectedId);
    const storedName = (region, code) => region?.coast_names?.[code] ||
        graph?.regions?.find(item => item.id === region?.id)?.coast_names?.[code] || code;
    const shown = (value) => window.mapCoastName?.(value) ?? value;
    const name = (region, code) => shown(storedName(region, code));
    const selected = () => Array.from($("layout-merge-sources").querySelectorAll("input:checked"), input => input.dataset.mergeCoast);
    function status(message, error = false) {
        $("layout-merge-status").textContent = message;
        $("layout-merge-status").classList.toggle("save-error", error);
    }
    function invalidate() {
        proposal = null; $("layout-merge-review").hidden = true; overlay.replaceChildren();
    }
    function targets() {
        const region = current(), choices = selected(), select = $("layout-merge-target"), previous = select.value;
        select.replaceChildren(...choices.map(code => new Option(name(region, code), code)));
        if (choices.includes(previous)) select.value = previous;
        $("layout-merge-preview").disabled = busy || choices.length < 2;
        // A canal joins exactly two shores; with more choices it is unavailable.
        $("layout-merge-canal").disabled = busy || choices.length !== 2;
        if (choices.length !== 2) $("layout-merge-canal").checked = false;
    }
    function refresh() {
        const region = current(), codes = region?.coasts || [];
        $("layout-merge-toggle").hidden = layout.step !== 4 || codes.length < 2;
        $("layout-canal-toggle").hidden = layout.step !== 4 || codes.length < 2;
        if (activeRegion !== api.selectedId || codes.length < 2 || layout.step !== 4) {
            activeRegion = api.selectedId; panel.hidden = true; invalidate();
        }
    }
    function open(canal = false) {
        const region = current(); if (!region || (region.coasts || []).length < 2) return;
        $("map-layout-tools").open = true;
        invalidate(); panel.hidden = false; activeRegion = region.id;
        const chosen = $("layout-item").value.split(":")[1];
        const container = $("layout-merge-sources"); container.replaceChildren();
        for (const code of region.coasts) {
            const label = document.createElement("label"); label.className = "coast-merge-source";
            const checkbox = document.createElement("input"); checkbox.type = "checkbox"; checkbox.dataset.mergeCoast = code;
            checkbox.checked = region.coasts.length === 2 || code === chosen;
            checkbox.addEventListener("change", () => { invalidate(); targets(); });
            label.append(checkbox, document.createTextNode(name(region, code))); container.append(label);
        }
        targets(); if (selected().includes(chosen)) $("layout-merge-target").value = chosen;
        $("layout-merge-canal").checked = canal === true && selected().length === 2;
        status(canal === true ? gettext("Velg nøyaktig to kyster for kanalen, og forhåndsvis før du godtar.")
            : gettext("Velg minst to kyster, og forhåndsvis før du godtar."));
        panel.scrollIntoView({block: "nearest"});
    }
    function showPreview(plan) {
        const summary = $("layout-merge-summary"); summary.replaceChildren();
        const add = message => { const item = document.createElement("li"); item.textContent = message; summary.append(item); };
        add(interpolate(gettext("Valgte kyster: %(coasts)s."), {coasts: plan.source_coasts.map(item => shown(item.name)).join(", ")}, true));
        add(plan.collapsed
            ? interpolate(gettext("Én felles kyst uten eget navn. Flåteordrer bruker %(region)s."), {region: plan.region_name}, true)
            : interpolate(gettext("Kyster etter sammenslåing: %(coasts)s."), {coasts: plan.remaining_coasts.map(item => shown(item.name)).join(", ")}, true));
        add(gettext("En flåte kan bruke forbindelsene fra alle de sammenslåtte kystene."));
        add(interpolate(gettext("Forbindelser som oppdateres: %(count)s."), {count: plan.connections_changed}, true));
        if (plan.removed_coasts.length) add(interpolate(gettext("Kyst-ID-er som erstattes: %(coasts)s."), {coasts: plan.removed_coasts.map(shown).join(", ")}, true));
        for (const message of plan.warnings || []) add(message);
        for (const conflict of plan.conflicts || []) add(conflict.message);
        const sourceCodes = new Set(plan.source_coasts.map(item => item.id));
        const region = graph?.regions?.find(item => item.id === plan.region_id);
        overlay.replaceChildren();
        for (const component of region?.coast_components || []) {
            if (!sourceCodes.has(component.coast)) continue;
            const path = document.createElementNS(namespace, "path");
            path.setAttribute("d", component.path); path.setAttribute("fill", "none"); path.setAttribute("stroke", "#963aad");
            path.setAttribute("stroke-width", "5"); path.setAttribute("vector-effect", "non-scaling-stroke"); overlay.append(path);
        }
        if (plan.canal_path) {
            for (const kind of ["map-canal-edge", "map-canal-water"]) {
                const canal = document.createElementNS(namespace, "path");
                canal.setAttribute("d", plan.canal_path); canal.setAttribute("class", kind); overlay.append(canal);
            }
        }
        $("layout-merge-review").hidden = false; $("layout-merge-accept").disabled = !plan.can_apply;
        status(plan.can_apply ? gettext("Forhåndsvisning. Kartet endres først når du godtar sammenslåingen.")
            : gettext("Løs konfliktene før kystene kan slås sammen."), !plan.can_apply);
    }
    function setBusy(value) {
        busy = value; panel.toggleAttribute("aria-busy", value);
        panel.querySelectorAll("button,input,select").forEach(control => { control.disabled = value; });
        $("layout-merge-toggle").disabled = value;
        if (!value) { targets(); $("layout-merge-accept").disabled = !proposal?.can_apply; }
    }
    async function request(action) {
        if (busy) return;
        const regionId = api.selectedId, codes = selected(), target = $("layout-merge-target").value, reviewed = proposal;
        if (codes.length < 2 || !codes.includes(target)) return;
        if ($("map-connections")?.dataset.coastDraft === "true") {
            status(gettext("Avbryt eller godta det åpne kystforslaget før du slår sammen kyster."), true); return;
        }
        setBusy(true);
        try {
            if (!await api.prepare()) throw new Error(gettext("Lagre kartutkastet før du slår sammen kyster."));
            if (api.selectedId !== regionId) throw new Error(gettext("Regionvalget er endret. Forhåndsvis sammenslåingen på nytt."));
            const response = await fetch($("map-connections").dataset.url, {
                method: "POST", credentials: "same-origin",
                headers: {"Content-Type": "application/json", "X-CSRFToken": $("region-form").querySelector("[name=csrfmiddlewaretoken]").value},
                body: JSON.stringify({action, revision: api.revision, region_id: regionId, coasts: codes,
                    target_coast: target, canal: codes.length === 2 && $("layout-merge-canal").checked,
                    ...(action === "merge_coasts" ? {token: reviewed?.token, confirmed: true} : {})}),
            });
            const result = await response.json();
            if (!response.ok) throw new Error(result.error || gettext("Kystene kunne ikke slås sammen. Redigeringene er beholdt."));
            if (action === "preview_coast_merge") {
                if (api.selectedId !== regionId) throw new Error(gettext("Regionvalget er endret. Forhåndsvis sammenslåingen på nytt."));
                proposal = result.coast_merge; showPreview(proposal);
            }
            else {
                api.applyServerResult(result); invalidate(); panel.hidden = true;
                $("layout-status").textContent = result.coast_merge.collapsed
                    ? gettext("Kystene er slått sammen og lagret. Regionen har én kyst uten eget navn.")
                    : gettext("Kystene er slått sammen og lagret. De andre kystene er beholdt.");
                if (result.coast_merge.canal && result.coast_merge.canal_path) {
                    // Show the saved canal at once; a reload renders it from the map data.
                    const symbols = svg.querySelector('[data-layer="symbols"]') || svg;
                    const index = Math.max(0, (layout.region(regionId)?.visual?.canals || []).length - 1);
                    // Prepended in reverse, so the light water line lies on top of its edge.
                    for (const kind of ["map-canal-water", "map-canal-edge"]) {
                        const canal = document.createElementNS(namespace, "path");
                        canal.setAttribute("d", result.coast_merge.canal_path); canal.setAttribute("class", kind);
                        canal.setAttribute("aria-hidden", "true"); canal.dataset.canalFor = regionId; canal.dataset.canalIndex = String(index);
                        symbols.prepend(canal);
                    }
                    // Open the new canal's points straight away, so its route can be adjusted.
                    window.dispatchEvent(new CustomEvent("map-editor:edit-canal", {detail: {region: regionId, index}}));
                }
            }
        } catch (error) { invalidate(); status(error.message, true); }
        finally { setBusy(false); refresh(); }
    }
    $("layout-merge-toggle").addEventListener("click", () => open(false));
    $("layout-canal-toggle").addEventListener("click", () => open(true));
    $("layout-merge-canal").addEventListener("change", invalidate);
    $("layout-merge-target").addEventListener("change", invalidate);
    $("layout-merge-preview").addEventListener("click", () => request("preview_coast_merge"));
    $("layout-merge-accept").addEventListener("click", () => { if (proposal?.can_apply) request("merge_coasts"); });
    $("layout-merge-cancel").addEventListener("click", () => { invalidate(); panel.hidden = true; $("layout-status").textContent = gettext("Sammenslåingen er avbrutt. Ingen kyster er slått sammen."); });
    window.addEventListener("map-editor:selection", () => { if (!busy) refresh(); });
    window.addEventListener("map-editor:step", refresh);
    window.addEventListener("map-editor:dirty", () => { if (!busy) invalidate(); });
    function serverResult(result) {
        if (result?.graph) graph = result.graph;
        if (!busy) {
            const codes = new Set(current()?.coasts || []);
            if (selected().some(code => !codes.has(code))) panel.hidden = true;
            invalidate(); refresh();
        }
    }
    window.addEventListener("map-editor:saved", event => serverResult(event.detail?.result));
    window.addEventListener("map-editor:server-result", event => serverResult(event.detail));
    refresh();
})();
