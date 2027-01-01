/* Sluttkontroll gjenbruker editorens lagring og kartmalens forbindelser. */
(() => {
    "use strict";
    const panel = document.getElementById("map-completion");
    const editor = window.mapEditorConnections;
    const svg = document.getElementById("test-map-svg");
    if (!panel || !editor || !svg || panel.dataset.connected) return;
    panel.dataset.connected = "true";
    const field = (name) => document.getElementById("completion-" + name);
    const initial = JSON.parse(document.getElementById("completion-state")?.textContent || "null");
    let completion = initial?.completion || initial || {};
    let result = initial?.report ? initial : null;
    let checkedRevision = result ? editor.revision : null;
    let stale = !result;
    let pending = false;
    let selectedIssue = null;
    let scheduledRefresh = null;
    const namespace = "http://www.w3.org/2000/svg";
    const overlay = document.createElementNS(namespace, "g");
    overlay.dataset.layer = "validation";
    overlay.classList.add("map-decoration", "completion-map-layer");
    overlay.setAttribute("aria-hidden", "true");
    svg.insertBefore(overlay, svg.querySelector('[data-layer="selection"]'));

    function status(message, error = false) {
        field("status").textContent = message;
        field("status").classList.toggle("save-error", error);
    }

    function regionRecords() {
        for (const records of [result?.regions, result?.graph?.regions, result?.report?.regions]) {
            if (Array.isArray(records)) return records.filter((region) => region && typeof region === "object");
        }
        return [];
    }

    function regionIds(issue) {
        const ids = issue.region_ids || issue.source_regions || (issue.region_id ? [issue.region_id] : []);
        return Array.from(new Set((Array.isArray(ids) ? ids : [ids]).map((id) => typeof id === "object" ? id.id || id.region_id : id).filter(Boolean)));
    }

    function pathsFor(issue) {
        const paths = [];
        if (typeof issue.path === "string" && issue.path) paths.push(issue.path);
        else if (Array.isArray(issue.paths)) paths.push(...issue.paths.filter((path) => typeof path === "string"));
        if (!paths.length) for (const id of regionIds(issue)) {
            for (const shape of svg.querySelectorAll("[data-region-id]")) if (shape.dataset.regionId === id) paths.push(shape.getAttribute("d"));
        }
        return paths.filter(Boolean);
    }

    function drawIssue() {
        overlay.replaceChildren();
        if (!selectedIssue || editor.step !== 6) return;
        for (const data of pathsFor(selectedIssue)) {
            const path = document.createElementNS(namespace, "path");
            path.setAttribute("d", data);
            path.setAttribute("fill-rule", "evenodd");
            path.classList.add("completion-problem-path");
            if (selectedIssue.severity === "warning") path.classList.add("completion-problem-warning");
            if (selectedIssue.severity === "proposal") path.classList.add("completion-proposal-path");
            overlay.append(path);
        }
    }

    function showIssue(issue, button) {
        selectedIssue = issue;
        const ids = regionIds(issue);
        if (ids.length) editor.selectRegion(ids[0]);
        panel.querySelectorAll("[data-issue-code]").forEach((item) => item.setAttribute("aria-pressed", String(item === button)));
        drawIssue();
        field("clear-highlight").hidden = !pathsFor(issue).length;
        // Keep the editor's own SVG, zoom and selection handlers intact.
        svg.closest(".map-panel")?.scrollIntoView({block: "start", behavior: "smooth"});
        if (ids.length && /coast|kyst|fleet|fl.te|connection/.test(issue.code || "")) {
            const inspector = document.getElementById("map-connections");
            if (inspector) inspector.open = true;
            if (/coast|kyst/.test(issue.code || "")) document.getElementById("connection-coast-section")?.setAttribute("open", "");
        }
        status(interpolate(issue.severity === "warning" ? gettext("Advarsel: %(message)s") : gettext("Feil: %(message)s"), {message: issue.message}, true));
    }

    function issueList(element, issues, severity, empty) {
        element.replaceChildren();
        for (const raw of issues) {
            const issue = typeof raw === "string" ? {message: raw} : raw;
            const item = document.createElement("li");
            const regionNames = regionRecords().filter((region) => regionIds(issue).includes(region.id)).map((region) => region.name || region.id);
            const message = issue.message || gettext("Uavklart kartproblem.");
            if (pathsFor(issue).length || regionIds(issue).length) {
                const button = document.createElement("button");
                button.type = "button";
                button.className = "completion-issue-button";
                button.dataset.issueCode = issue.code || "map_problem";
                button.dataset.regionIds = JSON.stringify(regionIds(issue));
                button.setAttribute("aria-pressed", "false");
                button.textContent = message;
                const hint = document.createElement("span");
                hint.className = "completion-issue-location";
                hint.textContent = gettext("Vis på kartet") + (regionNames.length ? " · " + regionNames.join(", ") : "");
                button.append(hint);
                button.addEventListener("click", () => showIssue({...issue, severity}, button));
                item.append(button);
            } else item.textContent = message;
            element.append(item);
        }
        if (!issues.length) { const item = document.createElement("li"); item.className = "field-note"; item.textContent = empty; element.append(item); }
    }

    function renderProposals() {
        const proposals = result?.coast_proposals || [];
        field("coast-proposals").hidden = !proposals.length;
        const list = field("coast-list"); list.replaceChildren();
        for (const proposal of proposals) {
            const item = document.createElement("li");
            const region = regionRecords().find((record) => record.id === proposal.region_id);
            const name = proposal.region_name || proposal.name || region?.name || proposal.region_id;
            const names = (proposal.coasts || []).map((coast) => typeof coast === "string" ? coast : coast.id || coast.name);
            const button = document.createElement("button"); button.type = "button";
            button.className = "connection-region-button"; button.textContent = name;
            button.addEventListener("click", () => {
                editor.selectRegion(proposal.region_id);
                const inspector = document.getElementById("map-connections");
                if (inspector) inspector.open = true;
                document.getElementById("connection-coast-section")?.setAttribute("open", "");
                inspector?.scrollIntoView({block: "center", behavior: "smooth"});
            });
            item.append(button, ": " + (names.join(", ") || gettext("Én felles kyst uten ekstra kystvalg")));
            if (proposal.components?.length) {
                const parts = document.createElement("ul");
                for (const component of proposal.components) {
                    const part = document.createElement("li");
                    const show = document.createElement("button"); show.type = "button";
                    show.className = "connection-region-button"; show.dataset.coastCode = component.coast || "";
                    const seas = window.mapShoreSeas(component, (id) => regionRecords().find((record) => record.id === id)?.name || id);
                    show.textContent = (component.coast || gettext("Felles kyst")) + (seas.length ? gettext(" · mot ") + seas.join(", ") : "") + gettext(" · Vis kystdel");
                    show.addEventListener("click", () => {
                        editor.selectRegion(proposal.region_id);
                        selectedIssue = {path: component.path, region_ids: [proposal.region_id], severity: "proposal"};
                        drawIssue(); field("clear-highlight").hidden = false;
                        svg.closest(".map-panel")?.scrollIntoView({block: "start", behavior: "smooth"});
                        status(interpolate(gettext("Forhåndsvisning: %(name)s / %(coast)s. Kystvalget er ikke lagret før kartet fullføres."), {name, coast: component.coast || gettext("Felles kyst")}, true));
                    });
                    part.append(show); parts.append(part);
                }
                item.append(parts);
            }
            list.append(item);
        }
    }

    function render() {
        const errors = result?.report?.errors || [];
        const warnings = result?.report?.warnings || [];
        const fresh = !stale && checkedRevision === editor.revision && !editor.hasPendingMetadata;
        const current = completion.current === true && !editor.hasPendingMetadata;
        field("badge").textContent = current ? interpolate(gettext("Ferdig · versjon %(version)s"), {version: completion.version}, true) : gettext("Utkast");
        field("badge").classList.toggle("is-complete", current);
        field("results").hidden = !result?.report;
        field("check").disabled = pending;
        field("finish").disabled = pending || !fresh || result?.report?.valid !== true || errors.length > 0 || current;
        field("finish").textContent = current ? gettext("Kartet er fullført") : gettext("Fullfør kart");
        field("finish").hidden = current;
        field("done").hidden = !current;
        field("publish").hidden = !current;
        field("setup").hidden = !current || !completion.setup_url;
        if (completion.setup_url) field("setup").href = completion.setup_url;
        field("version-note").textContent = current
            ? gettext("Denne ferdige kartversjonen kan brukes i startoppsett. Senere redigering lager et nytt utkast og endrer ikke den ferdige kopien.")
            : completion.latest_version
                ? interpolate(gettext("Du redigerer et utkast. Ferdig versjon %(version)s beholdes for startoppsett og partier som bruker den."), {version: completion.latest_version}, true)
                : gettext("Fullfør kartet når alle feil er løst. Deretter kan du publisere det eller lage et startoppsett.");
        field("summary").textContent = !result?.report ? gettext("Kontrollen undersøker kartet uten å endre geometrien eller originalbildet.")
            : !fresh ? gettext("Kartet er endret siden siste kontroll. Kontroller på nytt før du fullfører.")
            : errors.length ? interpolate(ngettext("%(count)s feil må løses før kartet kan fullføres.", "%(count)s feil må løses før kartet kan fullføres.", errors.length), {count: errors.length}, true) + " " + interpolate(ngettext("%(count)s advarsel.", "%(count)s advarsler.", warnings.length), {count: warnings.length}, true)
            : current ? gettext("Kartet er godkjent og klart for et separat startoppsett.")
            : gettext("Ingen blokkerende feil.") + " " + interpolate(ngettext("%(count)s advarsel. Du kan fullføre kartet.", "%(count)s advarsler. Du kan fullføre kartet.", warnings.length), {count: warnings.length}, true);
        issueList(field("errors"), errors, "error", gettext("Ingen blokkerende feil."));
        issueList(field("warnings"), warnings, "warning", gettext("Ingen advarsler."));
        renderProposals();
    }

    function setPending(value) {
        pending = value;
        panel.toggleAttribute("aria-busy", value);
        render();
    }

    function scheduleCheck() {
        clearTimeout(scheduledRefresh);
        // Wizard navigation emits its step event before its save finishes.
        // Wait until that transaction has released the editor's busy state.
        scheduledRefresh = setTimeout(() => {
            if (editor.step === 6 && stale && !pending) checkMap();
        }, 0);
    }

    async function checkMap(finish = false) {
        if (pending) return;
        const url = finish ? panel.dataset.completeUrl : panel.dataset.validationUrl;
        if (!url) { status(gettext("Sluttkontrollens adresse mangler. Last editoren på nytt."), true); return; }
        setPending(true);
        status(finish ? gettext("Kontrollerer og lagrer ferdig kartversjon …") : gettext("Kontrollerer kartutkastet …"));
        try {
            if (!(await editor.prepare())) throw new Error(gettext("Kartendringene kunne ikke lagres. Fullføring er avbrutt; redigeringene beholdes."));
            const options = {credentials: "same-origin"};
            if (finish) Object.assign(options, {
                method: "POST",
                headers: {"Content-Type": "application/json", "X-CSRFToken": document.querySelector('#region-form [name="csrfmiddlewaretoken"]').value},
                body: JSON.stringify({revision: editor.revision}),
            });
            const response = await fetch(url, options);
            let received;
            try { received = await response.json(); }
            catch { throw new Error(gettext("Serveren svarte ikke med et gyldig kontrollresultat. Kartet er beholdt.")); }
            if (response.status === 409) stale = true;
            if (received.report) {
                result = received;
                completion = received.completion || completion;
                checkedRevision = Number(received.revision ?? editor.revision);
                stale = !response.ok && response.status === 409;
                selectedIssue = null; overlay.replaceChildren(); field("clear-highlight").hidden = true;
            }
            if (!response.ok) throw new Error(received.error || received.message || gettext("Kartet har feil som må løses før det kan fullføres."));
            if (finish) {
                editor.applyServerResult(received);
                checkedRevision = editor.revision;
                window.dispatchEvent(new CustomEvent("map-editor:saved", {detail: {revision: editor.revision, metadataChanged: true, graph: received.graph}}));
                status(interpolate(gettext("Kartversjon %(version)s er fullført. Velg «Lag startoppsett» for å gå videre."), {version: completion.version ?? editor.revision}, true));
            } else status(received.report?.valid
                ? gettext("Kontrollen er ferdig. Direkte forbindelser og entydige kystforslag lagres når du fullfører kartet.")
                : gettext("Kontrollen er ferdig. Klikk feilene for å finne områdene som må korrigeres."));
        } catch (error) { status((error instanceof TypeError ? gettext("Kan ikke nå serveren. ") : "") + error.message, true); }
        finally { setPending(false); }
    }

    field("check").addEventListener("click", () => checkMap());
    field("finish").addEventListener("click", () => { if (!field("finish").disabled) checkMap(true); });
    field("clear-highlight").addEventListener("click", () => {
        selectedIssue = null; overlay.replaceChildren(); field("clear-highlight").hidden = true;
        panel.querySelectorAll("[data-issue-code]").forEach((button) => button.setAttribute("aria-pressed", "false"));
    });
    window.addEventListener("map-editor:dirty", () => {
        stale = true;
        completion = {...completion, current: false, latest_version: completion.latest_version || completion.version};
        render();
    });
    window.addEventListener("map-editor:step", () => {
        drawIssue();
        if (editor.step === 6 && stale && !pending) scheduleCheck();
    });
    window.addEventListener("map-editor:saved", (event) => {
        if (!event.detail.metadataChanged || pending) return;
        stale = true;
        completion = {...completion, current: false, latest_version: completion.latest_version || completion.version};
        render();
        if (editor.step === 6) scheduleCheck();
    });
    window.addEventListener("map-editor:server-result", (event) => {
        if (pending || checkedRevision === editor.revision) return;
        stale = true;
        completion = event.detail.completion || {...completion, current: false, latest_version: completion.latest_version || completion.version};
        render();
        if (editor.step === 6) scheduleCheck();
    });
    render();
    if (editor.step === 6 && stale) checkMap();
})();
