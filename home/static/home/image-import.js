(() => {
"use strict";
const thresholdInput = document.getElementById("line-threshold");
const thresholdOutput = document.getElementById("line-threshold-value");

if (thresholdInput && thresholdOutput) {
    thresholdInput.addEventListener("input", () => {
        thresholdOutput.value = thresholdInput.value;
        thresholdOutput.textContent = thresholdInput.value;
    });
}

const importPreview = document.getElementById("import-preview-svg");
const importForm = document.getElementById("import-accept-form");
const includedCount = document.getElementById("included-count");
const totalCount = document.getElementById("region-count-total");
const stage = document.getElementById("import-preview-stage");
const viewport = document.getElementById("import-preview-viewport");

if (stage && viewport) {
    document.getElementById("import-show-labels")?.addEventListener("change", (event) => {
        stage.querySelector('[data-import-vector="labels"]')?.toggleAttribute("hidden", !event.target.checked);
    });
    const descriptions = {
        original: gettext("Original: den uendrede filen i full oppløsning. Sammenlign former, små øyer og smale sund med de andre visningene."),
        mask: gettext("Mørke streker viser gjenkjente grenser. Velg land og sjø i steg 3."),
        partition: gettext("Fargene viser hvilke områder som er funnet i bildet. Skraverte flater må fordeles i steg 2."),
        vector: gettext("Klikk på et område for å utelate det. Skravering viser flater som må fordeles i steg 2. Zoom og bytt visning for å sammenligne med originalbildet."),
    };
    for (const button of document.querySelectorAll("[data-import-view]")) {
        button.addEventListener("click", () => {
            const view = button.dataset.importView;
            stage.dataset.view = view;
            for (const layer of stage.querySelectorAll("[data-import-layer]")) {
                layer.toggleAttribute("hidden", layer.dataset.importLayer !== view);
            }
            for (const choice of document.querySelectorAll("[data-import-view]")) {
                choice.setAttribute("aria-pressed", String(choice === button));
            }
            document.getElementById("import-view-help").textContent = descriptions[view];
        });
    }
    let zoom = 1;
    function setZoom(next, anchorX = viewport.clientWidth / 2, anchorY = viewport.clientHeight / 2) {
        const previous = zoom;
        zoom = Math.max(1, Math.min(8, next));
        const ratio = zoom / previous;
        const targetX = (viewport.scrollLeft + anchorX) * ratio - anchorX;
        const targetY = (viewport.scrollTop + anchorY) * ratio - anchorY;
        stage.style.width = `${zoom * 100}%`;
        viewport.scrollLeft = targetX;
        viewport.scrollTop = targetY;
        document.getElementById("import-zoom-value").textContent = `${Math.round(zoom * 100)} %`;
        document.getElementById("import-zoom-out").disabled = zoom <= 1;
        document.getElementById("import-zoom-in").disabled = zoom >= 8;
    }
    document.getElementById("import-zoom-in").addEventListener("click", () => setZoom(zoom * 1.5));
    document.getElementById("import-zoom-out").addEventListener("click", () => setZoom(zoom / 1.5));
    document.getElementById("import-zoom-reset").addEventListener("click", () => {
        setZoom(1);
        viewport.scrollLeft = 0;
        viewport.scrollTop = 0;
    });
    viewport.addEventListener("wheel", (event) => {
        if (!event.ctrlKey) return;
        event.preventDefault();
        const box = viewport.getBoundingClientRect();
        setZoom(zoom * (event.deltaY < 0 ? 1.25 : .8), event.clientX - box.left, event.clientY - box.top);
    }, {passive: false});
    setZoom(1);
}

if (importPreview && importForm && includedCount && totalCount) {
    const exclusions = new Map(
        Array.from(document.querySelectorAll(".exclude-region"), (checkbox) => [checkbox.value, checkbox]),
    );

    function updateCount() {
        const excluded = Array.from(exclusions.values()).filter((item) => item.checked).length;
        includedCount.textContent = interpolate(gettext("%(value1)s beholdes"), {value1: (Number(totalCount.value) - excluded)}, true);
        document.getElementById("import-excluded-warning")?.toggleAttribute("hidden", !excluded);
    }

    function updateExcludedRegion(regionId) {
        const checkbox = exclusions.get(regionId);
        const path = importPreview.querySelector(`[data-region-id="${regionId}"]`);
        const row = document.querySelector(`[data-region-row="${regionId}"]`);
        if (!checkbox || !path) return;

        checkbox.checked = !checkbox.checked;
        path.classList.toggle("is-excluded", checkbox.checked);
        if (row) row.classList.toggle("is-excluded", checkbox.checked);
        updateCount();
    }

    for (const [regionId, checkbox] of exclusions) {
        checkbox.addEventListener("change", () => {
            const path = importPreview.querySelector(`[data-region-id="${regionId}"]`);
            const row = document.querySelector(`[data-region-row="${regionId}"]`);
            path?.classList.toggle("is-excluded", checkbox.checked);
            row?.classList.toggle("is-excluded", checkbox.checked);
            updateCount();
        });

        const path = importPreview.querySelector(`[data-region-id="${regionId}"]`);
        path?.addEventListener("click", () => updateExcludedRegion(regionId));
        path?.addEventListener("keydown", (event) => {
            if (event.key === "Enter" || event.key === " ") {
                event.preventDefault();
                updateExcludedRegion(regionId);
            }
        });
    }

    importForm.addEventListener("submit", (event) => {
        if (Array.from(exclusions.values()).every((checkbox) => checkbox.checked)) {
            event.preventDefault();
            includedCount.textContent = gettext("Behold minst ett område");
        }
    });
}
})();
