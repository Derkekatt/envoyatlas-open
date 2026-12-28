/* Shared selection controls: choosing areas never changes map geometry. */
"use strict";
window.createRegionSelection = function ({root, svg, regions, parts = [], initial = {}, onChange = () => {}, pathForRegion, outline}) {
    const field = (name) => root.querySelector('[data-selection="' + name + '"]');
    const namespace = "http://www.w3.org/2000/svg";
    // Single-part regions arrive without a path; they reuse the region outline.
    parts = parts.map((part) => part.path || !pathForRegion ? part : {...part, path: pathForRegion(part.source_id)});
    const partMap = new Map(parts.map((part) => [part.id, part]));
    const selected = new Set((initial.ids || []).filter((id) => regions.has(id)));
    let mode = initial.mode === "parts" ? "parts" : "regions";
    let multi = initial.multi === true;
    let partId = partMap.has(initial.part_id) ? initial.part_id : "";
    const partLayer = document.createElementNS(namespace, "g");
    partLayer.classList.add("map-decoration", "selection-hit-parts");
    svg.append(partLayer);
    const partShapes = new Map(parts.map((part) => {
        const path = document.createElementNS(namespace, "path");
        path.setAttribute("d", part.path || "");
        path.setAttribute("fill-rule", "evenodd");
        partLayer.append(path);
        return [part.id, path];
    }));
    const isRegionPart = (part) => Boolean(part && regions.has(part.source_id) && regions.get(part.source_id).terrain !== "blocked");
    const terrainName = (terrain) => ({land: gettext("Land"), coast: gettext("Kyst"), sea: gettext("Sjø"), blocked: gettext("Blokkert")}[terrain] || "");
    const labelForPart = (part) => interpolate(gettext("%(name)s · del %(part)s av %(total)s"), {name: regions.get(part.source_id)?.name || part.source_name || part.source_id, part: Number(part.part_index) + 1, total: part.part_count}, true);
    const snapshot = () => ({mode, multi, ids: Array.from(selected), part_id: partId});
    function render(notify = true) {
        if (partId && !isRegionPart(partMap.get(partId))) partId = "";
        field("mode").value = mode;
        field("multi").checked = multi;
        field("multi-row").hidden = mode !== "regions";
        field("help").textContent = mode === "parts" ? gettext("Du velger bare én isolert områdedel, enten land eller sjø. Resten av regionen påvirkes ikke av utvalget.") : multi ? gettext("Klikk legger til eller fjerner hele regioner, også alle separate deler.") : gettext("Klikk velger én hel region, også alle separate deler.");
        const entries = mode === "parts" ? (partId ? [{id: partId, name: labelForPart(partMap.get(partId))}] : []) : Array.from(selected, (id) => ({id, name: regions.get(id).name || gettext("(Mangler navn)")}));
        field("count").textContent = interpolate(mode === "parts" ? ngettext("%(count)s områdedel valgt", "%(count)s områdedeler valgt", entries.length) : ngettext("%(count)s region valgt", "%(count)s regioner valgt", entries.length), {count: entries.length}, true);
        field("chosen").replaceChildren();
        for (const entry of entries) {
            const item = document.createElement("li");
            const name = document.createElement("span"); name.textContent = entry.name;
            const remove = document.createElement("button"); remove.type = "button"; remove.className = "selection-remove"; remove.textContent = "×"; remove.setAttribute("aria-label", interpolate(gettext("Fjern %(name)s fra utvalget"), {name: entry.name}, true));
            remove.addEventListener("click", () => {
                const index = entries.indexOf(entry);
                if (mode === "parts") partId = "";
                else selected.delete(entry.id);
                render();
                const remaining = Array.from(field("chosen").querySelectorAll("button"));
                (remaining[Math.min(index, remaining.length - 1)] || field("clear")).focus({preventScroll: true});
            });
            item.append(name, remove); field("chosen").append(item);
        }
        // Keep a focus destination when the last selected area is removed.
        field("clear").disabled = false;
        const query = field("search").value.trim().toLocaleLowerCase(document.documentElement.lang === "nb" ? "nb-NO" : "en-GB");
        const choices = mode === "parts" ? parts.filter(isRegionPart).map((part) => ({id: part.id, name: labelForPart(part), extra: Math.round(part.area_pixels || 0) + " px · " + terrainName(regions.get(part.source_id).terrain)})) : Array.from(regions.values(), (region) => ({id: region.id, name: region.name || gettext("(Mangler navn)"), extra: terrainName(region.terrain)}));
        field("list").replaceChildren();
        let matches = 0;
        for (const choice of choices) {
            if (!(choice.name + " " + choice.id).toLocaleLowerCase(document.documentElement.lang === "nb" ? "nb-NO" : "en-GB").includes(query)) continue;
            matches++;
            const button = document.createElement("button"); button.type = "button"; button.className = "selection-list-item"; button.dataset.selectionId = choice.id;
            const checked = mode === "parts" ? partId === choice.id : selected.has(choice.id);
            button.setAttribute("aria-pressed", String(checked));
            const name = document.createElement("span"); name.textContent = choice.name;
            const extra = document.createElement("small"); extra.textContent = choice.extra || "";
            button.append(name, extra); button.addEventListener("click", () => { choose(choice.id); Array.from(field("list").children).find((item) => item.dataset.selectionId === choice.id)?.focus({preventScroll: true}); });
            field("list").append(button);
        }
        if (!matches) { const empty = document.createElement("p"); empty.className = "field-note"; empty.textContent = mode === "parts" && !parts.some(isRegionPart) ? gettext("Ingen områdedeler tilgjengelig.") : gettext("Ingen treff."); field("list").append(empty); }
        if (outline) outline.setAttribute("d", mode === "parts" ? partMap.get(partId)?.path || "" : Array.from(selected, (id) => pathForRegion(id)).filter(Boolean).join(" "));
        svg.querySelectorAll("[data-region-id]").forEach((shape) => shape.setAttribute("aria-pressed", String(mode === "regions" && selected.has(shape.dataset.regionId))));
        if (notify) onChange(snapshot());
    }
    function choose(id) {
        if (mode === "parts") { if (!isRegionPart(partMap.get(id))) return; partId = id; }
        else { if (!regions.has(id)) return; if (multi) { if (selected.has(id)) selected.delete(id); else selected.add(id); } else { selected.clear(); selected.add(id); } }
        render();
    }
    function chooseAt(regionId, point) {
        if (mode === "regions") { choose(regionId); return; }
        const candidates = parts.filter((part) => part.source_id === regionId && isRegionPart(part));
        const part = point ? candidates.find((item) => partShapes.get(item.id).isPointInFill(point)) : candidates.length === 1 ? candidates[0] : null;
        if (part) choose(part.id);
        else field("help").textContent = gettext("Velg en områdedel i listen, eller klikk inne i den aktuelle delen på kartet.");
    }
    field("mode").addEventListener("change", () => { mode = field("mode").value; render(); });
    field("multi").addEventListener("change", () => { multi = field("multi").checked; render(); });
    field("search").addEventListener("input", () => render(false));
    field("clear").addEventListener("click", () => { if (mode === "parts") partId = ""; else selected.clear(); render(); });
    render(false);
    return {choose, chooseAt, snapshot, refresh: () => render(false), part: () => partMap.get(partId), switchMode(value) { mode = value; render(); }, setIds(ids) { selected.clear(); ids.filter((id) => regions.has(id)).forEach((id) => selected.add(id)); render(); }, setPart(id) { if (isRegionPart(partMap.get(id))) { mode = "parts"; partId = id; render(); } }};
};
