(() => {
    "use strict";
    const dataElement = document.getElementById("map-data");
    const svg = document.getElementById("test-map-svg");
    const form = document.getElementById("region-form");
    if (!dataElement || !svg || !form || svg.dataset.editorConnected) return;
    svg.dataset.editorConnected = "true";

    const mapData = JSON.parse(dataElement.textContent);
    const regions = new Map(mapData.regions.map((region) => [region.id, region]));
    const field = (id) => document.getElementById(id);
    const wizard = field("editor-wizard");
    const wizardState = JSON.parse(field("wizard-state")?.textContent || "{}");
    const importReady = wizard?.dataset.importReady === "true";
    let currentStep = Math.max(1, Math.min(6, Number(wizardState.step || wizard?.dataset.step) || 1));
    if (!importReady) currentStep = 1;
    let revision = Number(mapData.version) || 1;
    let busy = false;
    let stateDirty = false;
    let overviewDirty = true;
    let fileUploadSubmitted = false;
    const dirty = new Map();
    const saveStatus = field("wizard-save-status");
    // On the PC the draft saves by itself after this many seconds without an edit (16 December 2026).
    const autosaveSeconds = Math.max(0, Number(wizard?.dataset.autosaveSeconds) || 0);
    let autosaveTimer = 0;
    let autosaveHeld = false;
    let pointerHeld = false;
    // Painting (16 December 2026): one tool paints terrain (step 3) or SC (step 5)
    // on every region the pointer crosses. lastStroke keeps one stroke for undo.
    const paintTools = document.getElementById("paint-tools");
    const paintUndo = document.getElementById("paint-undo");
    const paintStatus = document.getElementById("paint-status");
    const paintSteps = {land: 3, sea: 3, blocked: 3, sc_on: 5, sc_off: 5};
    let paintTool = "";
    let painting = null;
    let paintClickGuard = false;
    let lastStroke = null;
    const regionId = field("region-id");
    const nameInput = field("region-name");
    const kindInput = field("region-kind");
    const coastInput = field("coast-override");
    const centerInput = field("region-supply-center");
    const positionX = field("sc-position-x");
    const positionY = field("sc-position-y");
    const resetPosition = field("reset-sc-position");
    const positionStatus = field("sc-position-status");
    let placingSC = false;
    const shapes = new Map(Array.from(svg.querySelectorAll("[data-region-id]"), (shape) => [shape.dataset.regionId, shape]));
    const markers = new Map(Array.from(svg.querySelectorAll("[data-supply-for]"), (marker) => [marker.dataset.supplyFor, marker]));
    const pendingDefaults = new Map();
    const namespace = "http://www.w3.org/2000/svg";
    // The pattern marks a real region; it never fills missing geometry.
    const blockedDefs = svg.querySelector("defs") || svg.insertBefore(document.createElementNS(namespace, "defs"), svg.firstChild);
    const blockedPattern = document.createElementNS(namespace, "pattern");
    blockedPattern.id = "blocked-region-hatch";
    blockedPattern.setAttribute("width", "10"); blockedPattern.setAttribute("height", "10"); blockedPattern.setAttribute("patternUnits", "userSpaceOnUse");
    const blockedBackground = document.createElementNS(namespace, "rect");
    blockedBackground.setAttribute("width", "10"); blockedBackground.setAttribute("height", "10"); blockedBackground.setAttribute("fill", "#b6b7b0"); blockedBackground.setAttribute("class", "blocked-ground");
    const blockedLines = document.createElementNS(namespace, "path");
    blockedLines.setAttribute("d", "M-2 2 2-2 M0 10 10 0 M8 12 12 8"); blockedLines.setAttribute("stroke", "#969b92"); blockedLines.setAttribute("stroke-width", ".8"); blockedLines.setAttribute("class", "blocked-line");
    blockedPattern.append(blockedBackground, blockedLines); blockedDefs.append(blockedPattern);
    const terrainNames = {land: gettext("Land"), coast: gettext("Kyst"), sea: gettext("Sjø"), blocked: gettext("Blokkert")};
    const landRegion = (region) => ["land", "coast"].includes(region?.terrain);
    // An open area is chosen in the region type menu: "open_sea" or "open_land".
    const openArea = (region) => region?.region_kind === "sea" && Number(region.open_sea?.slots) ? "open_sea"
        : region?.region_kind === "land" && Number(region.open_land?.slots) ? "open_land" : "";
    const kindValue = (region) => openArea(region) || region.region_kind;
    const noSupplyCenter = (region) => region?.terrain === "sea" || openArea(region) === "open_land";
    const terrainLabel = (region) => {
        const area = openArea(region);
        const slots = Number((area === "open_sea" ? region.open_sea : region.open_land)?.slots) || 0;
        return area === "open_sea" ? interpolate(gettext("Åpent hav (%(count)s sirkler)"), {count: slots}, true)
            : area === "open_land" ? interpolate(gettext("Åpent land (%(count)s sirkler)"), {count: slots}, true)
            : terrainNames[region.terrain] || "";
    };
    const savedUi = wizardState.ui || wizardState;
    let step2Selection;
    for (const region of regions.values()) {
        region.region_kind ||= ["sea", "blocked"].includes(region.terrain) ? region.terrain : "land";
        region.coast_override ||= region.terrain === "coast" ? "coast" : "auto";
    }

    function reportStatus(message, error = false) {
        if (!saveStatus) return;
        saveStatus.textContent = message;
        saveStatus.classList.toggle("save-error", error);
    }

    function unsavedStatus() {
        return interpolate(ngettext("Ulagrede endringer i %(count)s region. Lagre utkast eller bytt steg.", "Ulagrede endringer i %(count)s regioner. Lagre utkast eller bytt steg.", dirty.size), {count: dirty.size}, true);
    }

    function markDirty(region, patch) {
        // An edit outside painting makes the painted state the new starting point.
        forgetStroke();
        markDirtyMany([[region, patch]]);
    }

    function markDirtyMany(entries) {
        if (!entries.length) return;
        for (const [region, patch] of entries) {
            dirty.set(region.id, {...dirty.get(region.id), ...patch});
            if (Object.keys(patch).some((key) => key !== "sc_position")) overviewDirty = true;
        }
        if (!busy) reportStatus(unsavedStatus());
        refreshInspector();
        refreshOverview();
        scheduleAutosave();
        window.dispatchEvent(new CustomEvent("map-editor:dirty", {detail: {regionId: entries.at(-1)[0].id, regionIds: entries.map(([region]) => region.id)}}));
    }

    function scheduleAutosave() {
        if (!autosaveSeconds || autosaveHeld) return;
        clearTimeout(autosaveTimer);
        autosaveTimer = setTimeout(runAutosave, autosaveSeconds * 1000);
    }

    async function runAutosave() {
        if (!autosaveSeconds || autosaveHeld || !dirty.size) return;
        // Wait while something is being saved, placed, dragged or uploaded.
        if (busy || placingSC || pointerHeld || pendingUpload() || svg.classList.contains("is-placing-layout") || document.querySelector("dialog[open]")) {
            scheduleAutosave();
            return;
        }
        const active = document.activeElement;
        let range = null;
        try {
            if (active && typeof active.selectionStart === "number") range = [active.selectionStart, active.selectionEnd, active.selectionDirection];
        } catch { range = null; }
        await saveDraft(currentStep, {automatic: true});
        // Saving disables the form for a moment. Give the field back its focus
        // and cursor, unless the user has moved on to something else.
        if (active && active !== document.body && active.isConnected && !active.disabled && (!document.activeElement || document.activeElement === document.body)) {
            active.focus({preventScroll: true});
            try { if (range) active.setSelectionRange(...range); } catch { /* not a text field */ }
        }
    }
    document.addEventListener("pointerdown", () => { pointerHeld = true; }, true);
    for (const type of ["pointerup", "pointercancel"]) document.addEventListener(type, () => { pointerHeld = false; }, true);
    window.addEventListener("blur", () => { pointerHeld = false; });
    // Leaving the program window saves straight away.
    document.addEventListener("visibilitychange", () => { if (document.hidden && dirty.size) runAutosave(); });

    function markStateDirty() {
        stateDirty = true;
        if (!dirty.size) reportStatus(gettext("Ulagrede visningsvalg. Lagre utkast eller bytt steg."));
    }

    function pendingUpload() {
        return !fileUploadSubmitted && Boolean(field("map-image")?.files.length);
    }

    function uiState() {
        const boundaryKeys = ["x", "y", "width", "height"];
        const boundaryValues = boundaryKeys.map((key) => field("import-boundary-" + key)?.value || "");
        const importBoundary = boundaryValues.every((value) => value === "") ? null : Object.fromEntries(
            boundaryKeys.map((key, index) => [key, boundaryValues[index] === "" ? -1 : Number(boundaryValues[index])]),
        );
        return {
            original_visible: Boolean(field("show-original-image")?.checked),
            original_opacity: Number(field("original-opacity")?.value ?? 35),
            show_labels: field("show-map-labels")?.checked !== false,
            show_borders: field("show-map-borders")?.checked !== false,
            import_threshold: Number(field("line-threshold")?.value ?? 90),
            import_minimum_area: Number(field("minimum-area")?.value ?? 100),
            import_detail_tolerance: Number(field("import-detail")?.value ?? .75),
            import_border_limit: Number(field("import-border-limit")?.value ?? 32),
            import_playable_boundary: importBoundary,
            geometry_threshold: Number(field("geometry-threshold")?.value ?? 90),
            geometry_smoothing: Number(field("geometry-smoothing")?.value ?? .75),
            geometry_minimum_area: Number(field("geometry-minimum-area")?.value ?? 100),
            step2_selection_mode: step2Selection?.snapshot().mode || "regions",
            step2_multi_select: step2Selection?.snapshot().multi || false,
            step2_selected_ids: step2Selection?.snapshot().ids || [],
            step2_selected_part_id: step2Selection?.snapshot().part_id || "",
        };
    }

    function refreshInspector() {
        const region = regions.get(regionId.value);
        if (!region) return;
        field("selected-region-summary").textContent = (region.name || gettext("(Mangler navn)")) + " · " + terrainLabel(region) + (region.supply_center ? " · SC" : "");
        const duplicate = Array.from(regions.values()).find((candidate) => candidate.id !== region.id && region.name.trim() && candidate.name.trim().toLocaleLowerCase(document.documentElement.lang === "nb" ? "nb-NO" : "en-GB") === region.name.trim().toLocaleLowerCase(document.documentElement.lang === "nb" ? "nb-NO" : "en-GB"));
        field("region-name-warning").textContent = !region.name.trim()
            ? gettext("Navnet mangler. Du kan fortsatt lagre som utkast.")
            : duplicate ? interpolate(gettext("En annen region har samme navn. Bruk sammenslåing i steg 2 hvis områdene skal bli én region."), {id: duplicate.id}, true) : "";
        const blocked = region.terrain === "blocked";
        field("sc-terrain-note").textContent = blocked
            ? region.supply_center ? gettext("Blokkerte områder kan ikke ha SC. Fjern avkryssingen selv, eller kontroller konfliktløsningen når du lagrer. Ingen data endres uten at du godtar det.") : gettext("Blokkerte områder kan ikke ha forsyningssenter, eier, startsted eller enheter.")
            : region.terrain === "sea" ? gettext("Denne regionen er sjø. Velg land i steg 3 for å kunne ha SC.")
            : openArea(region) === "open_land" ? gettext("Et åpent landområde kan ikke ha SC. Velg vanlig land i steg 3 for å kunne ha SC.")
            : gettext("Flytt SC-merket innenfor regionen.");
        coastInput.disabled = busy || region.region_kind !== "land";
        field("blocked-region-note").hidden = !blocked;
        field("blocked-region-conflict").hidden = !blocked || !region.supply_center;
        field("calculated-terrain").textContent = (dirty.get(region.id)?.region_kind !== undefined || dirty.get(region.id)?.coast_override !== undefined)
            ? gettext("Terrengvalg endret. Automatisk kyst for hele kartet beregnes når du lagrer.")
            : gettext("Beregnet terreng: ") + terrainNames[region.terrain] + ".";
    }

    function refreshOverview() {
        const body = field("wizard-region-overview");
        if (!body || currentStep !== 6 || !overviewDirty) return;
        overviewDirty = false;
        // Only metadata is rebuilt. Navigation keeps the SVG and geometry intact.
        body.replaceChildren();
        for (const region of regions.values()) {
            const row = document.createElement("tr");
            const nameCell = document.createElement("td");
            const button = document.createElement("button");
            button.type = "button";
            button.className = "overview-region-button";
            button.dataset.overviewId = region.id;
            button.textContent = region.name || gettext("(Mangler navn)");
            button.addEventListener("click", () => selectRegion(region.id, false));
            nameCell.append(button);
            const terrainCell = document.createElement("td");
            terrainCell.textContent = terrainLabel(region);
            const centerCell = document.createElement("td");
            centerCell.textContent = region.supply_center && landRegion(region) ? gettext("Ja") : gettext("Nei");
            row.append(nameCell, terrainCell, centerCell);
            body.append(row);
        }
        const counts = {land: 0, coast: 0, sea: 0, blocked: 0};
        let centers = 0;
        let unnamed = 0;
        for (const region of regions.values()) {
            counts[region.terrain]++;
            if (region.supply_center && landRegion(region)) centers++;
            if (!region.name.trim()) unnamed++;
        }
        field("wizard-overview-count").textContent = interpolate(gettext("%(total)s regioner: %(land)s land, %(coast)s kyst, %(sea)s sjø, %(blocked)s blokkerte og %(centres)s SC."), {total: regions.size, land: counts.land, coast: counts.coast, sea: counts.sea, blocked: counts.blocked, centres: centers}, true) + (unnamed ? " " + interpolate(ngettext("%(count)s region mangler navn.", "%(count)s regioner mangler navn.", unnamed), {count: unnamed}, true) : "");
    }

    function displayStep(step) {
        if (step !== currentStep) { cancelSCPlacement(); finishStroke(); forgetStroke(); }
        currentStep = step;
        setPaintTool(paintTool);
        if (wizard) wizard.dataset.step = String(step);
        svg.dataset.editorStep = String(step);
        document.querySelectorAll("[data-wizard-step],[data-wizard-steps]").forEach((element) => {
            const steps = (element.dataset.wizardSteps || element.dataset.wizardStep).split(",").map(Number);
            element.hidden = !steps.includes(step);
        });
        // Legacy SVGs need an interior point only once, after they become visible.
        // Imported SVGs already receive validated defaults from the server.
        if (step > 1 && pendingDefaults.size) {
            for (const [id, preferred] of pendingDefaults) regions.get(id)._scDefault = automaticPosition(shapes.get(id), preferred);
            pendingDefaults.clear();
            paintRegions();
        }
        document.querySelectorAll("[data-go-step]").forEach((button) => {
            const target = Number(button.dataset.goStep);
            button.disabled = busy || (target > 1 && !importReady);
            if (target === step) button.setAttribute("aria-current", "step");
            else button.removeAttribute("aria-current");
        });
        field("wizard-previous").disabled = busy || step === 1;
        field("wizard-next").disabled = busy || step === 6 || (step === 1 && !importReady);
        field("wizard-save").disabled = busy;
        field("wizard-map-layout").classList.toggle("wizard-overview-layout", step === 6);
        markers.forEach((marker) => marker.setAttribute("tabindex", step === 5 ? "0" : "-1"));
        form.hidden = step === 2 || !regions.has(regionId.value);
        field("empty-inspector").hidden = step === 2 || regions.has(regionId.value);
        field("inspector-heading").closest(".panel-heading").hidden = step === 2;
        paintSelection();
        refreshInspector();
        refreshOverview();
        window.dispatchEvent(new CustomEvent("map-editor:step", {detail: {step}}));
    }

    function setBusy(value) {
        if (value) cancelSCPlacement();
        busy = value;
        wizard?.toggleAttribute("aria-busy", value);
        svg.classList.toggle("is-saving", value);
        document.querySelectorAll(".region-form input,.region-form select,.region-form button,.map-layer-controls input,.image-import-form input,.image-import-form button,.region-selection-panel input,.region-selection-panel select,.region-selection-panel button,.step2-edit-card input,.step2-edit-card button").forEach((input) => {
            if (input === centerInput) { const region = regions.get(regionId.value); input.disabled = value || noSupplyCenter(region) || (region?.terrain === "blocked" && !region.supply_center); }
            else input.disabled = value;
        });
        if (value) finishStroke();
        paintTools?.querySelectorAll("input").forEach((input) => { input.disabled = value; });
        if (paintUndo) paintUndo.disabled = value || !lastStroke;
        displayStep(currentStep);
        if (!value) { step2Selection?.refresh(); paintSelection(); }
    }

    // The save that is running now. Only this one makes the editor busy.
    let runningSave = null;
    function saveDraft(targetStep = currentStep, options = {}) {
        if (busy || !wizard?.dataset.saveUrl) return Promise.resolve(false);
        runningSave = writeDraft(targetStep, options);
        return runningSave;
    }

    // A tool that needs the saved map waits for the save that is running, for example after a
    // change of step, instead of giving up. A failed save is not tried again behind the user's back.
    // Gives the server's answer to the save, true when there was nothing to save, or false.
    async function savedDraft() {
        while (busy) if (!(await runningSave)) return false;
        return dirty.size || stateDirty ? saveDraft() : true;
    }

    async function writeDraft(targetStep, {automatic = false}) {
        clearTimeout(autosaveTimer);
        if (targetStep > 1 && !importReady) {
            if (!automatic) reportStatus(gettext("Godkjenn bildeimporten i steg 1 før du går videre."), true);
            return false;
        }
        // Names typed in the name table while this request runs stay unsaved
        // and go with the next save; only what was sent is marked as saved.
        const sent = new Map(dirty);
        const payload = {
            step: targetStep,
            selected_region_id: regionId.value,
            revision,
            changes: Array.from(sent, ([id, patch]) => ({id, ...patch})),
            ui: uiState(),
        };
        setBusy(true);
        reportStatus(automatic ? gettext("Lagrer automatisk …") : gettext("Lagrer utkast …"));
        const progress = automatic ? null : window.serverProgress?.start(gettext("Lagrer kartutkastet"), {expected: 4, delay: 700});
        progress?.phase("work", gettext("Lagrer og beregner terreng, kyster og forbindelser …"));
        try {
            let response, result;
            // The first request only reviews conflicts. A confirmed retry uses
            // the same draft and server token, with revision checking intact.
            for (let attempt = 0; attempt < 2; attempt++) {
                response = await fetch(wizard.dataset.saveUrl, {
                    method: "POST",
                    credentials: "same-origin",
                    headers: {"Content-Type": "application/json", "X-CSRFToken": form.querySelector("[name=csrfmiddlewaretoken]").value},
                    body: JSON.stringify(payload),
                });
                try { result = await response.json(); }
                catch { throw new Error(gettext("Serveren svarte ikke med et gyldig lagringssvar. Redigeringene er beholdt i nettleseren.")); }
                if (response.status !== 409 || !Array.isArray(result.blocked_review)) break;
                if (automatic) {
                    // Blocking an area needs the user's own confirmation, so
                    // saving by itself waits until «Lagre utkast» is pressed.
                    autosaveHeld = true;
                    reportStatus(gettext("Ikke lagret automatisk: et område blir blokkert. Trykk «Lagre utkast» for å se over og godta endringen."), true);
                    return false;
                }
                const review = result.blocked_review.map(item => `${item.name || item.region_id}:\n${(item.items || []).map(conflict => "• " + [conflict.message, conflict.resolution].filter(Boolean).join(" ")).join("\n")}`).join("\n\n");
                if (!result.can_confirm || !result.blocked_confirmation_token || attempt) {
                    throw new Error((result.error || gettext("Blokkering må avklares før lagring.")) + " " + review);
                }
                progress?.close();
                if (!window.confirm(gettext("Kontroller før du gjør området utilgjengelig:\n\n") + review + gettext("\n\nGodta blokkeringen og de beskrevne endringene?"))) {
                    reportStatus(gettext("Blokkeringen er ikke lagret. Endringene er beholdt i nettleseren; velg et annet terreng for å avbryte."));
                    return false;
                }
                payload.blocked_confirmation_token = result.blocked_confirmation_token;
            }
            if (!response.ok) throw new Error(result.error || result.message || gettext("Utkastet kunne ikke lagres. Redigeringene er beholdt i nettleseren."));
            revision = Number(result.revision ?? result.version ?? revision);
            for (const computed of result.regions || []) {
                const region = regions.get(computed.id);
                if (region) Object.assign(region, computed);
            }
            for (const [id, patch] of sent) if (dirty.get(id) === patch) dirty.delete(id);
            stateDirty = false;
            autosaveHeld = false;
            overviewDirty = true;
            if (regions.has(regionId.value)) selectRegion(regionId.value, false);
            step2Selection?.refresh();
            paintRegions();
            displayStep(targetStep);
            if (targetStep >= 3) wizard.dataset.coastsReady = "true";
            const time = new Date().toLocaleTimeString(document.documentElement.lang === "nb" ? "nb-NO" : "en-GB", {hour: "2-digit", minute: "2-digit"});
            // The save may also have changed coasts by itself, for example on an older map.
            const notes = (result.repaired_coasts || []).map((item) => " " + item.message).join("");
            reportStatus((dirty.size ? unsavedStatus()
                : automatic ? interpolate(gettext("Lagret automatisk kl. %(time)s."), {time}, true)
                : interpolate(gettext("Utkast lagret. Steg %(step)s av 6."), {step: targetStep}, true) + (pendingUpload() ? gettext(" Valgt kartbilde er ennå ikke lastet opp; bruk «Lagre utkast» i steg 1.") : "")) + notes);
            progress?.done(gettext("Utkastet er lagret."));
            window.dispatchEvent(new CustomEvent("map-editor:saved", {detail: {revision, metadataChanged: payload.changes.length > 0, graph: result.graph, result, automatic}}));
            if (dirty.size) scheduleAutosave();
            return result;
        } catch (error) {
            reportStatus((error instanceof TypeError ? gettext("Kan ikke nå serveren. ") : "") + error.message, true);
            progress?.close();
            return false;
        } finally {
            setBusy(false);
        }
    }

    function makeLayer(name, decorative = false) {
        let layer = svg.querySelector('[data-layer="' + name + '"]');
        if (!layer) {
            layer = document.createElementNS(namespace, "g");
            layer.dataset.layer = name;
            if (decorative) layer.classList.add("map-decoration");
            svg.append(layer);
        }
        return layer;
    }

    // Compatibility for fixed test-SVGs; imported maps already have named layers.
    if (!svg.querySelector('[data-layer="regions"]')) {
        const background = makeLayer("background", true);
        svg.querySelectorAll(".water,.sea-decoration").forEach((element) => background.append(element));
        const regionLayer = makeLayer("regions");
        shapes.forEach((shape) => { shape.setAttribute("fill-rule", "evenodd"); regionLayer.append(shape); });
        makeLayer("texture", true);
        makeLayer("borders", true);
        const symbols = makeLayer("symbols");
        svg.querySelectorAll("[data-label-for],[data-caption-for],[data-supply-for]").forEach((element) => symbols.append(element));
        makeLayer("selection", true);
    }
    const selectionLayer = makeLayer("selection", true);
    let selection = svg.querySelector(".selected-region-outline");
    if (!selection) {
        selection = document.createElementNS(namespace, "path");
        selection.classList.add("selected-region-outline");
        selection.setAttribute("fill-rule", "evenodd");
        selectionLayer.append(selection);
    }

    function paintSelection() {
        const chosen = step2Selection?.snapshot();
        const selectedIds = new Set(chosen?.ids || []);
        const path = currentStep === 2 && chosen
            ? chosen.mode === "parts" ? step2Selection.part()?.path || "" : chosen.ids.map((id) => shapes.get(id)?.getAttribute("d") || "").join(" ")
            : shapes.get(regionId.value)?.getAttribute("d") || "";
        selection.setAttribute("d", path);
        shapes.forEach((shape, id) => shape.setAttribute("aria-pressed", String(currentStep === 2 && chosen ? chosen.mode === "regions" && selectedIds.has(id) : id === regionId.value)));
    }

    if (field("step2-selection") && window.createRegionSelection) {
        step2Selection = window.createRegionSelection({
            root: field("step2-selection"), svg, regions,
            parts: JSON.parse(field("step2-part-data")?.textContent || "[]") || [],
            initial: {mode: savedUi.step2_selection_mode, multi: savedUi.step2_multi_select, ids: savedUi.step2_selected_ids || (regionId.value ? [regionId.value] : []), part_id: savedUi.step2_selected_part_id},
            pathForRegion: (id) => shapes.get(id)?.getAttribute("d") || "",
            onChange(chosen) {
                markStateDirty();
                const active = chosen.mode === "parts" ? step2Selection.part()?.source_id : chosen.ids.at(-1);
                if (active) selectRegion(active, false);
                paintSelection();
                updateStep2Toolbar();
            },
        });
    }

    function updateStep2Toolbar() {
        if (!field("step2-preview") || !step2Selection) return;
        const chosen = step2Selection.snapshot();
        field("step2-selected-inputs").replaceChildren();
        for (const id of chosen.ids) { const input = document.createElement("input"); input.type = "hidden"; input.name = "selected_region_ids"; input.value = id; field("step2-selected-inputs").append(input); }
        field("step2-selection-mode").value = chosen.mode;
        field("step2-selected-part").value = chosen.part_id;
        const kinds = new Set(chosen.ids.map((id) => regions.get(id)?.region_kind || "land"));
        const blockedMix = kinds.has("blocked") && kinds.size > 1;
        field("step2-preview").textContent = chosen.mode === "parts" && chosen.part_id ? gettext("Åpne regionredigering for valgt del") : chosen.ids.length >= 2 && !blockedMix ? gettext("Åpne regionredigering: slå sammen valgte") : gettext("Åpne regionredigering");
        field("step2-action-help").textContent = chosen.mode === "parts" ? chosen.part_id ? gettext("Bare valgt områdedel tas med til kopien. Der kan den overføres til en naboregion eller skilles ut som egen region før du godtar.") : gettext("Velg én isolert del av en land- eller sjøregion. Ufordelte områder kan alltid undersøkes på kopien.")
            : chosen.ids.length >= 2 ? blockedMix ? gettext("Blokkerte områder kan bare slås sammen med andre blokkerte områder. Fjern dem fra utvalget, eller endre terrenget i steg 3.")
                : kinds.size > 1 ? gettext("Regionene har ulikt terreng. Den sammenslåtte regionen får terrenget til målregionen du velger. Du ser resultatet før du godtar.")
                : gettext("Utvalget blir med til kopien. Der velger du mål, navn og SC, og ser endringen før du godtar.")
            : chosen.ids.length === 1 ? gettext("Med én region kan du slå den sammen med en nabo (da forsvinner den inn i naboen), dele den i to langs en linje du tegner, knytte den til en annen del, eller fjerne en øy.")
            : gettext("Du kan også åpne redigeringen uten utvalg, for eksempel for å fordele ufordelte områder. Utvalg alene endrer ingenting.");
    }

    // Deduplicate straight ring edges only as a fallback for the old test SVG.
    // Imported maps receive the shared border path from the geometry service.
    const borders = makeLayer("borders", true);
    if (!borders.querySelector("path")?.getAttribute("d")) {
        const edges = new Map();
        for (const shape of shapes.values()) {
            const tokens = (shape.getAttribute("d") || "").match(/[MLZmlz]|-?\d*\.?\d+(?:e[-+]?\d+)?/gi) || [];
            let previous = null;
            let start = null;
            let command = "M";
            const addEdge = (a, b) => {
                if (!a || !b) return;
                const keys = [a.join(","), b.join(",")].sort();
                edges.set(keys.join("|"), "M" + a.join(" ") + "L" + b.join(" "));
            };
            for (let i = 0; i < tokens.length;) {
                if (/^[a-z]$/i.test(tokens[i])) {
                    command = tokens[i++].toUpperCase();
                    if (command === "Z") { addEdge(previous, start); previous = null; continue; }
                }
                if (i + 1 >= tokens.length) break;
                if (/^[a-z]$/i.test(tokens[i])) continue;
                const point = [Number(tokens[i++]), Number(tokens[i++])];
                if (command === "M") { start = point; command = "L"; }
                else addEdge(previous, point);
                previous = point;
            }
        }
        let border = borders.querySelector("path");
        if (!border) { border = document.createElementNS(namespace, "path"); borders.append(border); }
        border.classList.add("map-borders");
        border.setAttribute("d", Array.from(edges.values()).join(" "));
    }

    function inside(shape, point) {
        return Boolean(shape && point && Number.isFinite(point.x) && Number.isFinite(point.y) && shape.isPointInFill(new DOMPoint(point.x, point.y)));
    }

    function automaticPosition(shape, preferred) {
        if (preferred && inside(shape, preferred)) return preferred;
        const box = shape.getBBox();
        const center = {x: box.x + box.width / 2, y: box.y + box.height / 2};
        if (inside(shape, center)) return center;
        // Legacy fallback searches all polygon parts and excludes holes.
        let best = null;
        let distance = Infinity;
        for (let row = 0; row < 50; row++) for (let column = 0; column < 50; column++) {
            const point = {x: box.x + box.width * (column + .5) / 50, y: box.y + box.height * (row + .5) / 50};
            const candidateDistance = (point.x - center.x) ** 2 + (point.y - center.y) ** 2;
            if (candidateDistance < distance && inside(shape, point)) { best = point; distance = candidateDistance; }
        }
        return best;
    }

    for (const [id, shape] of shapes) {
        const region = regions.get(id);
        if (!region) continue;
        let marker = markers.get(id);
        if (!marker) {
            marker = document.createElementNS(namespace, "g");
            marker.classList.add("supply-marker");
            marker.dataset.supplyFor = id;
            // The supply centre mark: a ring and a dot (map_sc_star.html).
            for (const [className, radius] of [["sc-star-halo", 12], ["sc-star", 9.2]]) {
                const circle = document.createElementNS(namespace, "circle");
                circle.setAttribute("class", className);
                circle.setAttribute("r", radius);
                marker.append(circle);
            }
            makeLayer("symbols").append(marker);
            markers.set(id, marker);
        }
        const original = (marker.getAttribute("transform") || "").match(/translate\(\s*([-\d.]+)[ ,]+([-\d.]+)/);
        const serverDefault = marker.dataset.scDefaultX !== undefined && marker.dataset.scDefaultY !== undefined
            ? {x: Number(marker.dataset.scDefaultX), y: Number(marker.dataset.scDefaultY)}
            : null;
        if (serverDefault && Number.isFinite(serverDefault.x) && Number.isFinite(serverDefault.y)) region._scDefault = serverDefault;
        else {
            region._scDefault = null;
            pendingDefaults.set(id, original ? {x: Number(original[1]), y: Number(original[2])} : null);
        }
        if (!region.sc_position && marker.dataset.scManual === "true") {
            region.sc_position = {x: Number(marker.dataset.scX), y: Number(marker.dataset.scY)};
        }
        marker.setAttribute("tabindex", "0");
        marker.setAttribute("role", "button");
            marker.setAttribute("aria-label", interpolate(gettext("Flytt forsyningssenter for %(name)s. Piltaster flytter merket."), {name: region.name}, true));
    }

    function setPositionFields(region) {
        if (!positionX || !positionY || !resetPosition) return;
        positionX.value = region.terrain === "sea" ? "" : region.sc_position?.x ?? "";
        positionY.value = region.terrain === "sea" ? "" : region.sc_position?.y ?? "";
        resetPosition.value = region._scReset ? "on" : "";
        if (positionStatus) positionStatus.textContent = region.sc_position
            ? gettext("Manuell plassering: ") + region.sc_position.x.toFixed(1) + ", " + region.sc_position.y.toFixed(1) + "."
            : gettext("Automatisk plassering inne i regionen.");
    }

    function paintRegions() {
        const chosen = step2Selection?.snapshot();
        const selectedIds = new Set(chosen?.ids || []);
        for (const region of regions.values()) paintRegion(region, chosen, selectedIds);
        paintSelection();
        const selected = regions.get(regionId.value);
        field("sc-position-tools")?.toggleAttribute("hidden", !selected?.supply_center || !landRegion(selected));
    }

    function paintRegion(region, chosen = currentStep === 2 ? step2Selection?.snapshot() : null, selectedIds = new Set(chosen?.ids || [])) {
        const shape = shapes.get(region.id);
        if (!shape) return;
        shape.classList.remove("terrain-land", "terrain-coast", "terrain-sea", "terrain-blocked", "is-selected");
        shape.classList.add("terrain-" + region.terrain);
        shape.setAttribute("aria-label", region.name || gettext("Region uten navn"));
        shape.setAttribute("aria-pressed", String(currentStep === 2 ? chosen?.mode === "regions" && selectedIds.has(region.id) : region.id === regionId.value));
        const label = svg.querySelector('[data-label-for="' + region.id + '"]');
        const caption = svg.querySelector('[data-caption-for="' + region.id + '"]');
        if (label) {
            if (!window.mapRegionLabels?.setName(label, region.name || gettext("(Mangler navn)"))) {
                label.textContent = region.name || gettext("(Mangler navn)");
            }
        }
        if (caption) caption.textContent = terrainNames[region.terrain].toLocaleUpperCase(document.documentElement.lang === "nb" ? "nb-NO" : "en-GB");
        const marker = markers.get(region.id);
        const point = region.sc_position || region._scDefault;
        if (marker) {
            marker.toggleAttribute("hidden", !region.supply_center || !landRegion(region) || !point);
            if (point) marker.setAttribute("transform", "translate(" + point.x + " " + point.y + ")");
        }
    }

    function selectRegion(id, focus = true) {
        if (busy) return;
        cancelSCPlacement();
        const region = regions.get(id);
        if (!region) return;
        if (regionId.value !== id) stateDirty = true;
        regionId.value = id;
        field("region-id-label").textContent = id;
        nameInput.value = region.name;
        kindInput.value = kindValue(region);
        coastInput.value = region.coast_override;
        centerInput.checked = Boolean(region.supply_center);
        centerInput.disabled = noSupplyCenter(region) || (region.terrain === "blocked" && !region.supply_center);
        form.hidden = currentStep === 2;
        field("empty-inspector").hidden = true;
        setPositionFields(region);
        paintRegions();
        refreshInspector();
        window.dispatchEvent(new CustomEvent("map-editor:selection", {detail: {regionId: id}}));
        if (focus) {
            const focusField = {3: kindInput, 4: nameInput, 5: centerInput}[currentStep];
            if (focusField && !focusField.disabled) focusField.focus({preventScroll: true});
        }
    }

    function updatePreview(event) {
        if (busy) return;
        cancelSCPlacement();
        const region = regions.get(regionId.value);
        if (!region) return;
        const patch = {};
        if (event.target === nameInput) {
            region.name = nameInput.value;
            patch.name = region.name;
        }
        if (event.target === kindInput || event.target === coastInput) {
            const choice = kindInput.value;
            const before = openArea(region);
            region.region_kind = choice === "open_sea" ? "sea" : choice === "open_land" ? "land" : choice;
            region.coast_override = coastInput.value;
            patch.region_kind = region.region_kind;
            patch.coast_override = region.coast_override;
            region.terrain = region.region_kind !== "land" ? region.region_kind : region.coast_override === "coast" ? "coast" : region.coast_override === "inland" ? "land" : !landRegion(region) ? "land" : region.terrain;
            if (event.target === kindInput) {
                // Only send the open-area keys that actually change.
                const count = openSlotCount();
                if (choice === "open_sea" || before === "open_sea") patch.open_sea = choice === "open_sea" ? count : 0;
                if (choice === "open_land" || before === "open_land") patch.open_land = choice === "open_land" ? count : 0;
                region.open_sea = choice === "open_sea" ? {slots: count} : null;
                region.open_land = choice === "open_land" ? {slots: count} : null;
            }
            if (noSupplyCenter(region) && region.supply_center) {
                centerInput.checked = false;
                region.supply_center = false;
                patch.supply_center = false;
            }
        }
        if (event.target === centerInput) {
            region.supply_center = centerInput.checked;
            patch.supply_center = region.supply_center;
        }
        centerInput.disabled = noSupplyCenter(region) || (region.terrain === "blocked" && !region.supply_center);
        setPositionFields(region);
        paintRegions();
        markDirty(region, patch);
    }

    for (const [id, shape] of shapes) {
        shape.addEventListener("click", (event) => currentStep === 2 ? step2Selection?.chooseAt(id, svgPoint(event)) : selectRegion(id));
        shape.addEventListener("keydown", (event) => {
            if (event.key === "Enter" || event.key === " ") { event.preventDefault(); if (currentStep === 2) step2Selection?.chooseAt(id, null); else if (paintTool) paintOnce(id); else selectRegion(id); }
        });
    }

    function svgPoint(event) {
        const transform = svg.getScreenCTM();
        return transform ? new DOMPoint(event.clientX, event.clientY).matrixTransform(transform.inverse()) : null;
    }

    function moveMarker(id, point) {
        const region = regions.get(id);
        if (busy || currentStep !== 5 || !region?.supply_center || !landRegion(region) || !point || !inside(shapes.get(id), point)) return false;
        region.sc_position = {x: Math.round(point.x * 100) / 100, y: Math.round(point.y * 100) / 100};
        region._scReset = false;
        if (regionId.value === id) setPositionFields(region);
        paintRegions();
        markDirty(region, {sc_position: region.sc_position});
        return true;
    }

    function cancelSCPlacement() {
        if (!placingSC) return;
        placingSC = false;
        svg.classList.remove("is-placing-sc");
        const button = field("place-sc-position-button");
        button?.setAttribute("aria-pressed", "false");
        if (button) button.textContent = gettext("Velg plassering på kartet");
        const region = regions.get(regionId.value);
        if (region) setPositionFields(region);
    }

    field("place-sc-position-button")?.addEventListener("click", () => {
        if (busy || currentStep !== 5) return;
        if (placingSC) { cancelSCPlacement(); return; }
        const region = regions.get(regionId.value);
        if (!region?.supply_center || !landRegion(region)) return;
        window.mapZoom?.get(svg)?.setPan(false);
        placingSC = true;
        svg.classList.add("is-placing-sc");
        field("place-sc-position-button").setAttribute("aria-pressed", "true");
        field("place-sc-position-button").textContent = gettext("Avbryt plassering");
        positionStatus.textContent = gettext("Klikk inne i en av landdelene til «") + region.name + gettext("». Escape avbryter. Ingen annen region velges mens du plasserer SC.");
    });
    // Capture before region selection and marker dragging; placement never changes
    // the selected region, its SC status, or the map geometry.
    svg.addEventListener("pointerdown", (event) => {
        if (placingSC && event.button === 0) { event.preventDefault(); event.stopImmediatePropagation(); }
    }, true);
    svg.addEventListener("click", (event) => {
        if (!placingSC) return;
        event.preventDefault(); event.stopImmediatePropagation();
        if (!moveMarker(regionId.value, svgPoint(event))) {
            positionStatus.textContent = gettext("Velg land inne i den valgte regionen. Sjø, hull og andre regioner avvises; plasseringen er ikke endret.");
            return;
        }
        cancelSCPlacement();
    }, true);
    document.addEventListener("keydown", (event) => {
        if (placingSC && event.key === "Escape") { event.preventDefault(); cancelSCPlacement(); }
    });

    // Painting. Each region gets the same change as choosing it in the form,
    // so saving, conflicts and autosave work exactly as before.
    function setPaintTool(value) {
        paintTool = paintSteps[value] === currentStep ? value : "";
        if (!paintTool) finishStroke();
        paintTools?.querySelectorAll("input[name=paint-tool]").forEach((input) => { input.checked = input.value === paintTool; });
        svg.classList.toggle("is-painting", Boolean(paintTool));
        if (paintTool) {
            cancelSCPlacement();
            window.mapZoom?.get(svg)?.setPan(false);
        }
    }

    function forgetStroke() {
        lastStroke = null;
        if (paintUndo) paintUndo.disabled = true;
    }

    function paintState(region) {
        return {
            region_kind: region.region_kind, terrain: region.terrain, coast_override: region.coast_override,
            open_sea: region.open_sea ? {...region.open_sea} : null, open_land: region.open_land ? {...region.open_land} : null,
            supply_center: Boolean(region.supply_center),
        };
    }

    // Returns the patch for one region, {} when it already has the value, or
    // null when the region cannot take it (SC on sea, open land or blocked).
    function paintPatch(region, tool) {
        if (tool === "sc_on" || tool === "sc_off") {
            const on = tool === "sc_on";
            if (Boolean(region.supply_center) === on) return {};
            if (on && (noSupplyCenter(region) || region.terrain === "blocked")) return null;
            region.supply_center = on;
            return {supply_center: on};
        }
        if (kindValue(region) === tool) return {};
        const before = openArea(region);
        region.region_kind = tool;
        region.terrain = tool !== "land" ? tool : region.coast_override === "coast" ? "coast" : region.coast_override === "inland" ? "land" : !landRegion(region) ? "land" : region.terrain;
        const patch = {region_kind: tool, coast_override: region.coast_override};
        if (before === "open_sea") patch.open_sea = 0;
        if (before === "open_land") patch.open_land = 0;
        region.open_sea = null;
        region.open_land = null;
        if (noSupplyCenter(region) && region.supply_center) {
            region.supply_center = false;
            patch.supply_center = false;
        }
        return patch;
    }

    function restorePatch(region, state) {
        const slots = (value) => Number(value?.slots) || 0;
        const patch = {};
        if (region.region_kind !== state.region_kind || region.coast_override !== state.coast_override
            || slots(region.open_sea) !== slots(state.open_sea) || slots(region.open_land) !== slots(state.open_land)) {
            patch.region_kind = state.region_kind;
            patch.coast_override = state.coast_override;
            if (slots(region.open_sea) !== slots(state.open_sea)) patch.open_sea = slots(state.open_sea);
            if (slots(region.open_land) !== slots(state.open_land)) patch.open_land = slots(state.open_land);
        }
        if (Boolean(region.supply_center) !== state.supply_center) patch.supply_center = state.supply_center;
        Object.assign(region, state);
        return patch;
    }

    // The form follows the selected region if a stroke or an undo changed it.
    function syncSelectedRegion() {
        const region = regions.get(regionId.value);
        if (!region) return;
        kindInput.value = kindValue(region);
        coastInput.value = region.coast_override;
        centerInput.checked = Boolean(region.supply_center);
        centerInput.disabled = busy || noSupplyCenter(region) || (region.terrain === "blocked" && !region.supply_center);
        setPositionFields(region);
        field("sc-position-tools")?.toggleAttribute("hidden", !region.supply_center || !landRegion(region));
        refreshOpenSea();
    }

    function regionAt(x, y) {
        // Names, symbols and markers may lie on top; the region below them counts.
        for (const element of document.elementsFromPoint(x, y)) {
            const id = element.dataset?.regionId;
            if (id && shapes.get(id) === element) return regions.get(id);
        }
        return null;
    }

    function paintRegionOf(stroke, region) {
        if (!region || stroke.touched.has(region.id)) return;
        stroke.touched.add(region.id);
        const before = paintState(region);
        const patch = paintPatch(region, stroke.tool);
        if (patch === null) { stroke.skipped++; return; }
        if (!Object.keys(patch).length) return;
        stroke.changed.push({id: region.id, before});
        stroke.pending.push([region, patch]);
        paintRegion(region);
        if (!stroke.frame) stroke.frame = requestAnimationFrame(() => flushStroke(stroke));
    }

    // The rest of the editor hears about a stroke once per frame, not per region.
    function flushStroke(stroke) {
        if (stroke.frame) cancelAnimationFrame(stroke.frame);
        stroke.frame = 0;
        const entries = stroke.pending.splice(0);
        if (!entries.length) return;
        if (entries.some(([region]) => region.id === regionId.value)) syncSelectedRegion();
        markDirtyMany(entries);
        reportStroke(stroke);
    }

    function reportStroke(stroke) {
        if (!paintStatus) return;
        const parts = [];
        if (stroke.changed.length || !stroke.skipped) parts.push(interpolate(ngettext("%(count)s region endret.", "%(count)s regioner endret.", stroke.changed.length), {count: stroke.changed.length}, true));
        if (stroke.skipped) parts.push(interpolate(ngettext("%(count)s region kan ikke ha SC og ble hoppet over.", "%(count)s regioner kan ikke ha SC og ble hoppet over.", stroke.skipped), {count: stroke.skipped}, true));
        paintStatus.textContent = parts.join(" ");
    }

    function newStroke(pointerId = null) {
        return {pointerId, tool: paintTool, touched: new Set(), changed: [], pending: [], skipped: 0, frame: 0, last: null};
    }

    function endStroke(stroke) {
        flushStroke(stroke);
        reportStroke(stroke);
        if (stroke.changed.length) {
            lastStroke = stroke.changed;
            if (paintUndo) paintUndo.disabled = busy;
        }
    }

    function finishStroke(event = null) {
        if (!painting || event && event.pointerId !== painting.pointerId) return;
        const stroke = painting;
        painting = null;
        if (svg.hasPointerCapture?.(stroke.pointerId)) svg.releasePointerCapture(stroke.pointerId);
        endStroke(stroke);
    }

    function paintOnce(id) {
        if (busy || !paintTool || paintSteps[paintTool] !== currentStep) return;
        const stroke = newStroke();
        paintRegionOf(stroke, regions.get(id));
        endStroke(stroke);
    }

    paintTools?.addEventListener("change", (event) => {
        if (event.target.name === "paint-tool") setPaintTool(event.target.value);
    });
    // Capture before region selection, SC marker dragging and map panning.
    // The pan tool and the middle button still move the map.
    svg.addEventListener("pointerdown", (event) => {
        paintClickGuard = false;
        if (!paintTool || painting || event.button !== 0 || event.isPrimary === false || busy || placingSC
            || paintSteps[paintTool] !== currentStep || window.mapZoom?.get(svg)?.isPanEnabled?.()) return;
        event.preventDefault();
        event.stopImmediatePropagation();
        paintClickGuard = true;
        painting = newStroke(event.pointerId);
        painting.last = [event.clientX, event.clientY];
        try { svg.setPointerCapture(event.pointerId); } catch { /* the pointer is already gone */ }
        paintRegionOf(painting, regionAt(event.clientX, event.clientY));
    }, true);
    window.addEventListener("pointermove", (event) => {
        if (!painting || event.pointerId !== painting.pointerId) return;
        event.preventDefault();
        if (busy) { finishStroke(); return; }
        const samples = event.getCoalescedEvents?.() || [];
        for (const sample of samples.length ? samples : [event]) {
            // Fill in the path between samples so a quick drag does not skip a region.
            const [startX, startY] = painting.last;
            const count = Math.min(80, Math.ceil(Math.hypot(sample.clientX - startX, sample.clientY - startY) / 5));
            for (let index = 1; index <= count; index++) {
                paintRegionOf(painting, regionAt(startX + (sample.clientX - startX) * index / count, startY + (sample.clientY - startY) * index / count));
            }
            painting.last = [sample.clientX, sample.clientY];
        }
    }, {capture: true, passive: false});
    window.addEventListener("pointerup", (event) => finishStroke(event), true);
    window.addEventListener("pointercancel", (event) => finishStroke(event), true);
    window.addEventListener("blur", () => finishStroke());
    // The click that ends a stroke must not also select a region.
    svg.addEventListener("click", (event) => {
        if (!paintClickGuard) return;
        paintClickGuard = false;
        event.preventDefault();
        event.stopImmediatePropagation();
    }, true);
    document.addEventListener("keydown", (event) => {
        if (event.key !== "Escape" || !paintTool || placingSC || document.querySelector("dialog[open]")) return;
        event.preventDefault();
        setPaintTool("");
        paintTools?.querySelector("input[name=paint-tool][value='']")?.focus({preventScroll: true});
    });
    paintUndo?.addEventListener("click", () => {
        if (busy || !lastStroke) return;
        const entries = [];
        for (const {id, before} of lastStroke.slice().reverse()) {
            const region = regions.get(id);
            if (!region) continue;
            const patch = restorePatch(region, before);
            paintRegion(region);
            if (Object.keys(patch).length) entries.push([region, patch]);
        }
        forgetStroke();
        syncSelectedRegion();
        markDirtyMany(entries);
        if (paintStatus) paintStatus.textContent = gettext("Den siste malingen er angret.");
    });

    for (const [id, marker] of markers) {
        let pointer = null;
        let offset = null;
        marker.addEventListener("pointerdown", (event) => {
            if (busy || currentStep !== 5 || event.button !== 0) return;
            event.preventDefault();
            event.stopPropagation();
            const region = regions.get(id);
            if (!region?.supply_center || !landRegion(region)) return;
            selectRegion(id, false);
            const point = svgPoint(event);
            const position = region.sc_position || region._scDefault;
            if (!point || !position) return;
            pointer = event.pointerId;
            offset = {x: position.x - point.x, y: position.y - point.y};
            marker.setPointerCapture(pointer);
            marker.classList.add("is-dragging");
        });
        marker.addEventListener("pointermove", (event) => {
            if (pointer !== event.pointerId) return;
            event.preventDefault();
            event.stopPropagation();
            const point = svgPoint(event);
            if (point) {
                const accepted = moveMarker(id, {x: point.x + offset.x, y: point.y + offset.y});
                marker.classList.toggle("invalid-position", !accepted);
                if (!accepted && positionStatus) positionStatus.textContent = gettext("SC må ligge inne i regionens land, utenfor sjø og hull. Siste gyldige plassering beholdes.");
            }
        });
        const finishDrag = (event) => {
            if (pointer !== event.pointerId) return;
            event.preventDefault();
            event.stopPropagation();
            if (marker.hasPointerCapture(pointer)) marker.releasePointerCapture(pointer);
            pointer = null;
            marker.classList.remove("is-dragging", "invalid-position");
            setPositionFields(regions.get(id));
        };
        marker.addEventListener("pointerup", finishDrag);
        marker.addEventListener("pointercancel", finishDrag);
        marker.addEventListener("click", (event) => { event.preventDefault(); event.stopPropagation(); });
        marker.addEventListener("keydown", (event) => {
            if (busy || currentStep !== 5) return;
            const steps = {ArrowLeft: [-1, 0], ArrowRight: [1, 0], ArrowUp: [0, -1], ArrowDown: [0, 1]};
            if (!steps[event.key]) return;
            event.preventDefault();
            event.stopPropagation();
            selectRegion(id, false);
            const region = regions.get(id);
            const point = region.sc_position || region._scDefault;
            if (!point) return;
            const step = event.shiftKey ? 10 : 1;
            moveMarker(id, {x: point.x + steps[event.key][0] * step, y: point.y + steps[event.key][1] * step});
        });
    }

    field("reset-sc-position-button")?.addEventListener("click", () => {
        if (busy || currentStep !== 5) return;
        cancelSCPlacement();
        const region = regions.get(regionId.value);
        if (!region) return;
        delete region.sc_position;
        region._scReset = true;
        setPositionFields(region);
        paintRegions();
        markDirty(region, {sc_position: null});
    });
    function showOriginalImage(visible) {
        const layer = svg.querySelector('[data-layer="original-image"]');
        const image = layer?.querySelector("image[data-src]");
        // SVG image resources otherwise load even inside a hidden helper layer.
        if (visible && image && !image.hasAttribute("href")) image.setAttribute("href", image.dataset.src);
        layer?.toggleAttribute("hidden", !visible);
    }
    field("show-original-image")?.addEventListener("change", (event) => {
        showOriginalImage(event.target.checked);
        markStateDirty();
    });
    field("original-opacity")?.addEventListener("input", (event) => {
        const image = svg.querySelector('[data-layer="original-image"] image');
        if (image) image.setAttribute("opacity", String(Number(event.target.value) / 100));
        field("original-opacity-value").textContent = event.target.value + " %";
        markStateDirty();
    });
    field("show-map-labels")?.addEventListener("change", (event) => {
        svg.querySelectorAll("[data-label-for],[data-caption-for],[data-coast-label]").forEach((label) => label.toggleAttribute("hidden", !event.target.checked));
        markStateDirty();
    });
    field("show-map-borders")?.addEventListener("change", (event) => {
        borders.toggleAttribute("hidden", !event.target.checked);
        markStateDirty();
    });
    nameInput.addEventListener("input", updatePreview);
    kindInput.addEventListener("change", updatePreview);
    coastInput.addEventListener("change", updatePreview);
    centerInput.addEventListener("change", updatePreview);

    document.querySelectorAll("[data-go-step]").forEach((button) => button.addEventListener("click", () => {
        const targetStep = Number(button.dataset.goStep);
        if (targetStep !== currentStep) saveDraft(targetStep);
    }));
    field("wizard-previous")?.addEventListener("click", () => saveDraft(currentStep - 1));
    field("wizard-next")?.addEventListener("click", () => saveDraft(currentStep + 1));
    field("wizard-save")?.addEventListener("click", () => {
        // A selected file must actually be uploaded to be saved as an import draft.
        const uploadForm = field("map-image")?.form;
        if (currentStep === 1 && field("map-image")?.files.length && uploadForm) uploadForm.requestSubmit();
        else saveDraft();
    });
    form.addEventListener("submit", (event) => {
        event.preventDefault();
        saveDraft();
    });
    // Region editing opens straight from step 2. The page stays here while the
    // server prepares the copy (or the queued job runs), then opens the copy.
    async function openRegionEditing(editForm) {
        const button = field("step2-preview");
        button.disabled = true;
        const progress = window.serverProgress?.start(editForm.dataset.progressTitle, {expected: Number(editForm.dataset.progressExpected) || 15, delay: 0});
        progress?.phase("work", gettext("Serveren lager en kopi av kartet til redigering …"));
        try {
            const response = await fetch(editForm.getAttribute("action"), {method: "POST", body: new FormData(editForm), credentials: "same-origin",
                headers: {Accept: "application/json", "X-Requested-With": "XMLHttpRequest"}});
            let target = response.url;
            if (response.status === 202) {
                const queued = await response.json();
                progress?.phase("queue", gettext("Beregningen er lagt i kø …"));
                const final = await window.serverProgress.followJob(queued.job_url, progress);
                if (final.status !== "succeeded" || !final.result_url) throw new Error(final.message || gettext("Beregningen ble ikke fullført."));
                target = final.result_url;
            } else if (new URL(target, window.location.href).pathname === window.location.pathname) {
                // The server refused and sent us back here with a message.
                const page = new DOMParser().parseFromString(await response.text(), "text/html");
                throw new Error(page.querySelector(".message-error, .message")?.textContent.trim() || gettext("Regionredigeringen kunne ikke åpnes."));
            } else if (!response.ok) {
                throw new Error(gettext("Regionredigeringen kunne ikke åpnes."));
            }
            progress?.phase("load", gettext("Åpner regionredigeringen …"));
            window.location.assign(target);
        } catch (error) {
            progress?.fail(error.message);
            reportStatus((error instanceof TypeError ? gettext("Kan ikke nå serveren. ") : "") + error.message, true);
            button.disabled = busy;
        }
    }
    document.querySelectorAll("[data-save-before-submit]").forEach((otherForm) => otherForm.addEventListener("submit", async (event) => {
        event.preventDefault();
        if (otherForm.id === "step2-edit-form") {
            if (await saveDraft()) await openRegionEditing(otherForm);
            return;
        }
        if (await saveDraft()) {
            if (otherForm === field("map-image")?.form) fileUploadSubmitted = true;
            if (otherForm.dataset.progressTitle) {
                // The page is replaced by the result (or by the queue status).
                window.serverProgress?.start(otherForm.dataset.progressTitle, {expected: Number(otherForm.dataset.progressExpected) || 10, delay: 0})
                    .phase("work", gettext("Serveren beregner kartet. Siden åpnes når resultatet er klart."));
            }
            HTMLFormElement.prototype.submit.call(otherForm);
        }
    }));
    document.querySelectorAll("[data-save-before-follow]").forEach((link) => link.addEventListener("click", async (event) => {
        if (event.button !== 0 || event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
        event.preventDefault();
        if (await saveDraft()) window.location.assign(link.href);
    }));
    field("line-threshold")?.addEventListener("input", markStateDirty);
    field("minimum-area")?.addEventListener("input", markStateDirty);
    ["import-detail", "import-border-limit", "import-boundary-x", "import-boundary-y", "import-boundary-width", "import-boundary-height"].forEach((id) => field(id)?.addEventListener("input", markStateDirty));
    field("map-image")?.addEventListener("change", markStateDirty);
    field("geometry-threshold")?.addEventListener("input", markStateDirty);
    field("geometry-smoothing")?.addEventListener("input", markStateDirty);
    field("geometry-minimum-area")?.addEventListener("input", markStateDirty);
    window.addEventListener("beforeunload", (event) => {
        if (!dirty.size && !stateDirty && !pendingUpload()) return;
        event.preventDefault();
        event.returnValue = "";
    });

    if (field("show-original-image")) {
        field("show-original-image").checked = savedUi.original_visible === true;
        showOriginalImage(field("show-original-image").checked);
        const opacity = Number(savedUi.original_opacity ?? 35);
        field("original-opacity").value = String(opacity);
        field("original-opacity-value").textContent = opacity + " %";
        svg.querySelector('[data-layer="original-image"] image')?.setAttribute("opacity", String(opacity / 100));
    }
    field("show-map-labels").checked = savedUi.show_labels !== false;
    svg.querySelectorAll("[data-label-for],[data-caption-for],[data-coast-label]").forEach((label) => label.toggleAttribute("hidden", !field("show-map-labels").checked));
    field("show-map-borders").checked = savedUi.show_borders !== false;
    borders.toggleAttribute("hidden", !field("show-map-borders").checked);
    field("line-threshold").value = String(savedUi.import_threshold ?? 90);
    field("line-threshold-value").textContent = field("line-threshold").value;
    field("minimum-area").value = String(savedUi.import_minimum_area ?? 100);
    if (field("import-detail")) field("import-detail").value = String(savedUi.import_detail_tolerance ?? .75);
    if (field("import-border-limit")) field("import-border-limit").value = String(savedUi.import_border_limit ?? 32);
    for (const key of ["x", "y", "width", "height"]) {
        if (field("import-boundary-" + key)) field("import-boundary-" + key).value = String(savedUi.import_playable_boundary?.[key] ?? "");
    }
    if (field("geometry-threshold") && savedUi.geometry_threshold !== undefined) field("geometry-threshold").value = String(savedUi.geometry_threshold);
    if (field("geometry-smoothing") && savedUi.geometry_smoothing !== undefined) field("geometry-smoothing").value = String(savedUi.geometry_smoothing);
    if (field("geometry-minimum-area") && savedUi.geometry_minimum_area !== undefined) field("geometry-minimum-area").value = String(savedUi.geometry_minimum_area);
    // ---- Name table (step 4): every region name, editable in one place. ----
    // 16 December 2026: a note under names to check (the same or nearly the
    // same as another name, extra spaces, a small first letter), Enter between
    // the rows and the browser's own spellcheck, which can be turned off.
    const locale = document.documentElement.lang === "nb" ? "nb-NO" : "en-GB";
    const namesBody = field("names-table-body");
    const nameRows = new Map();
    const nameKey = (value) => String(value || "").trim().toLocaleLowerCase(locale);
    // Letters and digits only, without accents: "Saint-Denis" and "saint denis" fold alike.
    const foldName = (value) => String(value || "").normalize("NFD").replace(/\p{M}/gu, "").toLocaleLowerCase(locale).replace(/[^\p{L}\p{N}]/gu, "");
    // Numbered names ("Sea 2", "Sea 3", "Zone IV") differ on purpose.
    const romanNumber = /^(?=[ivx])x{0,3}(?:ix|iv|v?i{0,3})$/i;
    const withoutNumbers = (value) => foldName(String(value || "").trim().split(/\s+/).map((word) => /^\d+$/.test(word) || romanNumber.test(word) ? "" : word).join(" "));
    const extraSpaces = (value) => /\s{2,}/.test(value) || value !== value.trim();
    const spellcheckBox = field("names-table-spellcheck");
    const spellcheckKey = "envoyatlas-names-spellcheck";
    function setRegionLabel(region) {
        const label = svg.querySelector('[data-label-for="' + region.id + '"]');
        const text = region.name || gettext("(Mangler navn)");
        if (label && !window.mapRegionLabels?.setName(label, text)) label.textContent = text;
        shapes.get(region.id)?.setAttribute("aria-label", region.name || gettext("Region uten navn"));
    }
    function focusRegionOnMap(id) {
        const shape = shapes.get(id), zoom = window.mapZoom?.get(svg);
        if (!shape || !zoom) return;
        const box = shape.getBBox(), pad = Math.max(box.width, box.height) * .6 + 10;
        zoom.restore({viewBox: [box.x - pad, box.y - pad, box.width + 2 * pad, box.height + 2 * pad], panEnabled: zoom.isPanEnabled()});
    }
    // Where two folded names differ by one changed, missing, extra or swapped
    // letter, or -1. A difference in the first letter ("Prussia" and
    // "Russia", "East Sea" and "West Sea") is usually meant and returns 0.
    function oneEditAt(a, b) {
        if (a === b || Math.abs(a.length - b.length) > 1) return -1;
        let i = 0;
        while (i < a.length && i < b.length && a[i] === b[i]) i++;
        if (a.length === b.length) {
            if (a.slice(i + 1) === b.slice(i + 1)) return i;
            return a[i] === b[i + 1] && a[i + 1] === b[i] && a.slice(i + 2) === b.slice(i + 2) ? i : -1;
        }
        const [longer, shorter] = a.length > b.length ? [a, b] : [b, a];
        return longer.slice(i + 1) === shorter.slice(i) ? i : -1;
    }
    // One note per region, the most important first.
    function nameNotes() {
        const notes = new Map();
        const note = (region, value) => { if (!notes.has(region.id)) notes.set(region.id, value); };
        const byKey = new Map(), byFold = new Map();
        const group = (map, key, region) => { const list = map.get(key); if (list) list.push(region); else map.set(key, [region]); };
        let cased = 0, capitals = 0;
        for (const region of regions.values()) {
            const key = nameKey(region.name);
            if (!key) { note(region, {kind: "missing"}); continue; }
            group(byKey, key, region);
            group(byFold, foldName(region.name), region);
            const first = region.name.trim()[0];
            if (first.toLocaleLowerCase(locale) !== first.toLocaleUpperCase(locale)) {
                cased++;
                if (first === first.toLocaleUpperCase(locale)) capitals++;
            }
        }
        for (const list of byKey.values()) {
            if (list.length > 1) for (const region of list) note(region, {kind: "duplicate", other: list.find((item) => item !== region)});
        }
        for (const list of byFold.values()) {
            if (list.length < 2) continue;
            for (const region of list) {
                const other = list.find((item) => nameKey(item.name) !== nameKey(region.name));
                if (other) note(region, {kind: "similar", other});
            }
        }
        // Names one letter apart share a name with one letter removed, so
        // only names in the same group are compared.
        const variants = new Map();
        for (const folded of byFold.keys()) {
            if (folded.length < 5) continue;
            for (let i = -1; i < folded.length; i++) {
                const variant = i < 0 ? folded : folded.slice(0, i) + folded.slice(i + 1);
                const set = variants.get(variant);
                if (set) set.add(folded); else variants.set(variant, new Set([folded]));
            }
        }
        const close = new Map();
        for (const set of variants.values()) {
            if (set.size < 2) continue;
            const list = Array.from(set);
            for (let x = 0; x < list.length; x++) for (let y = x + 1; y < list.length; y++) {
                const a = list[x], b = list[y];
                if (close.get(a) === b || oneEditAt(a, b) <= 0) continue;
                if (withoutNumbers(byFold.get(a)[0].name) === withoutNumbers(byFold.get(b)[0].name)) continue;
                if (!close.has(a)) close.set(a, b);
                if (!close.has(b)) close.set(b, a);
            }
        }
        for (const [folded, other] of close) for (const region of byFold.get(folded)) note(region, {kind: "close", other: byFold.get(other)[0]});
        for (const region of regions.values()) if (region.name?.trim() && extraSpaces(region.name)) note(region, {kind: "spaces"});
        // A small first letter only stands out when nearly every name has a capital.
        if (cased >= 5 && capitals >= cased * .8) {
            for (const region of regions.values()) {
                const first = (region.name || "").trim()[0];
                if (first && first !== first.toLocaleUpperCase(locale)) note(region, {kind: "lowercase"});
            }
        }
        return notes;
    }
    function noteText(note) {
        const name = note?.other ? note.other.name.trim() : "";
        return note?.kind === "duplicate" ? gettext("Samme navn som en annen region.")
            : note?.kind === "similar" ? interpolate(gettext("Nesten likt «%(name)s»."), {name}, true)
            : note?.kind === "close" ? interpolate(gettext("Ligner på «%(name)s»."), {name}, true)
            : note?.kind === "spaces" ? gettext("Ekstra mellomrom.")
            : note?.kind === "lowercase" ? gettext("Starter med liten bokstav.")
            : "";
    }
    function spellcheckOn() {
        try { return window.localStorage.getItem(spellcheckKey) !== "off"; } catch { return true; }
    }
    function showNameRow(id) {
        const item = nameRows.get(id);
        if (!item) return;
        item.row.hidden = false;
        item.input.focus({preventScroll: true});
        item.row.scrollIntoView({block: "nearest"});
        focusRegionOnMap(id);
    }
    function moveBetweenNames(event, row) {
        if (event.key !== "Enter" || event.isComposing || event.altKey || event.ctrlKey || event.metaKey) return;
        event.preventDefault();
        const visible = Array.from(namesBody.rows).filter((item) => !item.hidden);
        const next = visible[visible.indexOf(row) + (event.shiftKey ? -1 : 1)];
        const target = next && nameRows.get(next.dataset.namesRow)?.input;
        if (!target) return;
        target.focus({preventScroll: true});
        target.setSelectionRange(target.value.length, target.value.length);
        next.scrollIntoView({block: "nearest"});
    }
    function buildNamesTable() {
        if (!namesBody || nameRows.size) return;
        const sorted = Array.from(regions.values()).sort((a, b) => nameKey(a.name).localeCompare(nameKey(b.name), locale) || a.id.localeCompare(b.id));
        const fragment = document.createDocumentFragment();
        const spellcheck = spellcheckBox ? spellcheckBox.checked : true;
        let index = 0;
        for (const region of sorted) {
            const row = document.createElement("tr");
            row.dataset.namesRow = region.id;
            const nameCell = document.createElement("td");
            const input = document.createElement("input");
            input.type = "text"; input.maxLength = 100; input.value = region.name || ""; input.autocomplete = "off";
            input.spellcheck = spellcheck;
            input.dataset.namesInput = region.id;
            input.setAttribute("aria-label", interpolate(gettext("Navn på region %(id)s"), {id: region.id}, true));
            input.placeholder = gettext("(Mangler navn)");
            // Typing goes on while a save runs; the next save takes the rest.
            input.addEventListener("input", () => {
                region.name = input.value;
                if (regionId.value === region.id) nameInput.value = region.name;
                setRegionLabel(region);
                markDirty(region, {name: region.name});
                refreshNamesTable(false, true);
            });
            input.addEventListener("focus", () => { if (regionId.value !== region.id) selectRegion(region.id, false); });
            input.addEventListener("keydown", (event) => moveBetweenNames(event, row));
            const note = document.createElement("p");
            note.className = "names-note";
            note.id = "names-note-" + (index++);
            note.hidden = true;
            const noteText = document.createElement("span");
            const noteButton = document.createElement("button");
            noteButton.type = "button"; noteButton.className = "names-note-show"; noteButton.hidden = true;
            noteButton.addEventListener("click", () => showNameRow(noteButton.dataset.regionId));
            note.append(noteText, " ", noteButton);
            input.setAttribute("aria-describedby", note.id);
            nameCell.append(input, note);
            const terrainCell = document.createElement("td");
            terrainCell.className = "names-table-terrain";
            terrainCell.textContent = terrainLabel(region);
            const showCell = document.createElement("td");
            const show = document.createElement("button");
            show.type = "button"; show.className = "button button-secondary"; show.textContent = gettext("Vis");
            show.setAttribute("aria-label", interpolate(gettext("Vis %(id)s på kartet"), {id: region.id}, true));
            show.addEventListener("click", () => { selectRegion(region.id, false); focusRegionOnMap(region.id); });
            showCell.append(show);
            row.append(nameCell, terrainCell, showCell);
            fragment.append(row);
            nameRows.set(region.id, {row, input, terrainCell, note, noteText, noteButton});
        }
        namesBody.replaceChildren(fragment);
    }
    // keepShown: rows stay in view while their names are being typed, even
    // when a correction means they no longer match «Bare navn som bør sjekkes».
    function refreshNamesTable(syncValues = true, keepShown = false) {
        if (!namesBody || currentStep !== 4) return;
        buildNamesTable();
        const notes = nameNotes();
        const filter = nameKey(field("names-table-filter")?.value);
        const checkOnly = Boolean(field("names-table-problems")?.checked);
        let shown = 0, missing = 0, duplicates = 0, check = 0, spaces = 0;
        for (const [id, item] of nameRows) {
            const region = regions.get(id);
            if (!region) continue;
            if (syncValues && document.activeElement !== item.input && item.input.value !== (region.name || "")) item.input.value = region.name || "";
            item.terrainCell.textContent = terrainLabel(region);
            if (region.name?.trim() && extraSpaces(region.name)) spaces++;
            const note = notes.get(id);
            const kind = note?.kind || "";
            if (kind === "missing") missing++;
            else if (kind === "duplicate") duplicates++;
            else if (kind) check++;
            item.row.classList.toggle("has-problem", kind === "missing" || kind === "duplicate");
            item.row.classList.toggle("has-note", Boolean(kind) && kind !== "missing" && kind !== "duplicate");
            item.input.title = kind === "missing" ? gettext("Navnet mangler.") : kind === "duplicate" ? gettext("En annen region har samme navn.") : "";
            const text = kind === "missing" ? "" : noteText(note);
            item.note.hidden = !text;
            item.noteText.textContent = text;
            item.noteButton.hidden = !note?.other;
            if (note?.other) {
                item.noteButton.dataset.regionId = note.other.id;
                item.noteButton.textContent = kind === "duplicate" ? gettext("Vis den andre") : gettext("Vis");
                item.noteButton.setAttribute("aria-label", interpolate(gettext("Vis «%(name)s» i tabellen og på kartet"), {name: note.other.name.trim() || note.other.id}, true));
            }
            item.row.classList.toggle("is-selected", id === regionId.value);
            const matches = (!checkOnly || kind) && (!filter || nameKey(region.name).includes(filter) || id.includes(filter));
            const visible = Boolean(matches || (keepShown && !item.row.hidden));
            item.row.hidden = !visible;
            if (visible) shown++;
        }
        field("names-table-count").textContent = interpolate(gettext("Viser %(shown)s av %(total)s regioner. %(missing)s mangler navn, %(duplicates)s har likt navn som en annen og %(check)s bør sjekkes."),
            {shown, total: regions.size, missing, duplicates, check}, true);
        const fixSpaces = field("names-table-fix-spaces");
        if (fixSpaces) fixSpaces.hidden = !spaces;
    }
    field("names-table-filter")?.addEventListener("input", () => refreshNamesTable(false));
    field("names-table-problems")?.addEventListener("change", () => refreshNamesTable(false));
    field("names-table-fix-spaces")?.addEventListener("click", () => {
        if (busy) return;
        let count = 0;
        for (const region of regions.values()) {
            const name = region.name || "";
            if (!name.trim() || !extraSpaces(name)) continue;
            region.name = name.trim().replace(/\s+/g, " ");
            const item = nameRows.get(region.id);
            if (item) item.input.value = region.name;
            if (regionId.value === region.id) nameInput.value = region.name;
            setRegionLabel(region);
            markDirty(region, {name: region.name});
            count++;
        }
        refreshNamesTable(false, true);
        if (count) reportStatus(interpolate(ngettext("Mellomrom er rettet i ett navn.", "Mellomrom er rettet i %(count)s navn.", count), {count}, true) + " " + unsavedStatus());
    });
    if (spellcheckBox) {
        spellcheckBox.checked = spellcheckOn();
        nameInput.spellcheck = spellcheckBox.checked;
        spellcheckBox.addEventListener("change", () => {
            try { window.localStorage.setItem(spellcheckKey, spellcheckBox.checked ? "on" : "off"); } catch { /* the choice lasts while the page is open */ }
            nameInput.spellcheck = spellcheckBox.checked;
            for (const item of nameRows.values()) item.input.spellcheck = spellcheckBox.checked;
        });
    }
    nameInput.addEventListener("input", () => {
        const item = nameRows.get(regionId.value);
        if (item) item.input.value = nameInput.value;
        refreshNamesTable(false, true);
    });
    // A save redraws the current step too; only a real change of step filters the rows afresh.
    let namesStep = 0;
    window.addEventListener("map-editor:step", (event) => {
        const changed = event.detail?.step !== namesStep;
        namesStep = event.detail?.step;
        refreshNamesTable(true, !changed);
    });
    window.addEventListener("map-editor:selection", () => refreshNamesTable(false, true));
    window.addEventListener("map-editor:saved", () => refreshNamesTable(true, true));

    // ---- Open areas (step 3): a sea or land region with numbered circles. ----
    const openAreaTools = field("open-area-tools");
    const openSlots = field("region-open-slots");
    const openSeaLayer = makeLayer("open-sea", true);
    openSeaLayer.classList.add("open-sea-decor");
    openSeaLayer.setAttribute("aria-hidden", "true");
    function openSlotCount() {
        const count = Math.max(2, Math.min(12, Math.round(Number(openSlots?.value) || 4)));
        if (openSlots) openSlots.value = String(count);
        return count;
    }
    function drawOpenSea(rows) {
        if (!Array.isArray(rows)) return;
        openSeaLayer.replaceChildren();
        for (const slot of rows) {
            const circle = document.createElementNS(namespace, "circle");
            circle.setAttribute("cx", slot.x); circle.setAttribute("cy", slot.y); circle.setAttribute("r", slot.r);
            circle.dataset.openSeaSlot = slot.id;
            circle.classList.toggle("is-land", slot.kind === "land");
            const label = document.createElementNS(namespace, "text");
            label.setAttribute("x", slot.x); label.setAttribute("y", slot.y);
            label.style.fontSize = (slot.r * 1.15) + "px";
            label.textContent = String(slot.index);
            openSeaLayer.append(circle, label);
        }
    }
    function refreshOpenSea() {
        const region = regions.get(regionId.value);
        if (!openAreaTools) return;
        const area = region ? openArea(region) : "";
        openAreaTools.hidden = !area;
        if (!area) return;
        const slots = Number((area === "open_sea" ? region.open_sea : region.open_land)?.slots) || 4;
        openSlots.value = String(slots);
        openSlots.disabled = busy;
        field("open-sea-note").hidden = area !== "open_sea";
        field("open-land-note").hidden = area !== "open_land";
    }
    function changeOpenSlots() {
        const region = regions.get(regionId.value);
        const area = region ? openArea(region) : "";
        if (busy || !area) return;
        const count = openSlotCount();
        if (area === "open_sea") { region.open_sea = {slots: count}; markDirty(region, {open_sea: count}); }
        else { region.open_land = {slots: count}; markDirty(region, {open_land: count}); }
    }
    openSlots?.addEventListener("change", changeOpenSlots);
    window.addEventListener("map-editor:selection", refreshOpenSea);
    window.addEventListener("map-editor:step", refreshOpenSea);
    window.addEventListener("map-editor:saved", (event) => { drawOpenSea(event.detail?.result?.open_sea_slots); refreshOpenSea(); });
    window.addEventListener("map-editor:server-result", (event) => drawOpenSea(event.detail?.open_sea_slots));
    kindInput.addEventListener("change", refreshOpenSea);
    drawOpenSea(JSON.parse(field("open-sea-slot-data")?.textContent || "[]"));

    // The connection inspector uses the existing draft transaction and selection.
    // It never owns geometry, SC placement or wizard navigation.
    window.mapEditorConnections = Object.freeze({
        get selectedId() { return regionId.value; },
        get revision() { return revision; },
        get step() { return currentStep; },
        get hasPendingMetadata() { return dirty.size > 0; },
        selectRegion: (id) => selectRegion(id, false),
        prepare: savedDraft,
        applyServerResult(result) {
            revision = Number(result.revision ?? revision);
            mapData.version = revision;
            for (const updated of result.regions || []) {
                const region = regions.get(updated.id);
                if (region) {
                    if (Array.isArray(updated.coasts) && !updated.coasts.length) delete region.coast_names;
                    Object.assign(region, updated);
                }
            }
            overviewDirty = true;
            if (regions.has(regionId.value)) selectRegion(regionId.value, false);
            else paintRegions();
            refreshOverview();
            window.dispatchEvent(new CustomEvent("map-editor:server-result", {detail: result}));
        },
    });
    window.mapEditorLayout = Object.freeze({
        get selectedId() { return regionId.value; },
        get step() { return currentStep; },
        get coastsReady() { return wizard?.dataset.coastsReady === "true"; },
        prepareCoasts: () => saveDraft(currentStep),
        region: (id) => regions.get(id),
        patch(id, patch) {
            const region = regions.get(id);
            if (!region || busy) return false;
            region.visual ||= {};
            for (const [key, value] of Object.entries(patch)) {
                if (key === "coast_names") region.coast_names = value;
                else if (value === null) delete region.visual[key];
                else region.visual[key] = value;
            }
            markDirty(region, patch);
            return true;
        },
    });
    const initial = field("initial-region")?.value || wizardState.selected_region_id;
    if (initial) selectRegion(initial, false);
    else paintRegions();
    updateStep2Toolbar();
    refreshOverview();
    displayStep(currentStep);
    stateDirty = false;
    reportStatus(autosaveSeconds
        ? interpolate(gettext("Kartutkast · steg %(step)s av 6. Endringer lagres av seg selv når du har stoppet i %(seconds)s sekunder."), {step: currentStep, seconds: autosaveSeconds}, true)
        : interpolate(gettext("Kartutkast · steg %(step)s av 6. Bytt steg eller trykk «Lagre utkast» for å lagre."), {step: currentStep}, true));
})();
