(() => {
    "use strict";
    const form = document.getElementById("phase-order-form");
    const svg = document.querySelector(".party-map-preview svg");
    const coasts = JSON.parse(document.getElementById("play-coast-data")?.textContent || "{}");
    if (!form) {
        const choices = document.querySelectorAll("select[name^=start_unit_]");
        function markStartCoasts() {
            svg?.querySelectorAll(".play-coast-highlight").forEach(item => item.remove());
            choices.forEach(input => {
                const [kind, location] = input.value.split("|");
                const [base, code] = (location || "").split("/");
                const path = kind === "Fleet" && coasts[base]?.[code]?.path;
                if (!svg || !path) return;
                const overlay = document.createElementNS("http://www.w3.org/2000/svg", "path");
                for (const [key, value] of Object.entries({d: path, class: "play-coast-highlight", fill: "none", stroke: "#1265a8", "stroke-width": "4", "vector-effect": "non-scaling-stroke", "pointer-events": "none"})) overlay.setAttribute(key, value);
                svg.append(overlay);
            });
        }
        choices.forEach(input => input.addEventListener("change", markStartCoasts));
        markStartCoasts();
        return;
    }
    const kind = form.querySelector("[name=kind]");
    const source = form.querySelector("[name=from]");
    function markCoasts() {
        svg?.querySelectorAll(".play-coast-highlight").forEach(item => item.remove());
        for (const [field, color] of [["from", "#1265a8"], ["to", "#b6427b"]]) {
            const input = form.querySelector(`[name=${field}]`);
            if (!input || input.disabled) continue;
            const [base, code] = input.value.split("/");
            const path = coasts[base]?.[code]?.path;
            if (!svg || !path) continue;
            const overlay = document.createElementNS("http://www.w3.org/2000/svg", "path");
            overlay.setAttribute("d", path);
            overlay.setAttribute("class", "play-coast-highlight");
            overlay.setAttribute("fill", "none");
            overlay.setAttribute("stroke", color);
            overlay.setAttribute("stroke-width", "4");
            overlay.setAttribute("vector-effect", "non-scaling-stroke");
            overlay.setAttribute("pointer-events", "none");
            svg.append(overlay);
        }
    }
    function update() {
        const unit = source.selectedOptions[0];
        for (const option of kind.options) {
            const usable = (option.value !== "convoy" || (unit?.dataset.unitType === "Fleet" && unit?.dataset.terrain === "sea")) &&
                (option.value !== "move_via_convoy" || (unit?.dataset.unitType === "Army" && unit?.dataset.terrain === "coast")) &&
                (option.value !== "build" || unit?.dataset.unitType === "build") &&
                (option.value !== "core" || unit?.dataset.canCore === "yes") &&
                (option.value !== "disband" || unit?.dataset.unitType !== "build");
            option.hidden = option.disabled = !usable;
        }
        if (kind.selectedOptions[0]?.disabled) kind.value = Array.from(kind.options).find(item => !item.disabled)?.value || "";
        form.querySelectorAll("[data-order-kinds]").forEach(group => {
            const relevant = group.dataset.orderKinds.split(" ").includes(kind.value);
            group.hidden = !relevant;
            group.querySelectorAll("input,select").forEach(input => { input.disabled = !relevant; });
        });
        markCoasts();
    }
    kind.addEventListener("change", update);
    source.addEventListener("change", update);
    form.addEventListener("change", markCoasts);
    update();
})();
