(() => {
    "use strict";
    // Before joining a game: show where each country starts, and choose a free
    // one from the list, by clicking the map or in the form. Only the locked
    // start positions are shown; nothing is saved until "Join" is pressed.
    const root = document.querySelector("[data-join-map]");
    if (!root || root.dataset.joinMapReady) return;
    root.dataset.joinMapReady = "true";
    const svg = root.querySelector(".party-map-preview svg");
    const select = document.querySelector("select[data-join-nation-select]");
    const buttons = [...root.querySelectorAll("[data-join-nation]")];
    const status = root.querySelector("[data-join-status]");
    const names = new Map(buttons.map(button => [button.dataset.joinNation,
        button.querySelector(".party-join-nation-name")?.textContent.trim() || button.dataset.joinNation]));
    const free = new Set();
    for (const option of select?.options || []) {
        if (!option.value) continue;
        free.add(option.value);
        if (!names.has(option.value)) names.set(option.value, option.textContent.trim());
    }
    // Outlines are drawn on top of every region, so neighbours never hide them.
    const outline = svg ? document.createElementNS("http://www.w3.org/2000/svg", "g") : null;
    if (outline) {
        outline.setAttribute("class", "party-join-outline");
        outline.setAttribute("aria-hidden", "true");
        svg.append(outline);
    }

    function show(nation) {
        const chosen = nation || "";
        if (svg) {
            const paths = [...svg.querySelectorAll("path[data-nation]")];
            const copies = [];
            for (const path of paths) {
                // A neutral home centre may belong to several countries.
                const match = Boolean(chosen) && [path.dataset.nation, ...(path.dataset.sharedNations || "").split(" ")].includes(chosen);
                path.classList.toggle("is-chosen-nation", match);
                if (!match) continue;
                const copy = document.createElementNS("http://www.w3.org/2000/svg", "path");
                copy.setAttribute("d", path.getAttribute("d") || "");
                copy.setAttribute("fill-rule", "evenodd");
                copies.push(copy);
            }
            svg.classList.toggle("has-chosen-nation", copies.length > 0);
            outline.replaceChildren(...copies);
        }
        for (const button of buttons) button.setAttribute("aria-pressed", String(button.dataset.joinNation === chosen));
        if (!status) return;
        const values = {nation: names.get(chosen) || chosen};
        if (!chosen) status.textContent = "";
        else if (!select) status.textContent = interpolate(gettext("%(nation)s er markert på kartet."), values, true);
        else if (free.has(chosen)) status.textContent = interpolate(gettext("Valgt: %(nation)s. Trykk «Meld meg på» for å bekrefte."), values, true);
        else status.textContent = interpolate(gettext("%(nation)s er opptatt. Velg et ledig land."), values, true);
    }

    function choose(nation) {
        if (select && free.has(nation)) select.value = nation;
        show(nation);
    }

    select?.addEventListener("change", () => show(select.value));
    for (const button of buttons) button.addEventListener("click", () => choose(button.dataset.joinNation));
    svg?.addEventListener("click", event => {
        // A click on a region or on its name chooses the country it starts with.
        const target = event.target.closest?.("[data-nation],[data-label-for]");
        let nation = target?.dataset?.nation || "";
        if (!nation && target?.dataset?.labelFor) {
            nation = svg.querySelector(`path[data-region="${CSS.escape(target.dataset.labelFor)}"]`)?.dataset.nation || "";
        }
        if (nation) choose(nation);
    });
    show(select?.value || "");
})();
