// A huge map is drawn by the map worker the first time (15 December 2026,
// stored_layout_queue.py). Until then the page shows «Kartet tegnes …» in its
// place; this asks every few seconds whether it is ready and then shows it.
// A page that was sent with a form, or where something has been typed, is not
// loaded again by itself: then a button does it, so nothing is lost.
(() => {
    "use strict";
    const typed = () => [...document.querySelectorAll("input, textarea, select")].some(item => {
        if (item.type === "hidden" || item.disabled) return false;
        if (item.tagName === "SELECT") return [...item.options].some(option => option.selected !== option.defaultSelected);
        if (item.type === "checkbox" || item.type === "radio") return item.checked !== item.defaultChecked;
        return item.value !== item.defaultValue;
    });
    document.querySelectorAll("[data-map-layout-status]").forEach(box => {
        if (box.dataset.mapLayoutWatched || box.hasAttribute("data-map-layout-failed")) return;
        box.dataset.mapLayoutWatched = "true";
        const text = box.querySelector("[data-map-layout-text]") || box;
        let checks = 0;
        function ready() {
            const reload = box.hasAttribute("data-map-layout-reload");
            if (reload && !typed()) {
                window.location.reload();
                return;
            }
            text.textContent = reload ? gettext("Kartet er klart. Last inn siden på nytt for å se det.")
                : gettext("Kartet er klart. Åpne siden på nytt for å se det.");
            if (reload) {
                const button = document.createElement("button");
                button.type = "button";
                button.className = "button button-secondary";
                button.textContent = gettext("Last inn på nytt");
                button.addEventListener("click", () => window.location.reload());
                box.append(button);
            }
        }
        async function check() {
            let state = "";
            try {
                const response = await fetch(box.dataset.mapLayoutStatus, {credentials: "same-origin", cache: "no-store"});
                if (response.ok) state = (await response.json()).state || "";
            } catch (_) {
                state = "";
            }
            if (state === "ready" || state === "missing") {
                ready();
                return;
            }
            if (state === "failed") {
                text.textContent = gettext("Kartet kunne ikke tegnes akkurat nå. Prøv igjen litt senere.");
                return;
            }
            checks += 1;
            // Every three seconds for the first minute, then less often.
            window.setTimeout(check, checks < 20 ? 3000 : 10000);
        }
        window.setTimeout(check, 2000);
    });
})();
