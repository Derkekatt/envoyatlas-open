(() => {
    "use strict";
    let requestPending = false;
    const MERGES = ["merge", "attach", "merge_many", "attach_many", "merge_amphibious"];
    const dataScriptIds = ["geometry-map-data", "geometry-candidate-data", "geometry-island-part-data", "geometry-neighbor-data", "geometry-selection-data"];

    async function updateDraft(submittedForm, capture, title = gettext("Oppdaterer kartkopien")) {
        if (requestPending) return false;
        document.getElementById("geometry-preview-svg")?.dispatchEvent(new Event("geometry:before-update"));
        const ui = capture();
        const payload = new FormData(submittedForm);
        const main = document.querySelector(".geometry-review-page");
        payload.set("draft_revision", main.dataset.draftRevision || "0");
        requestPending = true;
        main.setAttribute("aria-busy", "true");
        const previouslyDisabled = new Map(Array.from(main.querySelectorAll("button, input, select"), (input) => [input, input.disabled]));
        previouslyDisabled.forEach((_, input) => { input.disabled = true; });
        document.getElementById("geometry-request-status").textContent = gettext("Oppdaterer kartkopien …");
        const progress = window.serverProgress?.start(title, {expected: Number(submittedForm.dataset.progressExpected) || 8});
        const restore = () => {
            requestPending = false;
            previouslyDisabled.forEach((disabled, input) => { input.disabled = disabled; });
            main.removeAttribute("aria-busy");
        };
        try {
            progress?.phase("work", gettext("Serveren beregner den nye kartkopien …"));
            const response = await fetch(submittedForm.getAttribute("action"), {method: "POST", body: payload, headers: {Accept: "application/json", "X-Requested-With": "XMLHttpRequest"}, credentials: "same-origin"});
            let result = await response.json();
            let ok = response.ok;
            if (response.status === 202 && result.job_url && window.serverProgress) {
                // The public server runs heavy map calculations in a queue.
                // Stay on this page, follow the job and then load its result.
                progress?.phase("queue", gettext("Beregningen er lagt i kø …"));
                const final = await window.serverProgress.followJob(result.job_url, progress);
                if (final.status !== "succeeded" || !final.result_url) {
                    ok = false;
                    result = {error: final.message};
                } else {
                    progress?.phase("load", gettext("Henter den oppdaterte kartkopien …"));
                    const page = await fetch(final.result_url, {headers: {Accept: "text/html"}, credentials: "same-origin", cache: "no-store"});
                    if (!page.ok) throw new Error(gettext("Kartkopien manglet i svaret fra serveren."));
                    result = {html: await page.text()};
                }
            } else if (ok && result.redirect_url && !result.html) {
                progress?.done(gettext("Ferdig. Åpner kartet …"));
                window.location.assign(result.redirect_url);
                return true;
            }
            progress?.phase("load", gettext("Tegner den oppdaterte kartkopien …"));
            if (result.html) {
                const incoming = new DOMParser().parseFromString(result.html, "text/html");
                const nextMain = incoming.querySelector(".geometry-review-page");
                if (!nextMain) throw new Error(gettext("Kartkopien manglet i svaret fra serveren."));
                window.mapZoom?.destroy(document.getElementById("geometry-preview-svg"));
                main.replaceWith(document.importNode(nextMain, true));
                for (const id of dataScriptIds) {
                    const next = incoming.getElementById(id);
                    const current = document.getElementById(id);
                    if (next && current) current.replaceWith(document.importNode(next, true));
                }
                if (result.revision !== undefined) document.querySelector(".geometry-review-page").dataset.draftRevision = result.revision;
                requestPending = false;
                // A rejected split keeps the drawn line, so it can be adjusted.
                ui.succeeded = ok;
                initialize(ui);
            } else {
                restore();
            }
            const status = document.getElementById("geometry-request-status");
            status.textContent = ok ? gettext("Kartkopien er oppdatert. Fortsett å redigere; det lagrede kartet endres først når du godtar hele utkastet.") : result.error || gettext("Endringen ble avvist. Kartkopien er beholdt; kontroller meldingen og prøv igjen.");
            status.classList.toggle("geometry-inline-error", !ok);
            if (ok) progress?.done(gettext("Kartkopien er oppdatert."));
            else progress?.fail(result.error || gettext("Endringen ble avvist. Kartkopien er beholdt."));
            return ok;
        } catch (error) {
            restore();
            const status = document.getElementById("geometry-request-status");
            status.textContent = gettext("Kunne ikke hente oppdatert kartkopi. Valgene er beholdt. Prøv igjen eller last siden på nytt for å se siste utkast.");
            status.classList.add("geometry-inline-error");
            progress?.fail(status.textContent);
            return false;
        }
    }

    function initialize(retained = null) {
    const svg = document.getElementById("geometry-preview-svg");
    const form = document.getElementById("geometry-operation-form");
    const data = document.getElementById("geometry-map-data");
    if (!svg || !form || !data) return;
    const field = (id) => document.getElementById(id);
    const parse = (id, fallback) => {
        const text = field(id)?.textContent;
        return text ? JSON.parse(text) || fallback : fallback;
    };
    const mapData = JSON.parse(data.textContent);
    const regions = new Map((mapData.regions || []).map((region) => [region.id, region]));
    const candidates = new Map(parse("geometry-candidate-data", []).map((candidate) => [candidate.id, candidate]));
    const islandParts = new Map(parse("geometry-island-part-data", []).map((part) => [part.id, part]));
    const suggestions = new Map(parse("geometry-neighbor-data", []).map((suggestion) => [suggestion.source_id, suggestion]));
    const sourceChoice = field("geometry-source");
    const targetChoice = field("geometry-target");
    const actionChoice = field("geometry-action");
    const sourceOutline = field("geometry-source-outline");
    const targetOutline = field("geometry-target-outline");
    const candidateRows = Array.from(document.querySelectorAll("#geometry-unassigned-list .geometry-candidate-row"));
    const sourceParts = () => {
        const value = sourceChoice.value;
        const colon = value.indexOf(":");
        return {kind: colon < 0 ? "" : value.slice(0, colon), id: colon < 0 ? "" : value.slice(colon + 1)};
    };
    const regionPath = (id) => svg.querySelector('[data-region-id="' + id + '"]');
    const candidatePath = (id) => svg.querySelector('[data-candidate-id="' + id + '"]');
    const kindOf = (region) => region?.region_kind || (["sea", "blocked"].includes(region?.terrain) ? region.terrain : "land");
    const terrainName = (terrain) => ({land: gettext("Land"), coast: gettext("Kyst"), sea: gettext("Sjø"), blocked: gettext("Blokkert")}[terrain] || gettext("ikke klassifisert"));
    let selection;
    // «Del i to»: points of the drawn line in map coordinates.
    let splitLayer = null;
    let splitPoints = [];
    let splitHover = null;
    let splitSourceId = "";
    let splitActive = false;
    if (retained?.split && !retained.succeeded && regions.has(retained.split.source)) {
        splitSourceId = retained.split.source;
        splitPoints = retained.split.points;
    }
    let lastCandidateAction = retained?.candidateAction || "";
    let previousPartId = retained?.selection?.part_id || "";
    const selectedRegions = () => {
        const chosen = selection?.snapshot();
        return chosen?.mode === "regions" && sourceParts().kind !== "candidate" ? chosen.ids.map((id) => regions.get(id)).filter(Boolean) : [];
    };
    const selectedCandidates = () => selection?.snapshot().mode === "candidates" ? selection.snapshot().candidate_ids.map((id) => candidates.get(id)).filter(Boolean) : [];

    function referencesTo(id) {
        let connections = 0;
        let other = 0;
        function visit(value, path) {
            if (value === id) {
                if (path.startsWith("connections.")) connections++;
                else other++;
            } else if (Array.isArray(value)) value.forEach((item, index) => visit(item, path + "." + index));
            else if (value && typeof value === "object") Object.entries(value).forEach(([key, item]) => visit(item, path + "." + key));
        }
        for (const [key, value] of Object.entries(mapData)) {
            if (key !== "regions") visit(value, key);
        }
        return {connections, other};
    }

    function updateOperation() {
        const source = sourceParts();
        const part = source.kind === "part" ? islandParts.get(source.id) : null;
        const groupedPart = Boolean(part && Number(part.part_count ?? 2) > 1);
        const actualSourceId = part?.source_id || source.id;
        const sourceRegion = regions.get(actualSourceId);
        const target = regions.get(targetChoice.value);
        const selected = selectedRegions();
        const candidateSelection = selectedCandidates();
        const allSurrounded = candidateSelection.length > 0 && candidateSelection.every((candidate) => regions.has(candidate.enclosing_target_id));
        const batch = selected.length > 1 && source.kind === "region";
        const kinds = new Set(selected.map(kindOf));
        const blockedSelected = part ? sourceRegion?.terrain === "blocked" : kinds.has("blocked");
        const mixedBlocked = kinds.has("blocked") && kinds.size > 1;
        const mixedTerrain = kinds.size > 1;
        // Land and sea together can become one amphibious region (21 Dec 2026).
        const landAndSea = batch && kinds.has("land") && kinds.has("sea") && !kinds.has("blocked");
        const sourceKind = kindOf(sourceRegion);
        const allowed = candidateSelection.length ? [...(allSurrounded ? ["assign_surrounded"] : []), "assign_many", ...(candidateSelection.length === 1 ? ["recover", "remove"] : [])]
            : part ? (blockedSelected ? [] : [...(groupedPart ? ["transfer_part", "detach_part"] : []), ...(["land", "coast"].includes(sourceRegion?.terrain) ? [groupedPart ? "remove_part" : "remove"] : [])])
            : !sourceRegion || mixedBlocked ? []
            : batch ? ["merge_many", ...(landAndSea ? ["merge_amphibious"] : []), ...(mixedTerrain ? [] : ["attach_many"])]
            : ["merge", "attach", ...(sourceKind === "land" ? ["remove"] : []), ...(sourceKind !== "blocked" ? ["split_region"] : [])];
        if (candidateSelection.length && !allowed.includes(actionChoice.value) && allowed.includes(lastCandidateAction)) actionChoice.value = lastCandidateAction;
        for (const option of actionChoice.options) { option.hidden = !allowed.includes(option.value); option.disabled = option.hidden; }
        if (!allowed.includes(actionChoice.value)) actionChoice.value = allowed[0] || "";
        if (candidateSelection.length) lastCandidateAction = actionChoice.value;
        actionChoice.hidden = !allowed.length;
        actionChoice.previousElementSibling.hidden = !allowed.length;
        field("geometry-preview-operation").disabled = !allowed.length || requestPending;
        const queueAdd = field("geometry-queue-add");
        if (queueAdd) {
            queueAdd.hidden = !["assign_many", "assign_surrounded"].includes(actionChoice.value) && !(MERGES.includes(actionChoice.value) && allowed.length);
            queueAdd.disabled = requestPending;
        }
        field("geometry-selection-warning").textContent = mixedBlocked && !candidateSelection.length ? gettext("Blokkerte områder kan bare slås sammen med andre blokkerte områder. Fjern dem fra utvalget, eller endre terrenget i steg 3.")
            : part && blockedSelected ? gettext("Blokkerte områder kan ikke deles opp her. Endre terrenget i steg 3 hvis området skal åpnes.")
            : part && !groupedPart && sourceRegion?.terrain === "sea" ? gettext("Dette er sjøregionens eneste del. Velg en region med flere separate deler for å overføre eller skille ut bare én del.")
            : !allowed.length ? gettext("Velg en region, én isolert områdedel eller et ufordelt område for å se handlingene.")
            : candidateSelection.length && !allSurrounded ? gettext("Minst én valgt flate har ikke én entydig omsluttende region. Velg målregion selv; ingen flater tildeles ved bare å velge dem.")
            : mixedTerrain && !candidateSelection.length && actionChoice.value === "merge_amphibious" ? gettext("Landregionen blir målregionen. Sjøen blir vann i den, og hav som bare møttes gjennom dette vannet, er ikke lenger naboer.")
            : mixedTerrain && !candidateSelection.length ? gettext("De valgte regionene har ulikt terreng. Den sammenslåtte regionen får målregionens terreng. Du kan endre det i steg 3.") : "";
        const partsOfSelected = selected.length === 1 ? Array.from(islandParts.values()).filter((item) => item.source_id === selected[0].id).length : 0;
        field("geometry-select-part").hidden = partsOfSelected < 2 || blockedSelected || Boolean(part) || candidateSelection.length > 0;
        const action = actionChoice.value;
        const recover = action === "recover";
        const assigning = ["assign", "assign_many", "assign_surrounded"].includes(action);
        const surrounded = action === "assign_surrounded";
        const transferringPart = action === "transfer_part";
        const detachingPart = action === "detach_part";
        const editingPart = transferringPart || detachingPart;
        const splitting = action === "split_region";
        const creating = recover || detachingPart;
        const merging = ["merge", "attach", "merge_many", "attach_many", "merge_amphibious"].includes(action);
        // A list merge needs one of the selected regions as target: start with the first.
        if (batch && merging && !selected.some((region) => region.id === targetChoice.value) && selected[0]) targetChoice.value = selected[0].id;
        // The amphibious region is always one of the selected land regions.
        if (action === "merge_amphibious" && kindOf(regions.get(targetChoice.value)) !== "land") {
            const land = selected.find((region) => kindOf(region) === "land");
            if (land) targetChoice.value = land.id;
        }
        const removingPart = action === "remove_part";
        const removing = action === "remove" || removingPart;
        field("geometry-source-id").value = source.kind === "region" || part ? actualSourceId : "";
        field("geometry-candidate-id").value = source.kind === "candidate" ? source.id : "";
        field("geometry-part-index").value = part ? part.part_index : "";
        field("geometry-part-index").disabled = !removingPart && !editingPart;
        field("geometry-classification-fields").hidden = !creating;
        field("geometry-target-fields").hidden = recover;
        field("geometry-island-confirmation").hidden = !removing;
        field("geometry-conflicts").hidden = recover || assigning || !allowed.length;
        field("geometry-target-fields").hidden = creating || surrounded || splitting || !allowed.length;
        field("geometry-terrain").required = false;
        field("geometry-terrain").disabled = !recover;
        field("geometry-terrain").value = assigning && target?.terrain === "sea" ? "sea" : "land";
        field("geometry-name").required = creating;
        field("geometry-name").disabled = !creating;
        field("geometry-name").hidden = !creating;
        field("geometry-name").previousElementSibling.hidden = !creating;
        field("geometry-classification-note").textContent = detachingPart ? gettext("Den nye regionen beholder delens land-/sjøvalg. Navn, SC og tilordnede data blir hos kilderegionen; plasseringer på delen kan måtte justeres.") : gettext("Velg land eller sjø for den nye regionen i steg 3 etter at du har godkjent endringen.");
        targetChoice.required = !creating && !surrounded && !splitting && allowed.length > 0;
        targetChoice.disabled = creating || surrounded || splitting || !allowed.length;
        field("confirm-island").required = removing;
        field("confirm-island").disabled = !removing;
        field("confirm-metadata").required = !recover && !assigning && allowed.length > 0;
        field("confirm-metadata").disabled = recover;
        if (assigning) field("confirm-metadata").checked = true;
        field("name-resolution").required = merging;
        field("name-resolution").disabled = !merging;
        field("name-resolution").hidden = !merging;
        field("name-resolution").previousElementSibling.hidden = !merging;
        field("name-resolution").querySelector('[value="source"]').hidden = batch;
        field("name-resolution").querySelector('[value="source"]').disabled = batch;
        if (batch && field("name-resolution").value === "source") field("name-resolution").value = "";
        const finalTarget = regions.get(targetChoice.value);
        const targetKind = kindOf(finalTarget || target);
        const anySC = Boolean(sourceRegion?.supply_center || target?.supply_center || selected.some((region) => region.supply_center));
        const hasSC = anySC && targetKind === "land";
        field("sc-resolution").required = merging && hasSC;
        field("sc-resolution").disabled = !merging || !hasSC;
        field("sc-resolution").hidden = !merging || !hasSC;
        field("sc-resolution").previousElementSibling.hidden = !merging || !hasSC;
        if (merging && anySC && !hasSC) field("sc-resolution").value = "none";
        const customName = merging && field("name-resolution").value === "custom";
        field("resolved-name").hidden = !customName;
        field("resolved-name").disabled = !customName;
        field("resolved-name").required = customName;

        const neighborIds = new Set((suggestions.get(actualSourceId)?.neighbors || []).map((item) => item.id));
        for (const option of targetChoice.options) {
            if (!option.value) continue;
            const terrain = option.dataset.terrain;
            const optionKind = ["sea", "blocked"].includes(terrain) ? terrain : "land";
            const blockedRule = (optionKind === "blocked") === (sourceKind === "blocked");
            option.disabled = !allowed.length || (!assigning && (batch ? !selected.some((region) => region.id === option.value)
                : option.value === actualSourceId || (transferringPart ? terrain === "blocked" || !(part.neighbor_ids || []).includes(option.value)
                : removing ? terrain !== "sea"
                : action === "merge" ? !neighborIds.has(option.value) || !blockedRule
                : action === "attach" ? neighborIds.has(option.value) || optionKind !== sourceKind
                : true)));
            option.hidden = option.disabled;
        }
        if (targetChoice.selectedOptions[0]?.disabled) targetChoice.value = "";
        if (merging && !field("name-resolution").value) field("name-resolution").value = "target";
        const targetRegion = regions.get(targetChoice.value);
        const sourceIds = batch ? selected.filter((region) => region.id !== targetChoice.value).map((region) => region.id) : [];
        field("geometry-batch-source-inputs").replaceChildren();
        for (const id of sourceIds) { const input = document.createElement("input"); input.type = "hidden"; input.name = "source_ids"; input.value = id; field("geometry-batch-source-inputs").append(input); }
        field("geometry-batch-candidate-inputs").replaceChildren();
        for (const candidate of candidateSelection) { const input = document.createElement("input"); input.type = "hidden"; input.name = "candidate_ids"; input.value = candidate.id; field("geometry-batch-candidate-inputs").append(input); }
        if (batch) field("geometry-source-id").value = "";
        const shape = source.kind === "candidate" ? candidatePath(source.id) : regionPath(source.id);
        sourceOutline.setAttribute("d", candidateSelection.length ? candidateSelection.map((candidate) => candidatePath(candidate.id)?.getAttribute("d") || "").join(" ") : batch ? sourceIds.map((id) => regionPath(id)?.getAttribute("d") || "").join(" ") : part?.path || shape?.getAttribute("d") || "");
        targetOutline.setAttribute("d", creating || splitting || !allowed.length ? "" : surrounded ? Array.from(new Set(candidateSelection.map((candidate) => candidate.enclosing_target_id)), (id) => regionPath(id)?.getAttribute("d") || "").join(" ") : regionPath(targetChoice.value)?.getAttribute("d") || "");
        const chosen = selection?.snapshot() || {mode: "regions", multi: false, ids: [], part_id: ""};
        field("geometry-selection-inputs").replaceChildren();
        for (const [name, value] of [["selection_mode", chosen.mode], ["multi_select", String(chosen.multi)], ["selected_part_id", chosen.part_id], ...chosen.ids.map((id) => ["selected_region_ids", id]), ...(chosen.candidate_ids || []).map((id) => ["selected_candidate_ids", id])]) {
            const input = document.createElement("input"); input.type = "hidden"; input.name = name; input.value = value; field("geometry-selection-inputs").append(input);
        }

        const suggestion = suggestions.get(source.id);
        // The proposal prefers a neighbour with the same terrain (sea for sea).
        const best = suggestion?.neighbors?.find((item) => item.id === suggestion.suggested_target_id) || suggestion?.neighbors?.[0];
        const bestRegion = best ? regions.get(best.id) : null;
        field("geometry-neighbor-suggestion").textContent = action === "merge" && bestRegion
            ? interpolate(gettext("Forslag: «%(name)s», nabo med samme terreng og lengst felles grense. Listen viser bare naboer. Den valgte regionen går inn i målregionen."), {name: bestRegion.name}, true)
            : action === "merge" ? gettext("Regionen har ingen nabo som den kan slås sammen med.")
            : action === "attach" ? gettext("Velg en region med samme terreng som ikke grenser til den valgte. Delene får samme ID, og området mellom dem beholdes.")
            : batch && merging ? gettext("Målregionen beholder sin ID og sitt terreng. De andre valgte regionene går inn i den.")
            : assigning ? (action === "assign_many" && candidateSelection.length && targetChoice.value && candidateSelection.every((candidate) => candidate.suggested_target_id === targetChoice.value && !candidate.certain_target_id)
                ? gettext("Forslag: målet har lengst felles grense med flatene. Kontroller det, eller velg en annen region. ") : "") + gettext("Målregionens terreng gjelder for flatene. Dens navn, ID, SC og kystoverstyring beholdes. Ekte sjøhull og andre regioner fylles ikke.")
            : transferringPart ? part.enclosing_target_id ? interpolate(gettext("«%(name)s» omslutter hele delen og er foreslått som mål. Du kan velge en annen tilgrensende region."), {name: regions.get(part.enclosing_target_id)?.name || part.enclosing_target_name || part.enclosing_target_id}, true) : gettext("Velg en tilgrensende land- eller sjøregion. Bare den valgte delen overføres og får målregionens terreng.")
            : removing ? gettext("Velg sjøregionen som grenser til øya. Er sjøen uklar, må du bekrefte terrengvalget i det lagrede kartet først.") : "";

        const sourceLabel = batch ? sourceIds.map((id) => "«" + regions.get(id).name + "» (" + id + ")").join(", ") : sourceRegion ? "«" + sourceRegion.name + "» (" + actualSourceId + ")" : source.id ? gettext("ufordelt område ") + source.id : gettext("ingen kilde");
        const targetLabel = targetRegion ? "«" + targetRegion.name + "» (" + targetRegion.id + ")" : gettext("ingen målregion");
        field("geometry-conflict-summary").textContent = recover ? "" :
            transferringPart ? interpolate(gettext("Del %(part)s av «%(source)s» (%(area)s kartpiksler, %(terrain)s) overføres til «%(target)s». Delen får målregionens terreng. Resten av kilderegionen beholdes."), {part: Number(part.part_index) + 1, source: sourceRegion.name, area: part.area_pixels, terrain: terrainName(sourceRegion.terrain), target: targetRegion?.name || gettext("ingen målregion")}, true) :
            detachingPart ? interpolate(gettext("Del %(part)s av «%(source)s» skilles ut med en ny region-ID og navnet du velger. Resten av kilderegionen beholder sin ID, sitt navn og sine data."), {part: Number(part.part_index) + 1, source: sourceRegion.name}, true) :
            splitting && sourceRegion ? interpolate(gettext("«%(source)s» deles langs linjen du tegner. «%(first)s» beholder region-ID-en, SC og tilordningene. «%(second)s» blir en ny region med samme terreng, uten SC."), {source: sourceRegion.name || actualSourceId, first: splitNames(sourceRegion)[0], second: splitNames(sourceRegion)[1]}, true) :
            assigning ? gettext("Tilføyd flate: ") + sourceLabel + " (" + (candidates.get(source.id)?.area_pixels || 0) + gettext(" kartpiksler). Målregion: ") + targetLabel + gettext(". Målregionens navn, ID, SC og manuelle kystoverstyring beholdes. Ingen eksisterende region-ID-er forsvinner.") :
            removingPart ? gettext("Bare valgt landdel i ") + sourceLabel + gettext(" erstattes av sjøen i ") + targetLabel + gettext(". De andre landdelene, navnet, region-ID-en og SC-statusen beholdes. Hvis den manuelle SC-plasseringen ligger i den fjernede delen, plasseres merket automatisk i gjenværende land.") :
            removing ? gettext("Kilden ") + sourceLabel + gettext(" forsvinner og erstattes av sjøen i ") + targetLabel + "." + (sourceRegion?.supply_center ? gettext(" Kildens SC og markørplassering slettes.") : "") :
            targetRegion ? interpolate(gettext("%(sources)s går inn i «%(target)s» og forsvinner som egne regioner. «%(target)s» beholder sin ID og sitt terreng (%(terrain)s)."), {
                sources: (batch ? sourceIds : [actualSourceId]).map((id) => "«" + (regions.get(id)?.name || id) + "»").join(", "),
                target: targetRegion.name, terrain: terrainName(targetRegion.terrain)}, true) + " " + (hasSC ? gettext("Velg navn og hvilket SC som beholdes nedenfor.") : gettext("Velg navn nedenfor."))
            : gettext("Velg målregion.");
        const references = batch ? sourceIds.reduce((total, id) => { const counts = referencesTo(id); return {connections: total.connections + counts.connections, other: total.other + counts.other}; }, {connections: 0, other: 0}) : referencesTo(actualSourceId);
        field("geometry-reference-summary").textContent = splitting ? gettext("Naboforbindelser og automatisk kyst beregnes på nytt på kopien. Startoppsett, manuelle forbindelser og andre tilordninger følger delen som beholder region-ID-en.") : editingPart ? gettext("Kilde- og målregionens eksisterende navn, ID-er og SC beholdes. Naboforbindelser og automatisk kyst beregnes på nytt på kopien. Berørte plasseringer, kyster og øvrige referanser kontrolleres; varsler og konflikter vises før hele utkastet godtas.") : assigning ? gettext("Bare den markerte kandidatflaten tilføyes. Felles innvendig grensestrek fjernes; andre regioner og sjøhull beholdes. Geografiske naboforbindelser og automatisk kyst oppdateres på kopien.") : removingPart ? gettext("Referanser til kilderegionens ID beholdes fordi regionen fortsatt finnes. Geografiske naboforbindelser beregnes på nytt etter at øydelen er fjernet.") : source.id
            ? (batch ? gettext("Kildeområdene har ") : gettext("Kilden har ")) + references.connections + gettext(" referanser i naboforbindelser og ") + references.other + gettext(" i øvrige kartdata. Forbindelser oppdateres. Konflikter i startoppsett eller tilordninger blokkerer endringen og vises før godkjenning.")
            : gettext("Velg kilde og mål for å kontrollere berørte data.");
        const descriptions = {
            assign: gettext("Rød kant viser flaten som tilføyes, blå kant viser målregionen. Bare kartkopien oppdateres."),
            assign_many: gettext("Valgte flater får målregionens ID og terreng. Kontroller røde flater og blå målregion før du oppdaterer kopien."),
            assign_surrounded: gettext("Hver flate kombineres med sin omsluttende region som vist nedenfor. Bare de valgte flatene tilføyes; kartkopien oppdateres samlet."),
            transfer_part: gettext("Rød kant viser bare delen som flyttes; blå kant viser målregionen. Land og sjø blandes bare for denne uttrykkelig valgte delen. Oppdater kopien for å forhåndsvise før du godtar hele utkastet."),
            detach_part: gettext("Bare den valgte delen blir en egen region med samme terreng. Hull, sjøen mellom delene og resten av kilderegionen beholdes."),
            recover: source.kind === "candidate" ? gettext("Dette området får en egen stabil ID og et navn. Velg terreng i steg 3 etter at utkastet er godkjent.") : gettext("Velg ett ufordelt område for å lage en egen region."),
            merge: gettext("To regioner med felles grense blir én flate. Grensen mellom dem fjernes. Slik sletter du også en region: den går inn i naboen."),
            attach: gettext("Separate deler med samme terreng får samme region-ID. Området mellom delene beholdes."),
            merge_many: gettext("De valgte regionene blir én region. De må henge sammen gjennom felles grenser. Grensene mellom dem fjernes."),
            merge_amphibious: gettext("Land og sjø blir én kystregion som både hærer og flåter kan bruke, slik som Danmark og Konstantinopel i vanlig Diplomacy. Vannet tegnes fortsatt som vann, med grensen mot land. Skjær først av bare det vannet som skal høre til regionen, med «Del regionen i to»."),
            attach_many: gettext("De valgte delene får samme region-ID. Områdene mellom dem beholdes."),
            remove: gettext("Den valgte øya, inkludert hull og gamle konturlinjer i vektorgeometrien, blir del av sjøregionen. Originalbildet beholdes uendret."),
            split_region: gettext("Endene forlenges selv til nærmeste kant. Delen med SC-merket, ellers den største, beholder region-ID-en. Deler som linjen ikke krysser, følger nærmeste side."),
            remove_part: gettext("Bare den valgte separate øydelen blir del av sjøregionen. Regionens øvrige landdeler og tilordnede data beholdes.")
        };
        field("geometry-operation-description").textContent = descriptions[action] || "";
        const summary = field("geometry-assignment-summary");
        summary.replaceChildren();
        summary.hidden = !assigning;
        if (assigning) for (const candidate of candidateSelection) {
            const destination = surrounded ? regions.get(candidate.enclosing_target_id) : targetRegion;
            const item = document.createElement("li");
            item.textContent = gettext("Flate ") + candidate.id + " → " + (destination ? "«" + destination.name + "» (" + destination.id + ", " + terrainName(destination.terrain) + ")" : gettext("velg målregion"));
            summary.append(item);
        }
        configureConflictChoices(selected, sourceRegion, targetRegion, batch, merging && targetKind === "land");
        updateSplit(splitting && source.kind === "region" && !batch ? sourceRegion : null);
        if (recover && candidates.has(source.id) && !field("geometry-name").value) field("geometry-name").value = gettext("Gjenfunnet område");
    }

    function configureConflictChoices(selected, source, target, batch, merging) {
        const sc = field("sc-resolution");
        const coast = field("coast-resolution");
        const refreshChoices = (input, entries) => {
            const old = input.value;
            input.querySelectorAll('[data-dynamic-choice]').forEach((option) => option.remove());
            for (const entry of entries) { const option = document.createElement("option"); option.value = entry.value; option.textContent = entry.text; option.dataset.dynamicChoice = "true"; input.append(option); }
            input.value = Array.from(input.options).some((option) => option.value === old && !option.disabled) ? old : "";
        };
        const oldSourceSC = sc.querySelector('[value="source"]'); oldSourceSC.hidden = batch; oldSourceSC.disabled = batch;
        refreshChoices(sc, batch ? selected.filter((region) => region.supply_center).map((region) => ({value: "region:" + region.id, text: gettext("Behold SC fra «") + region.name + "» (" + region.id + ")"})) : []);
        const involved = (batch ? selected : [source, target].filter(Boolean)).filter((region) => kindOf(region) === "land");
        const overrides = new Set(involved.map((region) => region.coast_override || (region.terrain === "coast" ? "coast" : "auto")));
        const conflicts = merging && overrides.size > 1;
        field("geometry-coast-conflict").hidden = !conflicts;
        coast.disabled = !merging;
        coast.required = conflicts;
        const sourceOption = coast.querySelector('[value="source"]'); sourceOption.hidden = batch; sourceOption.disabled = batch;
        refreshChoices(coast, batch ? [{value: "auto", text: gettext("Automatisk kyst for den samlede regionen")}, ...selected.map((region) => ({value: "region:" + region.id, text: gettext("Bruk kystoverstyring fra «") + region.name + "»"}))] : []);
        if (!conflicts) coast.value = "target";
    }

    // The automatic names follow the page language and fit in 100 characters.
    function splitNames(region) {
        const base = region?.name || region?.id || "";
        return [1, 2].map((number) => {
            let name = base;
            let value = interpolate(gettext("%(name)s del %(number)s"), {name, number}, true);
            while (value.length > 100 && name) {
                name = name.slice(0, -1).trimEnd();
                value = interpolate(gettext("%(name)s del %(number)s"), {name, number}, true);
            }
            return value.slice(0, 100);
        });
    }

    // The line is drawn only while «Del i to» is chosen for exactly one region.
    function updateSplit(region) {
        splitActive = Boolean(region);
        if (region && region.id !== splitSourceId) { splitPoints = []; splitHover = null; splitSourceId = region.id; }
        field("geometry-split-fields").hidden = !splitActive;
        const names = region ? splitNames(region) : ["", ""];
        for (const id of ["geometry-split-line", "geometry-split-name-1", "geometry-split-name-2"]) field(id).disabled = !splitActive;
        field("geometry-split-name-1").value = names[0];
        field("geometry-split-name-2").value = names[1];
        field("geometry-split-names").textContent = region ? interpolate(gettext("Delene får navnene «%(first)s» og «%(second)s». Du kan endre navnene i steg 3."), {first: names[0], second: names[1]}, true) : "";
        renderSplit();
    }

    function renderSplitHover() {
        const next = splitLayer?.querySelector(".geometry-split-next");
        const last = splitPoints.at(-1);
        next?.setAttribute("d", splitActive && last && splitHover ? "M" + last[0] + " " + last[1] + "L" + splitHover[0] + " " + splitHover[1] : "");
    }

    function renderSplit() {
        if (!splitLayer) return;
        const d = splitPoints.map((point, index) => (index ? "L" : "M") + point[0] + " " + point[1]).join(" ");
        splitLayer.querySelector(".geometry-split-halo").setAttribute("d", d);
        splitLayer.querySelector(".geometry-split-line").setAttribute("d", d);
        // Zero-length segments with round caps draw a dot at every point.
        splitLayer.querySelector(".geometry-split-dots").setAttribute("d", splitPoints.map((point) => "M" + point[0] + " " + point[1] + "h0").join(" "));
        renderSplitHover();
        splitLayer.toggleAttribute("hidden", !splitActive);
        svg.classList.toggle("is-drawing-split", splitActive);
        field("geometry-split-line").value = JSON.stringify(splitPoints);
        field("geometry-split-undo").disabled = requestPending || !splitPoints.length;
        field("geometry-split-clear").disabled = requestPending || !splitPoints.length;
        const count = splitPoints.length;
        field("geometry-split-status").textContent = !splitActive ? ""
            : !count ? gettext("Klikk på kartet der linjen skal begynne.")
            : count === 1 ? gettext("Klikk der linjen skal slutte. Klikk flere punkter for en buet linje.")
            : interpolate(ngettext("Linjen har %(count)s punkt. Trykk «Oppdater kartkopien» når den går tvers over regionen.", "Linjen har %(count)s punkter. Trykk «Oppdater kartkopien» når den går tvers over regionen.", count), {count}, true);
    }

    function selectionChanged(chosen) {
        const part = chosen.mode === "parts" ? islandParts.get(chosen.part_id) : null;
        if (part?.id !== previousPartId) {
            targetChoice.value = "";
            if (part) field("geometry-name").value = "";
        }
        previousPartId = part?.id || "";
        const id = chosen.mode === "parts" ? part?.id : chosen.mode === "candidates" ? chosen.candidate_ids.at(-1) : chosen.ids.at(-1);
        sourceChoice.value = id ? (part ? "part:" : chosen.mode === "candidates" ? "candidate:" : "region:") + id : "";
        field("confirm-metadata").checked = false;
        field("confirm-island").checked = false;
        updateOperation();
        if (chosen.mode === "regions" && chosen.ids.length === 1 && actionChoice.value === "merge" && !targetChoice.value) {
            targetChoice.value = suggestions.get(id)?.suggested_target_id || "";
            updateOperation();
        }
        if (part && !targetChoice.value) { targetChoice.value = actionChoice.value === "transfer_part" ? part.enclosing_target_id || "" : part.suggested_target_id || ""; updateOperation(); }
        if (chosen.mode === "candidates" && actionChoice.value === "assign_many" && !targetChoice.value) {
            const suggestions = new Set(selectedCandidates().map((candidate) => candidate.suggested_target_id).filter((id) => regions.has(id)));
            if (suggestions.size === 1) { targetChoice.value = Array.from(suggestions)[0]; updateOperation(); }
        }
        const queued = selectedCandidates().filter((candidate) => queue.has(candidate.id));
        if (queued.length) field("geometry-queue-status").textContent = interpolate(ngettext("%(count)s valgt flate står allerede i listen. «Legg i listen» bytter målet.", "%(count)s valgte flater står allerede i listen. «Legg i listen» bytter målet.", queued.length), {count: queued.length}, true);
    }

    // This view has an explicit third selection mode; choosing never edits geometry.
    function createGeometrySelection(initial) {
        const root = field("geometry-selection");
        const control = (name) => root.querySelector('[data-selection="' + name + '"]');
        let mode = ["regions", "parts", "candidates"].includes(initial.mode) ? initial.mode : "regions";
        let multi = initial.multi === true;
        let partId = islandParts.has(initial.part_id) ? initial.part_id : "";
        const ids = new Set((initial.ids || []).filter((id) => regions.has(id)));
        const candidateIds = new Set((initial.candidate_ids || []).filter((id) => candidates.has(id)));
        const selectionBox = document.createElementNS("http://www.w3.org/2000/svg", "rect");
        selectionBox.classList.add("geometry-selection-box", "map-decoration");
        selectionBox.setAttribute("aria-hidden", "true");
        selectionBox.setAttribute("hidden", "");
        svg.append(selectionBox);
        let drag = null;
        let suppressNextClick = false;
        const partLayer = document.createElementNS("http://www.w3.org/2000/svg", "g");
        partLayer.classList.add("map-decoration", "selection-hit-parts");
        svg.append(partLayer);
        const partShapes = new Map(Array.from(islandParts.values(), (part) => {
            const path = document.createElementNS("http://www.w3.org/2000/svg", "path");
            path.setAttribute("d", part.path || ""); path.setAttribute("fill-rule", "evenodd"); partLayer.append(path);
            return [part.id, path];
        }));
        const isRegionPart = (part) => part && regions.has(part.source_id) && regions.get(part.source_id).terrain !== "blocked";
        const partName = (part) => interpolate(gettext("%(name)s · del %(part)s av %(total)s"), {name: regions.get(part.source_id)?.name || part.source_name || part.source_id, part: Number(part.part_index) + 1, total: part.part_count}, true);
        const snapshot = () => ({mode, multi, ids: Array.from(ids), candidate_ids: Array.from(candidateIds), part_id: partId});
        const entries = () => mode === "parts" ? Array.from(islandParts.values()).filter(isRegionPart).map((part) => ({id: part.id, name: partName(part), extra: Math.round(part.area_pixels || 0) + " px · " + terrainName(regions.get(part.source_id).terrain)})) : mode === "candidates" ? Array.from(candidates.values(), (candidate) => ({id: candidate.id, name: gettext("Flate ") + candidate.id, extra: Math.round(candidate.area_pixels || candidate.area || 0) + " px", detail: candidate.reason || ""})) : Array.from(regions.values(), (region) => ({id: region.id, name: region.name || gettext("(Mangler navn)"), extra: terrainName(region.terrain)}));
        const selected = (id) => mode === "parts" ? id === partId : (mode === "candidates" ? candidateIds : ids).has(id);
        function render(notify = true) {
            if (partId && !isRegionPart(islandParts.get(partId))) partId = "";
            control("mode").value = mode; control("multi").checked = multi; control("multi-row").hidden = mode === "parts";
            control("drag-row").hidden = mode !== "candidates";
            svg.classList.toggle("geometry-box-selection-enabled", mode === "candidates" && control("drag").checked);
            control("help").textContent = mode === "parts" ? gettext("Velg bare én isolert områdedel, enten land eller sjø. Resten av regionen påvirkes ikke av utvalget.") : mode === "candidates" ? multi ? gettext("Klikk legger til eller fjerner ufordelte flater. Regionene endres først når du oppdaterer kartkopien.") : gettext("Klikk velger én ufordelt flate. Slå på «Velg flere» for å arbeide med flere samtidig.") : multi ? gettext("Klikk legger til eller fjerner hele regioner, også alle separate deler.") : gettext("Klikk velger én hel region. Velg «Ufordelte områder» for skraverte flater.");
            const all = entries(); const chosen = all.filter((entry) => selected(entry.id));
            control("count").textContent = interpolate(mode === "candidates" ? ngettext("%(count)s ufordelt flate valgt", "%(count)s ufordelte flater valgt", chosen.length) : mode === "parts" ? ngettext("%(count)s områdedel valgt", "%(count)s områdedeler valgt", chosen.length) : ngettext("%(count)s region valgt", "%(count)s regioner valgt", chosen.length), {count: chosen.length}, true);
            control("chosen").replaceChildren();
            for (const entry of chosen) {
                const item = document.createElement("li"); const name = document.createElement("span"); name.textContent = entry.name;
                const remove = document.createElement("button"); remove.type = "button"; remove.className = "selection-remove"; remove.textContent = "×"; remove.setAttribute("aria-label", interpolate(gettext("Fjern %(name)s fra utvalget"), {name: entry.name}, true));
                remove.addEventListener("click", () => { if (requestPending) return; if (mode === "parts") partId = ""; else (mode === "candidates" ? candidateIds : ids).delete(entry.id); render(); control("clear").focus({preventScroll: true}); });
                item.append(name, remove); control("chosen").append(item);
            }
            const query = control("search").value.trim().toLocaleLowerCase(document.documentElement.lang === "nb" ? "nb-NO" : "en-GB");
            control("list").replaceChildren();
            for (const entry of all) {
                if (!(entry.name + " " + entry.id + " " + (entry.detail || "")).toLocaleLowerCase(document.documentElement.lang === "nb" ? "nb-NO" : "en-GB").includes(query)) continue;
                const button = document.createElement("button"); button.type = "button"; button.className = "selection-list-item"; button.dataset.selectionId = entry.id; button.setAttribute("aria-pressed", String(selected(entry.id)));
                const name = document.createElement("span"); name.textContent = entry.name; const extra = document.createElement("small"); extra.textContent = entry.extra; button.append(name, extra);
                button.addEventListener("click", () => { choose(entry.id); Array.from(control("list").children).find((item) => item.dataset.selectionId === entry.id)?.focus({preventScroll: true}); });
                control("list").append(button);
            }
            if (!control("list").children.length) { const note = document.createElement("p"); note.className = "field-note"; note.textContent = gettext("Ingen treff."); control("list").append(note); }
            svg.querySelectorAll("[data-region-id]").forEach((shape) => shape.setAttribute("aria-pressed", String(mode === "regions" && ids.has(shape.dataset.regionId))));
            svg.querySelectorAll("[data-candidate-id]").forEach((shape) => shape.setAttribute("aria-pressed", String(mode === "candidates" && candidateIds.has(shape.dataset.candidateId))));
            document.querySelectorAll(".candidate-select").forEach((button) => button.setAttribute("aria-pressed", String(mode === "candidates" && candidateIds.has(button.dataset.candidateId))));
            document.querySelectorAll(".part-select").forEach((button) => button.setAttribute("aria-pressed", String(mode === "parts" && partId === button.dataset.partId)));
            if (notify) selectionChanged(snapshot());
        }
        function choose(id) {
            if (requestPending) return;
            if (mode === "parts") { if (!isRegionPart(islandParts.get(id))) return; partId = id; }
            else {
                const store = mode === "candidates" ? candidates : regions; if (!store.has(id)) return;
                const chosen = mode === "candidates" ? candidateIds : ids;
                if (multi) { if (chosen.has(id)) chosen.delete(id); else chosen.add(id); } else { chosen.clear(); chosen.add(id); }
            }
            render();
        }
        function chooseAt(regionId, point) {
            if (mode === "regions") { choose(regionId); return; }
            if (mode === "candidates") {
                if (selectedCandidates().length && actionChoice.value === "assign_many") { targetChoice.value = regionId; field("confirm-metadata").checked = false; updateOperation(); }
                else control("help").textContent = gettext("Velg skraverte flater. For å velge mål på kartet bruker du «Fest valgte ufordelte områder til én region».");
                return;
            }
            const parts = Array.from(islandParts.values()).filter((part) => part.source_id === regionId && isRegionPart(part));
            const part = point ? parts.find((part) => partShapes.get(part.id).isPointInFill(point)) : parts.length === 1 ? parts[0] : null;
            if (part) choose(part.id); else control("help").textContent = gettext("Klikk inne i den aktuelle områdedelen, eller velg delen i listen.");
        }

        // The selection rectangle uses the same SVG coordinates as the paths.
        // getScreenCTM includes the viewBox, CSS zoom, browser zoom and scrolling.
        function mapPoint(event) {
            const matrix = svg.getScreenCTM();
            return matrix ? new DOMPoint(event.clientX, event.clientY).matrixTransform(matrix.inverse()) : null;
        }
        function rectangleBetween(start, end) {
            return {left: Math.min(start.x, end.x), top: Math.min(start.y, end.y),
                right: Math.max(start.x, end.x), bottom: Math.max(start.y, end.y)};
        }
        function whollyInside(shape, rectangle) {
            // Full containment of a path's bounds (not intersection) means all
            // rings and all separate polygons fit inside the axis-aligned box.
            // Transform the bounds too, should a future layer carry a transform.
            const bounds = shape.getBBox();
            if (!bounds.width || !bounds.height) return false;
            const svgMatrix = svg.getScreenCTM();
            const shapeMatrix = shape.getScreenCTM();
            if (!svgMatrix || !shapeMatrix) return false;
            const matrix = svgMatrix.inverse().multiply(shapeMatrix);
            const corners = [[bounds.x, bounds.y], [bounds.x + bounds.width, bounds.y],
                [bounds.x, bounds.y + bounds.height], [bounds.x + bounds.width, bounds.y + bounds.height]];
            const epsilon = 1e-6;
            return corners.every(([x, y]) => {
                const point = new DOMPoint(x, y).matrixTransform(matrix);
                return point.x >= rectangle.left - epsilon && point.x <= rectangle.right + epsilon
                    && point.y >= rectangle.top - epsilon && point.y <= rectangle.bottom + epsilon;
            });
        }
        function updateDrag(event) {
            if (!drag || event.pointerId !== drag.pointerId) return;
            const end = mapPoint(event);
            if (!end) return;
            if (!drag.moved && Math.hypot(event.clientX - drag.clientX, event.clientY - drag.clientY) < 5) return;
            if (!drag.moved) {
                drag.moved = true;
                if (event.type !== "pointerup") svg.setPointerCapture(event.pointerId);
                svg.classList.add("is-box-selecting");
                selectionBox.removeAttribute("hidden");
            }
            drag.rectangle = rectangleBetween(drag.start, end);
            const rectangle = drag.rectangle;
            selectionBox.setAttribute("x", rectangle.left);
            selectionBox.setAttribute("y", rectangle.top);
            selectionBox.setAttribute("width", rectangle.right - rectangle.left);
            selectionBox.setAttribute("height", rectangle.bottom - rectangle.top);
            event.preventDefault();
            event.stopImmediatePropagation();
        }
        function finishDrag(event, cancelled = false) {
            if (!drag || (event?.pointerId !== undefined && event.pointerId !== drag.pointerId)) return;
            if (!cancelled && event?.clientX !== undefined) updateDrag(event);
            const ended = drag;
            drag = null;
            window.removeEventListener("pointermove", updateDrag, true);
            window.removeEventListener("pointerup", endDrag, true);
            window.removeEventListener("pointercancel", cancelDrag, true);
            window.removeEventListener("keydown", escapeDrag, true);
            window.removeEventListener("blur", cancelDrag);
            selectionBox.setAttribute("hidden", "");
            svg.classList.remove("is-box-selecting");
            if (svg.hasPointerCapture(ended.pointerId)) svg.releasePointerCapture(ended.pointerId);
            if (!ended.moved) return;
            // Browsers can emit a click after pointerup, Escape or cancellation.
            // Consume it before an existing region/candidate click handler runs.
            suppressNextClick = true;
            if (event?.cancelable) event.preventDefault();
            event?.stopImmediatePropagation();
            if (cancelled || requestPending || mode !== "candidates") return;
            const contained = Array.from(svg.querySelectorAll("[data-candidate-id]"))
                .filter((shape) => candidates.has(shape.dataset.candidateId) && whollyInside(shape, ended.rectangle))
                .map((shape) => shape.dataset.candidateId);
            if (contained.length) {
                contained.forEach((id) => candidateIds.add(id));
                multi = true;
                render();
            }
            control("drag-status").textContent = contained.length
                ? gettext("Ufordelte flater helt innenfor rammen er lagt til utvalget. Kontroller utvalget før du oppdaterer kartkopien.")
                : gettext("Ingen ufordelte flater lå helt innenfor rammen. Det tidligere utvalget er beholdt.");
        }
        function endDrag(event) { finishDrag(event); }
        function cancelDrag(event) { finishDrag(event, true); }
        function escapeDrag(event) { if (event.key === "Escape") finishDrag(event, true); }
        svg.addEventListener("pointerdown", (event) => {
            // After Escape the button may stay pressed for any length of time.
            // Keep blocking its eventual click until a genuinely new press.
            if (!drag && event.button === 0 && event.isPrimary !== false) suppressNextClick = false;
            if (requestPending || drag || mode !== "candidates" || !control("drag").checked
                || window.mapZoom?.get(svg)?.isPanEnabled()
                || event.button !== 0 || event.isPrimary === false || event.pointerType === "touch") return;
            const start = mapPoint(event);
            if (!start) return;
            // A real new press is never the synthetic click from a previous drag.
            drag = {pointerId: event.pointerId, start, clientX: event.clientX, clientY: event.clientY, moved: false};
            window.addEventListener("pointermove", updateDrag, {capture: true, passive: false});
            window.addEventListener("pointerup", endDrag, {capture: true, passive: false});
            window.addEventListener("pointercancel", cancelDrag, true);
            window.addEventListener("keydown", escapeDrag, true);
            window.addEventListener("blur", cancelDrag);
            // Reserve this gesture before any map-pan handler sees it. Ordinary
            // clicks keep their original target until the 5-pixel threshold.
            event.stopImmediatePropagation();
        }, true);
        svg.addEventListener("click", (event) => {
            if (event.detail && suppressNextClick) {
                event.preventDefault(); event.stopImmediatePropagation(); suppressNextClick = false;
            }
        }, true);
        svg.addEventListener("lostpointercapture", (event) => { if (drag?.moved) cancelDrag(event); });
        svg.addEventListener("geometry:before-update", () => cancelDrag());
        control("drag").addEventListener("change", () => { cancelDrag(); render(false); });
        control("mode").addEventListener("change", () => { if (requestPending) return; cancelDrag(); mode = control("mode").value; render(); });
        control("multi").addEventListener("change", () => { if (requestPending) return; multi = control("multi").checked; render(); });
        control("search").addEventListener("input", () => render(false));
        control("clear").addEventListener("click", () => { if (requestPending) return; if (mode === "parts") partId = ""; else (mode === "candidates" ? candidateIds : ids).clear(); render(); });
        render(false);
        return {snapshot, choose, chooseAt, switchMode(value) { mode = value; render(); }, showParts(query) { mode = "parts"; partId = ""; control("search").value = query; render(); }, setIds(values) { ids.clear(); values.filter((id) => regions.has(id)).forEach((id) => ids.add(id)); render(); }, setCandidates(values) { mode = "candidates"; candidateIds.clear(); values.filter((id) => candidates.has(id)).forEach((id) => candidateIds.add(id)); render(); }, setPart(id) { if (isRegionPart(islandParts.get(id))) { mode = "parts"; partId = id; render(); } }};
    }

    // ---- The list: many face → region choices and separate merges, one calculation. ----
    const queueKey = "geometry-queue:" + (document.querySelector(".geometry-review-page")?.dataset.draftId || "");
    const queue = new Map();
    // Separate merges (27 Dec 2026). A region is in at most one of them, so the order does not matter.
    const mergeKey = queueKey + ":merges";
    let merges = [];
    const mergeMembers = (item) => [item.target_id, ...item.source_ids];
    const readMerges = () => {
        try { const stored = JSON.parse(window.sessionStorage.getItem(mergeKey) || "[]"); return Array.isArray(stored) ? stored : []; } catch (_) { return []; }
    };
    function loadQueue() {
        let stored = [];
        try { stored = JSON.parse(window.sessionStorage.getItem(queueKey) || "[]"); } catch (_) { stored = []; }
        for (const item of Array.isArray(stored) ? stored : []) {
            // Faces that are already assigned, or targets that vanished, drop out.
            if (candidates.has(item?.candidate_id) && regions.has(item?.target_id)) queue.set(item.candidate_id, {target: item.target_id, automatic: Boolean(item.automatic)});
        }
        // A merge whose regions are gone from the copy drops out as well.
        merges = readMerges().filter((item) => Array.isArray(item?.source_ids) && item.source_ids.length && mergeMembers(item).every((id) => regions.has(id)));
    }
    function saveQueue() {
        try { window.sessionStorage.setItem(queueKey, JSON.stringify(Array.from(queue, ([candidate_id, item]) => ({candidate_id, target_id: item.target, automatic: item.automatic})))); } catch (_) { /* The list still works for this page. */ }
        try { window.sessionStorage.setItem(mergeKey, JSON.stringify(merges)); } catch (_) { /* The list still works for this page. */ }
    }
    const quoted = (id) => interpolate(gettext("«%(name)s»"), {name: regions.get(id)?.name || id}, true);
    function mergeText(item) {
        const values = {sources: item.source_ids.map(quoted).join(", "), target: quoted(item.target_id)};
        let text = interpolate(item.action === "merge_amphibious" ? gettext("%(sources)s inn i %(target)s (amfibisk)") : gettext("%(sources)s inn i %(target)s"), values, true);
        if (item.name_resolution === "custom") text += " · " + interpolate(gettext("nytt navn: «%(name)s»"), {name: item.resolved_name}, true);
        const centres = mergeMembers(item).filter((id) => regions.get(id)?.supply_center);
        if (centres.length && kindOf(regions.get(item.target_id)) === "land") {
            const kept = item.sc_resolution === "none" ? "" : item.sc_resolution.startsWith("region:") ? item.sc_resolution.slice(7) : item.target_id;
            text += " · " + (centres.includes(kept) ? interpolate(gettext("SC fra %(region)s"), {region: quoted(kept)}, true) : gettext("uten SC"));
        }
        return text;
    }
    function renderQueue(message = "") {
        const list = field("geometry-queue-list");
        if (!list) return;
        list.replaceChildren();
        for (const [candidateId, item] of queue) {
            const candidate = candidates.get(candidateId);
            const target = regions.get(item.target);
            const row = document.createElement("li");
            const text = document.createElement("span");
            text.textContent = interpolate(gettext("Flate %(face)s (%(area)s px) → «%(target)s» (%(terrain)s)"), {face: candidateId, area: Math.round(candidate?.area_pixels || candidate?.area || 0), target: target?.name || item.target, terrain: terrainName(target?.terrain)}, true);
            if (item.automatic) {
                const badge = document.createElement("small");
                badge.className = "geometry-queue-badge";
                badge.textContent = gettext("sikker");
                text.append(" ", badge);
            }
            const remove = document.createElement("button");
            remove.type = "button";
            remove.className = "selection-remove";
            remove.textContent = "×";
            remove.setAttribute("aria-label", interpolate(gettext("Fjern flate %(face)s fra listen"), {face: candidateId}, true));
            remove.addEventListener("click", () => { if (requestPending) return; queue.delete(candidateId); saveQueue(); renderQueue(); field("geometry-queue-heading").focus?.({preventScroll: true}); });
            row.append(text, remove);
            row.addEventListener("mouseenter", () => { sourceOutline.setAttribute("d", candidatePath(candidateId)?.getAttribute("d") || ""); targetOutline.setAttribute("d", regionPath(item.target)?.getAttribute("d") || ""); });
            row.addEventListener("mouseleave", () => updateOperation());
            list.append(row);
        }
        for (const item of merges) {
            const row = document.createElement("li");
            row.className = "geometry-queue-merge";
            const text = document.createElement("span");
            text.textContent = mergeText(item);
            const remove = document.createElement("button");
            remove.type = "button";
            remove.className = "selection-remove";
            remove.textContent = "×";
            remove.setAttribute("aria-label", interpolate(gettext("Fjern sammenslåingen til %(target)s fra listen"), {target: quoted(item.target_id)}, true));
            remove.addEventListener("click", () => { if (requestPending) return; merges = merges.filter((other) => other !== item); saveQueue(); renderQueue(); field("geometry-queue-heading").focus?.({preventScroll: true}); });
            row.append(text, remove);
            row.addEventListener("mouseenter", () => { sourceOutline.setAttribute("d", item.source_ids.map((id) => regionPath(id)?.getAttribute("d") || "").join(" ")); targetOutline.setAttribute("d", regionPath(item.target_id)?.getAttribute("d") || ""); });
            row.addEventListener("mouseleave", () => updateOperation());
            list.append(row);
        }
        const inMerge = new Set(merges.flatMap(mergeMembers));
        svg.querySelectorAll('[data-layer="regions"] [data-region-id]').forEach((shape) => shape.classList.toggle("is-queued", inMerge.has(shape.dataset.regionId)));
        const total = queue.size + merges.length;
        svg.querySelectorAll("[data-candidate-id]").forEach((shape) => shape.classList.toggle("is-queued", queue.has(shape.dataset.candidateId)));
        field("geometry-queue-count").textContent = String(total);
        field("geometry-queue-empty").hidden = total > 0;
        field("geometry-queue-assignments").value = JSON.stringify(Array.from(queue, ([candidate_id, item]) => ({candidate_id, target_id: item.target})));
        field("geometry-queue-merges").value = JSON.stringify(merges);
        // The page keeps the way of choosing regions the user is in.
        field("geometry-queue-mode").value = selection?.snapshot().mode || "regions";
        field("geometry-queue-multi").value = String(Boolean(selection?.snapshot().multi));
        field("geometry-queue-submit").disabled = requestPending || !total;
        field("geometry-queue-submit").textContent = merges.length ? interpolate(ngettext("Beregn listen (%(count)s endring)", "Beregn listen (%(count)s endringer)", total), {count: total}, true) : queue.size ? interpolate(ngettext("Beregn listen (%(count)s flate)", "Beregn listen (%(count)s flater)", queue.size), {count: queue.size}, true) : gettext("Beregn listen");
        field("geometry-queue-clear").disabled = requestPending || !total;
        const automatic = field("geometry-queue-auto");
        if (automatic) automatic.disabled = requestPending || Array.from(candidates.values()).every((candidate) => !candidate.automatic || queue.has(candidate.id));
        if (message) field("geometry-queue-status").textContent = message;
    }
    function addMergeToQueue() {
        updateOperation();
        const chosen = selectedRegions().map((region) => region.id);
        const several = chosen.length > 1;
        const target = targetChoice.value;
        const sources = several ? chosen.filter((id) => id !== target) : [sourceParts().id];
        if (!regions.has(target) || !sources.length || sources.some((id) => !regions.has(id))) {
            renderQueue(gettext("Velg regionene som skal slås sammen, og en målregion først."));
            targetChoice.focus({preventScroll: true});
            return;
        }
        const members = [target, ...sources];
        const taken = members.filter((id) => merges.some((item) => mergeMembers(item).includes(id)));
        if (taken.length) {
            renderQueue(interpolate(gettext("%(regions)s står allerede i en sammenslåing i listen. Fjern den fra listen, og velg alle regionene samlet."), {regions: taken.map(quoted).join(", ")}, true));
            return;
        }
        // One centre among the regions: it is kept without asking. The row in the list says so.
        const centre = field("sc-resolution");
        const centres = members.filter((id) => regions.get(id).supply_center);
        if (!centre.disabled && !centre.value && centres.length === 1) centre.value = several ? "region:" + centres[0] : centres[0] === target ? "target" : "source";
        for (const input of [targetChoice, field("name-resolution"), field("resolved-name"), centre, field("coast-resolution")]) {
            if (!input.disabled && !input.reportValidity()) return;
        }
        const source = regions.get(sources[0]);
        const choice = (input) => input.disabled ? "" : input.value === "source" ? "region:" + source.id : input.value;
        const naming = field("name-resolution").value;
        merges.push({
            action: {merge: "merge_many", attach: "attach_many"}[actionChoice.value] || actionChoice.value,
            target_id: target, source_ids: sources,
            name_resolution: naming === "source" ? "custom" : naming,
            resolved_name: naming === "source" ? source.name : naming === "custom" ? field("resolved-name").value.trim() : "",
            sc_resolution: choice(centre), coast_resolution: choice(field("coast-resolution"))});
        saveQueue();
        // Ready for the next merge: nothing chosen, and no name or centre left from this one.
        for (const id of ["name-resolution", "sc-resolution", "coast-resolution", "resolved-name"]) field(id).value = "";
        targetChoice.value = "";
        selection.setIds([]);
        renderQueue(gettext("Sammenslåingen er lagt i listen. Velg de neste regionene, eller trykk «Beregn listen»."));
    }
    function addSelectionToQueue() {
        if (requestPending) return;
        if (MERGES.includes(actionChoice.value)) { addMergeToQueue(); return; }
        const chosen = selectedCandidates();
        const action = actionChoice.value;
        if (!chosen.length || !["assign_many", "assign_surrounded"].includes(action)) {
            renderQueue(gettext("Velg en eller flere ufordelte flater og en målregion først."));
            return;
        }
        const pairs = chosen.map((candidate) => [candidate.id, action === "assign_surrounded" ? candidate.enclosing_target_id : targetChoice.value]);
        const missing = pairs.filter(([, target]) => !regions.has(target));
        if (missing.length) {
            renderQueue(gettext("Velg en målregion for flatene før du legger dem i listen."));
            targetChoice.focus({preventScroll: true});
            return;
        }
        const blocked = pairs.filter(([, target]) => regions.get(target)?.terrain === "blocked");
        if (blocked.length) { renderQueue(gettext("Blokkerte områder kan ikke få ufordelte flater. Velg en land- eller sjøregion.")); return; }
        for (const [candidateId, target] of pairs) queue.set(candidateId, {target, automatic: false});
        saveQueue();
        selection.setCandidates([]);
        renderQueue(interpolate(ngettext("%(count)s flate er lagt i listen. Velg nye flater, eller trykk «Beregn listen».", "%(count)s flater er lagt i listen. Velg nye flater, eller trykk «Beregn listen».", pairs.length), {count: pairs.length}, true));
    }
    function addAutomaticToQueue() {
        if (requestPending) return;
        let added = 0;
        for (const candidate of candidates.values()) {
            if (!candidate.automatic || queue.has(candidate.id) || !regions.has(candidate.certain_target_id)) continue;
            queue.set(candidate.id, {target: candidate.certain_target_id, automatic: true});
            added++;
        }
        saveQueue();
        renderQueue(added ? interpolate(ngettext("%(count)s sikker flate er lagt i listen. Kontroller listen og kartet før du beregner.", "%(count)s sikre flater er lagt i listen. Kontroller listen og kartet før du beregner.", added), {count: added}, true) : gettext("Alle sikre flater står allerede i listen."));
    }

    const initialSelection = retained?.selection || parse("geometry-selection-data", {}) || {};
    // Opened without a selection on a map with unassigned faces: start there.
    if (!retained && (initialSelection.mode || "regions") === "regions" && !(initialSelection.ids || []).length && !initialSelection.part_id && candidates.size) {
        initialSelection.mode = "candidates";
    }
    if (retained) for (const [id, value] of Object.entries(retained.controls)) {
        const input = field(id); if (!input) continue;
        if (input.type === "checkbox") input.checked = value; else input.value = value;
    }
    if (retained) field("geometry-selection").querySelector('[data-selection="search"]').value = retained.search;
    selection = createGeometrySelection(initialSelection);

    // «Del i to»: clicks on the map add points to the line instead of selecting.
    splitLayer = document.createElementNS("http://www.w3.org/2000/svg", "g");
    splitLayer.classList.add("map-decoration", "geometry-split-layer");
    splitLayer.setAttribute("aria-hidden", "true");
    splitLayer.setAttribute("hidden", "");
    for (const name of ["halo", "line", "next", "dots"]) {
        const path = document.createElementNS("http://www.w3.org/2000/svg", "path");
        path.classList.add("geometry-split-" + name);
        splitLayer.append(path);
    }
    svg.append(splitLayer);
    const splitPoint = (event) => {
        const matrix = svg.getScreenCTM();
        if (!matrix) return null;
        const point = new DOMPoint(event.clientX, event.clientY).matrixTransform(matrix.inverse());
        return [Math.round(point.x * 100) / 100, Math.round(point.y * 100) / 100];
    };
    svg.addEventListener("click", (event) => {
        // Keyboard activation (detail 0) still selects regions as before.
        if (!splitActive || requestPending || !event.detail || window.mapZoom?.get(svg)?.isPanEnabled()) return;
        event.preventDefault();
        event.stopImmediatePropagation();
        const point = splitPoint(event);
        if (!point) return;
        const last = splitPoints.at(-1);
        const scale = Math.abs(svg.getScreenCTM()?.a || 1);
        // A double click must not put two points on top of each other.
        if (last && Math.hypot(point[0] - last[0], point[1] - last[1]) * scale < 3) return;
        if (splitPoints.length >= 200) {
            field("geometry-split-status").textContent = gettext("Linjen kan ha opptil 200 punkter.");
            return;
        }
        splitPoints.push(point);
        renderSplit();
    }, true);
    svg.addEventListener("pointermove", (event) => {
        if (!splitActive || !splitPoints.length) return;
        splitHover = splitPoint(event);
        renderSplitHover();
    });
    svg.addEventListener("pointerleave", () => { splitHover = null; renderSplitHover(); });
    field("geometry-split-undo").addEventListener("click", () => { if (requestPending) return; splitPoints.pop(); renderSplit(); });
    field("geometry-split-clear").addEventListener("click", () => { if (requestPending) return; splitPoints = []; splitHover = null; renderSplit(); });

    function showSelectionActions() {
        const panel = form.closest(".geometry-operation-panel");
        if (window.matchMedia("(min-width: 761px)").matches) {
            // Keep the map beside the actions, rather than leaving the user at
            // the long area lists below the preview. Only this panel scrolls.
            panel.closest(".import-review-layout").scrollIntoView({block: "start", behavior: "instant"});
            panel.scrollTop += form.getBoundingClientRect().top - panel.getBoundingClientRect().top - 16;
        } else form.scrollIntoView({block: "start", behavior: "instant"});
        const focusTarget = actionChoice.hidden ? field("geometry-selection-warning") : actionChoice;
        focusTarget.focus({preventScroll: true});
    }

    field("geometry-select-part").addEventListener("click", () => {
        if (requestPending) return;
        const chosen = selectedRegions();
        selection.showParts(chosen.length === 1 ? chosen[0].name || "" : "");
        const search = field("geometry-selection").querySelector('[data-selection="search"]');
        search.scrollIntoView({block: "nearest", behavior: "instant"});
        search.focus({preventScroll: true});
    });

    for (const shape of svg.querySelectorAll("[data-region-id],[data-candidate-id]")) {
        const select = (event) => {
            if (shape.dataset.candidateId) {
                if (requestPending) return;
                if (selection.snapshot().mode !== "candidates") selection.switchMode("candidates");
                selection.choose(shape.dataset.candidateId);
            } else {
                const transform = svg.getScreenCTM();
                const point = event?.clientX !== undefined && transform ? new DOMPoint(event.clientX, event.clientY).matrixTransform(transform.inverse()) : null;
                selection.chooseAt(shape.dataset.regionId, point);
            }
        };
        shape.addEventListener("click", select);
        shape.addEventListener("keydown", (event) => {
            if (event.key === "Enter" || event.key === " ") { event.preventDefault(); select(null); }
        });
    }
    document.querySelectorAll(".candidate-select").forEach((button) => button.addEventListener("click", () => {
        if (requestPending) return;
        if (selection.snapshot().mode !== "candidates") selection.switchMode("candidates");
        selection.choose(button.dataset.candidateId);
        showSelectionActions();
    }));
    document.querySelectorAll(".part-select").forEach((button) => button.addEventListener("click", () => {
        if (requestPending) return;
        selection.setPart(button.dataset.partId);
        showSelectionActions();
    }));
    sourceChoice.addEventListener("change", () => {
        const source = sourceParts();
        if (source.kind === "candidate") selection.setCandidates([source.id]);
        else if (source.kind === "part") selection.setPart(source.id);
        else { selection.switchMode("regions"); selection.setIds(source.kind === "region" ? [source.id] : []); }
    });
    actionChoice.addEventListener("change", () => {
        field("confirm-metadata").checked = false;
        field("confirm-island").checked = false;
        updateOperation();
        const source = sourceParts();
        const part = source.kind === "part" ? islandParts.get(source.id) : null;
        if (part && !targetChoice.value) {
            targetChoice.value = actionChoice.value === "transfer_part" ? part.enclosing_target_id || "" : actionChoice.value === "remove_part" ? part.suggested_target_id || "" : "";
            updateOperation();
        }
    });
    targetChoice.addEventListener("change", () => { field("confirm-metadata").checked = false; updateOperation(); });
    ["name-resolution", "sc-resolution", "coast-resolution", "resolved-name"].forEach((id) => field(id).addEventListener("change", () => { field("confirm-metadata").checked = false; updateOperation(); }));

    form.addEventListener("submit", (event) => {
        event.preventDefault();
        if (requestPending) return;
        updateOperation();
        if (["merge_many", "attach_many", "merge_amphibious"].includes(actionChoice.value)) {
            if (!selection.snapshot().ids.includes(targetChoice.value) || selection.snapshot().ids.length < 2) {
                field("geometry-operation-description").textContent = gettext("Velg minst to landregioner og angi en av dem som målregion.");
                return;
            }
        }
        const source = sourceParts();
        const part = source.kind === "part" ? islandParts.get(source.id) : null;
        const groupedPart = Boolean(part && Number(part.part_count ?? 2) > 1);
        if (actionChoice.value === "split_region") {
            if (source.kind !== "region" || selectedRegions().length !== 1) {
                field("geometry-operation-description").textContent = gettext("Velg én hel region for å dele den i to.");
                return;
            }
            if (splitPoints.length < 2) {
                field("geometry-split-status").textContent = gettext("Tegn delelinjen på kartet med minst to punkter.");
                field("geometry-split-fields").scrollIntoView({block: "nearest", behavior: "instant"});
                return;
            }
        }
        if ((["assign", "recover"].includes(actionChoice.value) && source.kind !== "candidate") ||
            (actionChoice.value === "remove" && groupedPart) ||
            (actionChoice.value === "remove_part" && !groupedPart) ||
            (["transfer_part", "detach_part"].includes(actionChoice.value) && (!part || !groupedPart)) ||
            ((actionChoice.value === "merge" || actionChoice.value === "attach") && source.kind !== "region")) {
            field("geometry-operation-description").textContent = gettext("Behold og klassifiser et ufordelt område som egen region først. Deretter kan land eller øy knyttes til en landregion.");
            return;
        }
        if (["assign_many", "assign_surrounded"].includes(actionChoice.value) && !selectedCandidates().length) return;
        if (!form.reportValidity()) return;
        updateDraft(form, captureUi);
    });
    [field("geometry-reset-form"), field("geometry-accept-form")].filter(Boolean).forEach((draftForm) => draftForm.addEventListener("submit", (event) => {
        event.preventDefault();
        if (!requestPending && draftForm.reportValidity()) updateDraft(draftForm, captureUi, draftForm.id === "geometry-accept-form" ? gettext("Lagrer kartet") : gettext("Tilbakestiller kartkopien"));
    }));
    field("geometry-queue-add")?.addEventListener("click", addSelectionToQueue);
    field("geometry-queue-auto")?.addEventListener("click", addAutomaticToQueue);
    field("geometry-queue-clear")?.addEventListener("click", () => { if (requestPending) return; queue.clear(); merges = []; saveQueue(); renderQueue(gettext("Listen er tømt. Ingenting er endret.")); });
    field("geometry-queue-form")?.addEventListener("submit", async (event) => {
        event.preventDefault();
        if (requestPending || !queue.size && !merges.length) return;
        renderQueue();
        const sentMerges = new Set(merges.map((item) => JSON.stringify(item)));
        const count = queue.size + merges.length;
        const sent = new Set(queue.keys());
        const ok = await updateDraft(field("geometry-queue-form"), captureUi, interpolate(sentMerges.size ? ngettext("Beregner %(count)s endring", "Beregner %(count)s endringer", count) : ngettext("Beregner %(count)s tildeling", "Beregner %(count)s tildelinger", count), {count}, true));
        if (ok) {
            // Only entries that were part of the calculated list are removed.
            let stored = [];
            try { stored = JSON.parse(window.sessionStorage.getItem(queueKey) || "[]"); } catch (_) { stored = []; }
            try { window.sessionStorage.setItem(queueKey, JSON.stringify(stored.filter((item) => !sent.has(item?.candidate_id)))); } catch (_) { /* ignore */ }
            try { window.sessionStorage.setItem(mergeKey, JSON.stringify(readMerges().filter((item) => !sentMerges.has(JSON.stringify(item))))); } catch (_) { /* ignore */ }
        }
    });
    field("show-original-image")?.addEventListener("change", (event) => {
        const layer = svg.querySelector('[data-layer="original-image"]');
        const image = layer?.querySelector("image[data-src]");
        if (event.target.checked && image && !image.hasAttribute("href")) image.setAttribute("href", image.dataset.src);
        layer?.toggleAttribute("hidden", !event.target.checked);
    });
    field("original-opacity")?.addEventListener("input", (event) => {
        svg.querySelector('[data-layer="original-image"] image').setAttribute("opacity", String(Number(event.target.value) / 100));
        field("original-opacity-value").textContent = event.target.value + " %";
    });
    field("show-map-labels")?.addEventListener("change", (event) => {
        svg.querySelectorAll("[data-label-for]").forEach((label) => label.toggleAttribute("hidden", !event.target.checked));
    });
    field("show-map-borders")?.addEventListener("change", (event) => {
        svg.querySelector('[data-layer="borders"]').toggleAttribute("hidden", !event.target.checked);
    });
    field("show-assigned-preview")?.addEventListener("change", (event) => {
        svg.querySelector('[data-layer="assignment-preview"]').toggleAttribute("hidden", !event.target.checked);
    });

    function filterCandidates() {
        const threshold = Math.max(1, Number(field("minimum-island-area").value) || 1);
        const onlySmall = field("only-small-islands").checked;
        let visible = 0;
        for (const row of candidateRows) {
            row.hidden = onlySmall && Number(row.dataset.area) >= threshold;
            if (!row.hidden) visible++;
        }
        field("candidate-count").textContent = visible + gettext(" av ") + candidateRows.length + gettext(" kandidater vises. Ingen områder er fjernet.");
    }
    field("minimum-island-area").addEventListener("input", filterCandidates);
    field("only-small-islands").addEventListener("change", filterCandidates);
    function captureUi() {
        const controlIds = ["show-original-image", "original-opacity", "show-map-labels", "show-map-borders", "show-assigned-preview", "geometry-drag-selection", "minimum-island-area", "only-small-islands", "geometry-action", "geometry-target", "geometry-name", "name-resolution", "sc-resolution", "coast-resolution", "resolved-name", "confirm-metadata", "confirm-island"];
        const controls = {};
        for (const id of controlIds) { const input = field(id); if (input) controls[id] = input.type === "checkbox" ? input.checked : input.value; }
        return {selection: selection.snapshot(), candidateAction: lastCandidateAction, split: {source: splitSourceId, points: splitPoints.slice()}, search: field("geometry-selection").querySelector('[data-selection="search"]').value, controls,
            viewBox: svg.getAttribute("viewBox"), svgStyle: svg.getAttribute("style"), stageStyle: svg.parentElement.getAttribute("style"),
            mapZoom: window.mapZoom?.get(svg)?.snapshot(),
            windowX: window.scrollX, windowY: window.scrollY, frameX: svg.closest(".preview-map-frame").scrollLeft, frameY: svg.closest(".preview-map-frame").scrollTop,
            inspectorY: form.closest(".geometry-operation-panel").scrollTop,
            details: Array.from(document.querySelectorAll(".geometry-review-page details"), (details) => details.open), focusId: document.activeElement?.id};
    }
    loadQueue();
    selectionChanged(selection.snapshot());
    renderQueue();
    filterCandidates();
    ["show-original-image", "show-map-labels", "show-map-borders", "show-assigned-preview"].forEach((id) => field(id)?.dispatchEvent(new Event("change")));
    field("original-opacity")?.dispatchEvent(new Event("input"));
    if (retained) {
        if (retained.viewBox) svg.setAttribute("viewBox", retained.viewBox);
        if (retained.svgStyle) svg.setAttribute("style", retained.svgStyle);
        if (retained.stageStyle) svg.parentElement.setAttribute("style", retained.stageStyle);
    }
    // Register only after the old viewport has been restored. The separate full
    // bounds attribute remains the original map size, so Fit still shows it all.
    const mapZoom = window.mapZoom?.register(svg);
    if (retained?.mapZoom) mapZoom?.restore(retained.mapZoom);
    if (retained) {
        document.querySelectorAll(".geometry-review-page details").forEach((details, index) => { details.open = Boolean(retained.details[index]); });
        const frame = svg.closest(".preview-map-frame"); frame.scrollLeft = retained.frameX; frame.scrollTop = retained.frameY;
        form.closest(".geometry-operation-panel").scrollTop = Number(retained.inspectorY) || 0;
        const previousFocus = field(retained.focusId);
        const canRestoreFocus = previousFocus && !previousFocus.matches(":disabled")
            && !previousFocus.closest("[hidden],[inert]") && previousFocus.getClientRects().length;
        const focusTarget = canRestoreFocus ? previousFocus : svg;
        focusTarget.focus({preventScroll: true});
        // A successful batch can empty the selection and disable the old submit
        // button. Keep keyboard focus at the map instead of losing it to body.
        if (document.activeElement !== focusTarget) svg.focus({preventScroll: true});
        window.scrollTo(retained.windowX, retained.windowY);
    }
    }
    initialize();
})();
