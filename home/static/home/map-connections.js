/* Kartmalens forbindelser: metadata og forslag, aldri redigering av geometri. */
(() => {
    "use strict";
    const panel = document.getElementById("map-connections");
    const editor = window.mapEditorConnections;
    const svg = document.getElementById("test-map-svg");
    if (!panel || !editor || !svg || panel.dataset.connected) return;
    panel.dataset.connected = "true";
    const field = (id) => document.getElementById("connection-" + id);
    const namespace = "http://www.w3.org/2000/svg";
    const shapes = new Map(Array.from(svg.querySelectorAll("[data-region-id]"), (shape) => [shape.dataset.regionId, shape]));
    let graph = JSON.parse(document.getElementById("connection-graph")?.textContent || "null");
    let pending = false;
    let stale = false;
    let selectedCoast = "";
    let highlightedComponent = "";
    let coastProposal = null;
    const coastEdits = new Map();
    const overlay = document.createElementNS(namespace, "g");
    overlay.dataset.layer = "connections";
    overlay.classList.add("map-decoration", "connection-map-layer");
    svg.insertBefore(overlay, svg.querySelector('[data-layer="selection"]'));

    const regions = () => graph?.regions || [];
    const current = () => regions().find((region) => region.id === editor.selectedId);
    const locations = () => graph?.locations || [];
    const regionName = (id) => regions().find((region) => region.id === id)?.name || id;
    const coastText = (name) => window.mapCoastName?.(name) ?? name;
    const locationName = (location) => location ? regionName(location.region_id) + (location.coast && (regions().find(region => region.id === location.region_id)?.coasts || []).length > 1 ? " / " + coastText(location.coast_name || location.coast) : location.terrain === "sea" ? gettext(" · sjø") : "") : "";
    const fleetLocations = (region) => region?.terrain === "blocked" || region && region.terrain !== "sea" && (region.logical_coast_groups || region.coast_components || []).length > 1 && !(region.coasts || []).length && !region.single_coast_confirmed ? [] : region?.fleet_locations || [];
    const landRegion = (region) => ["land", "coast"].includes(region?.terrain);
    const nodeName = (id) => locationName(locations().find((location) => location.id === id)) || regionName(id);
    const visible = () => panel.open && [3, 4, 6].includes(editor.step);

    function status(message, error = false) {
        field("status").textContent = message;
        field("status").classList.toggle("save-error", error);
    }

    // «Beregn kyster og forbindelser på nytt» above the panel (14 December 2026): one click saves the
    // draft, recalculates and saves, without opening the panel first.
    const quick = field("quick-recompute");
    function quickStatus(message, error = false) {
        const note = field("quick-status");
        if (!note) return;
        note.textContent = message;
        note.classList.toggle("save-error", error);
    }

    function setPending(value) {
        pending = value;
        panel.toggleAttribute("aria-busy", value);
        panel.querySelectorAll("button,input,select").forEach((control) => { control.disabled = value; });
        if (!value) render();
    }

    function options(select, records, selected = select.value, empty = gettext("Velg …")) {
        select.replaceChildren();
        if (!records.length) {
            const option = document.createElement("option");
            option.value = ""; option.textContent = empty; select.append(option);
        }
        for (const record of records) {
            const option = document.createElement("option");
            option.value = record.id; option.textContent = record.label; select.append(option);
        }
        if (records.some((record) => record.id === selected)) select.value = selected;
    }

    function regionButton(id, name) {
        const button = document.createElement("button");
        button.type = "button"; button.className = "connection-region-button";
        button.textContent = name || regionName(id);
        button.addEventListener("click", () => editor.selectRegion(id));
        return button;
    }

    function neighborList(element, entries, empty) {
        element.replaceChildren();
        for (const entry of entries) {
            const item = document.createElement("li");
            item.append(regionButton(entry.region_id || entry.id, entry.label));
            element.append(item);
        }
        if (!entries.length) { const item = document.createElement("li"); item.className = "field-note"; item.textContent = empty; element.append(item); }
    }

    function addOutline(path, kind) {
        if (!path) return;
        const outline = document.createElementNS(namespace, "path");
        outline.setAttribute("d", path); outline.setAttribute("fill-rule", "evenodd");
        outline.classList.add("connection-outline", "connection-outline-" + kind);
        overlay.append(outline);
    }

    function fleetEdges(region) {
        return (region?.fleet_connections || []).filter((edge) => !selectedCoast || edge.from_location === selectedCoast);
    }

    function paint() {
        panel.dataset.coastDraft = String(coastEdits.size > 0);
        overlay.replaceChildren();
        if (!visible()) return;
        const region = current();
        if (!region) return;
        if (field("show-geographic").checked) for (const id of region.geographic_neighbors || []) addOutline(shapes.get(id)?.getAttribute("d"), "geographic");
        if (field("show-army").checked) for (const id of region.army_connections || []) addOutline(shapes.get(id)?.getAttribute("d"), "army");
        if (field("show-fleet").checked) {
            for (const edge of fleetEdges(region)) {
                const destination = regions().find((item) => item.id === edge.region_id);
                const components = (destination?.coast_components || []).filter((component) => component.coast === edge.coast || !edge.coast);
                if (destination?.terrain !== "sea" && components.length) for (const component of components) addOutline(component.path, "fleet-coast");
                else addOutline(shapes.get(edge.region_id)?.getAttribute("d"), "fleet");
            }
            const node = (region.fleet_locations || []).find((location) => location.id === selectedCoast);
            for (const component of region.coast_components || []) if (node && (!node.coast || component.coast === node.coast)) addOutline(component.path, "source-coast");
        }
        if (coastProposal?.regionId === region.id) {
            const names = coastProposal.coasts;
            for (const component of region.coast_components || []) {
                const index = names.indexOf(coastProposal.assignments[component.id]);
                addOutline(component.path, "proposal-" + (index % 6));
            }
        } else if (highlightedComponent) {
            addOutline((region.coast_components || []).find((component) => component.id === highlightedComponent)?.path, "component");
        }
    }

    function renderOverrides(region) {
        const list = field("override-list"); list.replaceChildren();
        const ids = new Set([region?.id, ...(region?.fleet_locations || []).map((location) => location.id)]);
        for (const override of graph?.overrides || []) {
            if (!ids.has(override.from) && !ids.has(override.to)) continue;
            const item = document.createElement("li");
            item.textContent = (override.mode === "army" ? gettext("Hær: ") : gettext("Flåte: ")) + nodeName(override.from) + " ↔ " + nodeName(override.to) + (override.action === "remove" ? gettext(" · fjernet manuelt") : gettext(" · lagt til manuelt"));
            const button = document.createElement("button"); button.type = "button"; button.className = "connection-region-button"; button.textContent = gettext("Til automatisk");
            button.addEventListener("click", () => perform({action: "override", from: override.from, to: override.to, mode: override.mode, operation: "auto"}));
            item.append(" ", button); list.append(item);
        }
    }

    function renderEdgeForm(region) {
        const mode = field("mode").value;
        const from = mode === "army" ? landRegion(region) ? [{id: region.id, label: regionName(region.id)}] : [] : fleetLocations(region).map((location) => ({id: location.id, label: locationName(location)}));
        options(field("from"), from, field("from").value, mode === "fleet" ? gettext("Definer gyldige kyster først") : gettext("Velg en landregion"));
        const source = field("from").value;
        const to = mode === "army" ? regions().filter((item) => landRegion(item) && item.id !== source).map((item) => ({id: item.id, label: regionName(item.id)})) : regions().flatMap(fleetLocations).filter((location) => location.id !== source && location.region_id !== region?.id).map((location) => ({id: location.id, label: locationName(location)}));
        options(field("to"), to, field("to").value, gettext("Ingen gyldige mål"));
        const destination = field("to").value;
        const manual = (graph?.overrides || []).find((override) => override.mode === mode && [override.from, override.to].includes(source) && [override.from, override.to].includes(destination));
        field("edit-note").textContent = source && destination ? nodeName(source) + " ↔ " + nodeName(destination) + (manual ? manual.action === "add" ? gettext(". Lagt til manuelt.") : gettext(". Fjernet manuelt.") : gettext(". Ingen manuell overstyring for dette paret.")) : gettext("Velg en region med riktig terreng og gyldige flåtekyster.");
        field("override-save").disabled = pending || !source || !destination || stale || editor.hasPendingMetadata;
    }

    function renderCoasts(region) {
        const container = field("coast-components");
        container.replaceChildren();
        field("coast-section").hidden = !region || region.terrain !== "coast" && !(region.coasts || []).length;
        const components = region?.coast_components || [];
        const edits = coastEdits.get(region?.id) || {};
        const used = new Set(components.map(component => component.coast).filter(Boolean));
        const defaultCodes = new Map();
        for (const [index, component] of components.entries()) {
            let code = edits[component.id]?.code || component.coast;
            if (!code) {
                code = component.suggested_coast || (region.coasts || []).find(item => !used.has(item));
                if (!code) { let number = index + 1; do { code = "coast" + number++; } while (used.has(code) || (region.coasts || []).includes(code)); }
            }
            used.add(code); defaultCodes.set(component.id, code);
        }
        const singleCoast = new Set(defaultCodes.values()).size === 1;
        const availableCodes = [...new Set([...(region?.coasts || []), ...defaultCodes.values()])];
        for (let number = 1; availableCodes.length < components.length; number++) {
            const candidate = "coast" + number;
            if (!availableCodes.includes(candidate)) availableCodes.push(candidate);
        }
        for (const [index, component] of components.entries()) {
            const row = document.createElement("div"); row.className = "connection-coast-row";
            const label = document.createElement("label"); label.textContent = gettext("Kystdel ") + (index + 1) + " · " + window.mapShoreSeas(component, regionName).join(", ");
            const code = defaultCodes.get(component.id);
            const coastSelect = document.createElement("select");
            coastSelect.dataset.coastComponent = component.id;
            coastSelect.setAttribute("aria-label", gettext("Flåtekyst for kystdel ") + (index + 1));
            options(coastSelect, availableCodes.map(id => ({id, label: singleCoast && id === code ? gettext("Felles kyst") : coastText(region.coast_names?.[id] || id)})), code);
            coastSelect.addEventListener("change", () => {
                const targetCode = coastSelect.value;
                const sibling = Array.from(container.querySelectorAll("input")).find(item => item.dataset.coastId === targetCode);
                coastEdits.set(region.id, {...coastEdits.get(region.id), [component.id]: {code: targetCode, name: sibling?.value || region.coast_names?.[targetCode] || targetCode}});
                field("coast-group-confirm").checked = false;
                coastProposal = null; renderCoasts(region); paint();
                status(gettext("Kystinndelingen er endret på forhåndsvisningen. Kontroller og bekreft før du godtar."));
            });
            const input = document.createElement("input"); input.type = "text"; input.maxLength = 100; input.dataset.componentId = component.id; input.dataset.coastId = code;
            input.hidden = singleCoast;
            input.value = edits[component.id]?.name ?? coastText(region.coast_names?.[code]) ?? coastText(component.coast_name || component.suggested_coast_name || gettext("Kystdel ") + (index + 1));
            if (!input.value) input.value = gettext("Kystdel ") + (index + 1);
            input.setAttribute("aria-label", gettext("Visningsnavn for kystdel ") + (index + 1));
            input.addEventListener("input", () => {
                const next = {...coastEdits.get(region.id)};
                for (const sibling of container.querySelectorAll("input")) if (sibling.dataset.coastId === code) {
                    sibling.value = input.value;
                    next[sibling.dataset.componentId] = {code, name: input.value};
                }
                coastEdits.set(region.id, next);
                coastProposal = null; field("coast-confirmation").hidden = true;
                status(gettext("Kystforslaget er ikke lagret. Forhåndsvis og godta, eller avbryt."));
                paint();
            });
            input.addEventListener("focus", () => { highlightedComponent = component.id; paint(); });
            const show = document.createElement("button"); show.type = "button"; show.className = "connection-region-button"; show.textContent = gettext("Vis del");
            show.addEventListener("click", () => { highlightedComponent = component.id; paint(); });
            const identity = document.createElement("small"); identity.className = "field-note"; identity.textContent = gettext("Kystkode: ") + code;
            label.append(coastSelect, input, identity);
            if (component.length <= 1.000001) {
                const warning = document.createElement("small"); warning.className = "field-note";
                warning.textContent = gettext("Svært kort kystkontakt (") + component.length + gettext(" kartpunkt). Undersøk mulig importrest; ingen geometri fjernes automatisk.");
                label.append(warning);
            }
            row.append(label, show); container.append(row);
        }
        field("coast-note").textContent = region?.terrain !== "coast" && (region?.coasts || []).length ? gettext("Regionen er blitt innland eller sjø, men har lagrede flåtekyster. Fjern dem med en eksplisitt bekreftelse. Gamle forbindelser beholdes som konflikter til de korrigeres.") : !components.length ? gettext("Denne regionen har ingen geografisk kyst mot en definert sjøregion. Tving kyst lager ikke en sjøgrense.") : region.ambiguous_island_coasts?.length ? gettext("En øydel har nye eller tvetydige flåtemål. Velg hvilken spillmessig kyst den tilhører, eller behold den separat. Bekreft kartregelen hvis én flåte skal få bruke ulike forbindelser.") : region.coasts?.length ? gettext("Du kan endre kystnavn eller forhåndsvise sammenslåing av øykyster her.") : region.logical_coast_groups?.length === 1 && components.length > 1 ? gettext("Disse fysiske øydelene deler allerede én spillmessig flåtekyst. Ingen ekstra kyst må velges ved plassering. Du kan gi den felles kysten et navn hvis ønskelig.") : components.length > 1 ? gettext("Reelle kystskiller beholdes. Velg lesbare navn, for eksempel Nordkysten og Sørkysten.") : gettext("Én sammenhengende kyst trenger ingen inndeling selv om den grenser mot flere sjøregioner. Du kan gi den et navn hvis ønskelig.");
        if (singleCoast && region?.terrain === "coast" && !region.ambiguous_island_coasts?.length) field("coast-note").textContent = gettext("Denne regionen har én spillbar flåtekyst. Den trenger ikke eget navn, og det vises ikke noe kystnavn på kartet.");
        field("coast-suggest").hidden = !region || !!region.ambiguous_island_coasts?.length || (region.logical_coast_groups || []).length >= components.length;
        field("coast-suggest").disabled = pending || stale || editor.hasPendingMetadata;
        field("coast-preview").disabled = pending || !components.length || stale || editor.hasPendingMetadata;
        field("coast-clear").hidden = !region || region.terrain === "coast" || !(region.coasts || []).length;
        field("coast-clear").disabled = pending || stale || editor.hasPendingMetadata;
        field("coast-cancel").disabled = pending;
        field("coast-confirmation").hidden = !coastProposal || coastProposal.regionId !== region?.id;
    }

    function renderDiagnostics() {
        field("conflicts").replaceChildren();
        for (const conflict of graph?.conflicts || []) {
            const item = document.createElement("li");
            // The region name says at once where each problem is.
            item.textContent = (conflict.region_id ? regionName(conflict.region_id) + ": " : "") + (conflict.message || String(conflict));
            if (conflict.region_id) item.append(" ", regionButton(conflict.region_id, gettext("Vis region")));
            if (conflict.code === "stale_coast_components") {
                // One click re-attaches the coasts where the answer is clear.
                const repair = document.createElement("button"); repair.type = "button"; repair.className = "connection-region-button";
                repair.textContent = gettext("Koble kystene på nytt");
                repair.disabled = pending || stale || editor.hasPendingMetadata;
                repair.addEventListener("click", () => perform({action: "recompute"}));
                item.append(" ", repair);
            }
            if (conflict.from && conflict.to && ["army", "fleet"].includes(conflict.mode)) {
                item.append(" · " + nodeName(conflict.from) + " ↔ " + nodeName(conflict.to) + " ");
                const correction = document.createElement("button"); correction.type = "button"; correction.className = "connection-region-button";
                const authored = conflict.code === "invalid_authored_connection";
                correction.textContent = authored ? gettext("Fjern denne forbindelsen") : gettext("Fjern manuell overstyring");
                correction.addEventListener("click", () => perform({action: "override", from: conflict.from, to: conflict.to, mode: conflict.mode, operation: authored ? "remove" : "auto"}));
                item.append(correction);
            }
            field("conflicts").append(item);
        }
        if (!(graph?.conflicts || []).length) { const item = document.createElement("li"); item.textContent = gettext("Ingen uavklarte forbindelseskonflikter."); field("conflicts").append(item); }
        field("warnings").replaceChildren();
        for (const warning of graph?.warnings || []) { const item = document.createElement("li"); item.textContent = (warning.region_id ? regionName(warning.region_id) + ": " : "") + (warning.message || String(warning)); field("warnings").append(item); }
        const exportReady = graph?.export_ready === true && !stale && !editor.hasPendingMetadata;
        field("export").hidden = !exportReady;
        field("export-note").textContent = exportReady ? gettext("Eksporten inneholder kartregler og forbindelser. Startoppsett, land og enheter velges separat.") : stale || editor.hasPendingMetadata ? gettext("Lagre terrengendringer før du kontrollerer og eksporterer forbindelser.") : (graph?.export_errors || []).join(" ") || gettext("Fullfør kartet og løs feil i flater og forbindelser før nedlasting.");
    }

    function render() {
        const region = current();
        options(field("region"), regions().map((item) => ({id: item.id, label: (item.name || item.id) + " · " + {land: gettext("Land"), coast: gettext("Kyst"), sea: gettext("Sjø"), blocked: gettext("Blokkert")}[item.terrain]})), editor.selectedId, gettext("Velg en region på kartet"));
        // With no map selection the select must not silently choose a source.
        if (!region && field("region").options.length && field("region").options[0].value) {
            const empty = document.createElement("option"); empty.value = ""; empty.textContent = gettext("Velg en region"); field("region").prepend(empty); field("region").value = "";
        }
        field("selected-summary").textContent = (region ? regionName(region.id) + " · " + (region.geographic_neighbors || []).length + gettext(" geografiske naboer, ") + (region.army_connections || []).length + gettext(" hærforbindelser.") + (region.terrain === "blocked" ? gettext(" Blokkert område: ingen hær- eller flåteforbindelser. Geografiske naboer er bare en kontroll av felles grenser.") : "") : gettext("Velg en region for å undersøke forbindelsene.")) + (graph?.saved === false ? gettext(" Forslagene er ikke lagret ennå. «Beregn forslag på nytt» lagrer dem i kartmalen.") : "");
        neighborList(field("geographic-list"), (region?.geographic_neighbors || []).map((id) => ({id})), gettext("Ingen felles grense med positiv lengde."));
        neighborList(field("army-list"), (region?.army_connections || []).map((id) => ({id})), gettext("Ingen direkte hærforbindelser."));
        const nodes = fleetLocations(region);
        if (!nodes.some((location) => location.id === selectedCoast)) selectedCoast = nodes[0]?.id || "";
        options(field("inspect-coast"), nodes.map((location) => ({id: location.id, label: locationName(location)})), selectedCoast, gettext("Ingen gyldig sjø / flåtekyst"));
        field("inspect-coast").disabled = pending || nodes.length < 2;
        neighborList(field("fleet-list"), fleetEdges(region).map((edge) => ({region_id: edge.region_id, label: nodeName(edge.to)})), region?.terrain !== "sea" && (region?.coast_components || []).length > 1 && !nodes.length ? gettext("Separate kyster må defineres først.") : gettext("Ingen direkte flåteforbindelser fra dette stedet."));
        renderEdgeForm(region); renderOverrides(region); renderCoasts(region); renderDiagnostics(); paint();
    }

    async function request(payload = null) {
        const options = payload ? {method: "POST", credentials: "same-origin", headers: {"Content-Type": "application/json", "X-CSRFToken": document.querySelector('#region-form [name="csrfmiddlewaretoken"]').value}, body: JSON.stringify({revision: editor.revision, ...payload})} : {credentials: "same-origin"};
        const response = await fetch(panel.dataset.url, options);
        let result;
        try { result = await response.json(); } catch { throw new Error(gettext("Serveren ga ikke et gyldig svar. De lagrede kartdataene beholdes.")); }
        if (!response.ok) throw new Error(result.error || result.message || gettext("Forbindelsene kunne ikke lagres."));
        return result;
    }

    async function refreshGraph() {
        if (pending || !panel.dataset.url) return;
        setPending(true);
        try {
            if (!(await editor.prepare())) throw new Error(gettext("Lagre kartutkastet før du kontrollerer forbindelsene."));
            const result = await request();
            graph = result.graph; stale = false; editor.applyServerResult(result);
            status(gettext("Forbindelsene er kontrollert mot det lagrede kartet."));
        } catch (error) { status(error.message, true); }
        finally { setPending(false); }
    }

    async function perform(payload) {
        if (pending || !panel.dataset.url) return false;
        setPending(true); status(gettext("Lagrer forbindelser …"));
        try {
            const draft = await editor.prepare();
            if (!draft) throw new Error(gettext("Lagre kartutkastet før du endrer forbindelsene."));
            const result = await request(payload);
            // That save may already have prepared the coasts, so its messages belong here too.
            result.repaired_coasts = [...(draft.repaired_coasts || []), ...(result.repaired_coasts || [])];
            graph = result.graph; stale = false; editor.applyServerResult(result);
            if (payload.action === "define_coasts") { coastEdits.delete(payload.region_id); coastProposal = null; highlightedComponent = ""; }
            const repaired = result.repaired_coasts;
            for (const item of repaired) coastEdits.delete(item.region_id);
            status(repaired.length ? repaired.map((item) => item.message).join(" ") : gettext("Forbindelsesvalg lagret i kartmalen. Manuelle valg beholdes ved ny beregning."));
            if (repaired.length) render();
            return result;
        } catch (error) { status(error.message, true); return false; }
        finally { setPending(false); }
    }

    field("region").addEventListener("change", (event) => editor.selectRegion(event.target.value));
    for (const kind of ["geographic", "army", "fleet"]) field("show-" + kind).addEventListener("change", paint);
    field("inspect-coast").addEventListener("change", (event) => { selectedCoast = event.target.value; paint(); render(); });
    field("mode").addEventListener("change", () => renderEdgeForm(current()));
    field("from").addEventListener("change", () => renderEdgeForm(current()));
    field("to").addEventListener("change", () => renderEdgeForm(current()));
    field("override-form").addEventListener("submit", (event) => {
        event.preventDefault();
        if (!field("override-save").disabled) perform({action: "override", from: field("from").value, to: field("to").value, mode: field("mode").value, operation: field("action").value});
    });
    field("recompute").addEventListener("click", () => perform({action: "recompute"}));
    quick?.addEventListener("click", async () => {
        if (pending || quick.disabled) return;
        quick.disabled = true;
        quickStatus(gettext("Beregner kyster og forbindelser …"));
        try {
            const result = await perform({action: "recompute"});
            if (!result) { quickStatus(field("status").textContent, true); return; }
            const count = (graph?.conflicts || []).length;
            const repaired = result.repaired_coasts.map((item) => item.message).join(" ");
            if (count) {
                quickStatus(interpolate(ngettext("Beregnet og lagret. %(count)s konflikt må løses. Se listen i «Naboer og bevegelsesforbindelser».",
                    "Beregnet og lagret. %(count)s konflikter må løses. Se listen i «Naboer og bevegelsesforbindelser».", count), {count}, true), true);
                panel.open = true;
                field("diagnostics").scrollIntoView({block: "nearest", behavior: "smooth"});
            } else {
                quickStatus(gettext("Kyster og forbindelser er beregnet på nytt og lagret. Ingen konflikter.") + (repaired ? " " + repaired : ""));
            }
        } finally { quick.disabled = false; }
    });
    field("coast-preview").addEventListener("click", () => {
        const region = current(); if (!region || field("coast-preview").disabled) return;
        const inputs = Array.from(field("coast-components").querySelectorAll("input"));
        const assignments = Object.fromEntries(inputs.map(input => [input.dataset.componentId, input.dataset.coastId]));
        const names = Object.fromEntries(inputs.map(input => [input.dataset.coastId, input.value.trim()]));
        if (Object.values(names).some((value) => !value)) { status(gettext("Gi alle kystdelene et visningsnavn før du forhåndsviser."), true); return; }
        if (new Set(Object.values(names).map(name => name.toLocaleLowerCase())).size !== Object.keys(names).length) { status(gettext("Gi separate kyster ulike visningsnavn."), true); return; }
        const assigned = new Set(Object.values(assignments));
        const coasts = [...(region.coasts || []).filter(code => assigned.has(code)), ...assigned].filter((code, index, codes) => codes.indexOf(code) === index);
        coastProposal = {regionId: region.id, coasts, assignments, names};
        coastEdits.set(region.id, Object.fromEntries(inputs.map(input => [input.dataset.componentId, {code: input.dataset.coastId, name: input.value.trim()}])));
        const counts = new Map(coasts.map((coast) => [coast, Object.values(assignments).filter((value) => value === coast).length]));
        field("coast-summary").replaceChildren();
        for (const [index, coast] of coasts.entries()) {
            const seas = new Set((region.coast_components || []).filter((component) => assignments[component.id] === coast).flatMap((component) => window.mapShoreSeas(component, regionName)));
            const item = document.createElement("li"); item.className = "connection-proposal-color-" + (index % 6); item.textContent = interpolate(ngettext("%(region)s / %(coast)s (ID: %(id)s) · %(count)s kystdel · mot %(seas)s", "%(region)s / %(coast)s (ID: %(id)s) · %(count)s kystdeler · mot %(seas)s", counts.get(coast)), {region: regionName(region.id), coast: names[coast], id: coast, count: counts.get(coast), seas: Array.from(seas).join(", ")}, true); field("coast-summary").append(item);
        }
        const grouped = Array.from(counts.values()).some((count) => count > 1);
        const expandsReach = coasts.some(coast => new Set((region.coast_components || []).filter(component => assignments[component.id] === coast).map(component => component.logical_group || component.id)).size > 1);
        if (expandsReach && !field("coast-group-confirm").checked) { coastProposal = null; field("coast-confirmation").hidden = true; status(gettext("Bekreft uttrykkelig at deler med ulike flåtemuligheter skal brukes av én flåte. Ellers velger du ulike flåtekyster."), true); paint(); return; }
        coastProposal.allowDisconnected = expandsReach;
        const removed = (region.coasts || []).filter(code => !coasts.includes(code));
        if (removed.length) {
            const item = document.createElement("li"); item.textContent = gettext("Kyst-ID-er som tas ut av denne kartmalen: ") + removed.join(", ") + gettext(". Egne forbindelser til dem vises som konflikter og må korrigeres. Lagrede startoppsett og partier beholder sin låste kartversjon.");
            field("coast-summary").append(item);
        }
        if (expandsReach) {
            const item = document.createElement("li"); item.textContent = gettext("Bekreftet kartregel: En flåte kan bruke alle forbindelsene ved deler med samme flåtekyst. Dette kan modellere en kanal og skal ikke brukes for å skjule feil i geometrien.");
            field("coast-summary").append(item);
        } else if (grouped) {
            const item = document.createElement("li"); item.textContent = gettext("Øydelene deler en entydig hovedkyst. Dette gir ingen nye direkte flåtemål; sjøen mellom polygonene og ekte kystskiller beholdes.");
            field("coast-summary").append(item);
        }
        field("coast-confirmation").hidden = false;
        status(gettext("Forhåndsvisning. Kartmalen er ikke endret. Kontroller de fargede kystdelene før du godtar.")); paint();
    });
    field("coast-suggest").addEventListener("click", () => {
        const region = current(); if (!region || field("coast-suggest").disabled) return;
        coastEdits.set(region.id, Object.fromEntries((region.coast_components || []).map(component => [component.id, {code: component.suggested_coast, name: component.suggested_coast_name}])));
        field("coast-group-confirm").checked = false;
        coastProposal = null; renderCoasts(region);
        field("coast-preview").click();
    });
    field("coast-cancel").addEventListener("click", () => { const region = current(); if (region) coastEdits.delete(region.id); coastProposal = null; highlightedComponent = ""; field("coast-group-confirm").checked = false; render(); status(gettext("Kystforslaget er avbrutt. Lagrede forbindelser er beholdt.")); });
    field("coast-clear").addEventListener("click", () => {
        const region = current(); if (!region || field("coast-clear").disabled) return;
        coastProposal = {regionId: region.id, coasts: [], assignments: {}, names: {}};
        const item = document.createElement("li"); item.textContent = gettext("Fjerner kystnavnene ") + region.coasts.join(", ") + gettext(" fra ") + regionName(region.id) + gettext(". Forbindelser til disse navnene vil bli vist som konflikter og må korrigeres manuelt.");
        field("coast-summary").replaceChildren(item); field("coast-confirmation").hidden = false;
        status(gettext("Forslag om å fjerne gamle kystdefinisjoner. Kartmalen er ikke endret før du godtar.")); paint();
    });
    field("coast-accept").addEventListener("click", () => {
        if (!coastProposal || coastProposal.regionId !== current()?.id) return;
        perform({action: "define_coasts", region_id: coastProposal.regionId, coasts: coastProposal.coasts, assignments: coastProposal.assignments, coast_names: coastProposal.names, allow_disconnected: coastProposal.allowDisconnected === true});
    });
    panel.addEventListener("toggle", () => { if (visible() && (!graph || stale)) refreshGraph(); else paint(); });
    window.addEventListener("map-editor:selection", () => { selectedCoast = ""; highlightedComponent = ""; field("coast-group-confirm").checked = false; render(); });
    window.addEventListener("map-editor:step", () => paint());
    window.addEventListener("map-editor:dirty", () => { stale = true; render(); status(gettext("Terreng eller navn er endret. Lagre utkast for å beregne og kontrollere forbindelsene.")); quickStatus(gettext("Kartet er endret. Trykk knappen for å beregne kyster og forbindelser på nytt.")); });
    window.addEventListener("map-editor:saved", (event) => {
        if (event.detail.graph) { graph = event.detail.graph; stale = false; render(); return; }
        if (!event.detail.metadataChanged) return;
        stale = true; render();
        if (visible() && !pending) setTimeout(refreshGraph, 0);
    });
    window.addEventListener("map-editor:server-result", event => {
        if (!event.detail?.graph) return;
        graph = event.detail.graph; stale = false; render();
    });
    window.addEventListener("beforeunload", (event) => { if (coastEdits.size) { event.preventDefault(); event.returnValue = ""; } });
    render();
})();
