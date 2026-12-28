/* Carry the not-yet-created setup's name/selection through shared GET filters.
 * Selecting or filtering never creates a map/setup. Only explicit POST does.
 */
(() => {
    "use strict";
    const editor = document.querySelector("form[data-catalog-carry]");
    if (!editor) return;
    const fields = ["name", "map_id", "map_version", "next"];
    const carried = () => fields.map(name => [name, editor.elements.namedItem(name)?.value || ""]);
    for (const filter of document.querySelectorAll("form.catalog-filters")) {
        filter.addEventListener("submit", () => {
            for (const [name, value] of carried()) {
                let input = filter.querySelector(`input[type="hidden"][name="${name}"]`);
                if (!input) {
                    input = document.createElement("input");
                    input.type = "hidden"; input.name = name; filter.append(input);
                }
                input.value = value;
            }
        });
    }
    for (const link of document.querySelectorAll(".catalog-sections a, .catalog-section a, .catalog-filters a, a[data-catalog-more]")) {
        const destination = new URL(link.href, location.href);
        if (destination.origin !== location.origin || destination.pathname !== location.pathname) continue;
        link.addEventListener("click", () => {
            const target = new URL(link.href, location.href);
            for (const [name, value] of carried()) target.searchParams.set(name, value);
            link.href = target.href;
        });
    }
})();
