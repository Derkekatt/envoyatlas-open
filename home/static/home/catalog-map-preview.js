(() => {
    "use strict";
    if (!window.mapZoom || typeof HTMLDialogElement === "undefined") return;
    const registered = new WeakSet();
    let active;

    function closePreview() {
        if (!active) return;
        const {dialog, svg, trigger} = active;
        active = null;
        window.mapZoom.destroy(svg);
        dialog.close();
        dialog.remove();
        if (trigger.isConnected) trigger.focus({preventScroll: true});
    }

    function openPreview(source, trigger) {
        closePreview();
        const dialog = document.createElement("dialog");
        dialog.className = "catalog-map-dialog";
        dialog.setAttribute("aria-labelledby", "catalog-map-dialog-title");
        const header = document.createElement("div");
        header.className = "catalog-map-dialog-header";
        const heading = document.createElement("h2");
        heading.id = "catalog-map-dialog-title";
        heading.textContent = source.closest(".catalog-card")?.querySelector("h3")?.textContent.trim()
            || gettext("Kartforhåndsvisning");
        const close = document.createElement("button");
        close.type = "button";
        close.className = "button button-secondary";
        close.textContent = gettext("Lukk");
        close.addEventListener("click", closePreview);
        header.append(heading, close);
        const stage = document.createElement("div");
        stage.className = "catalog-map-dialog-stage";
        const svg = source.cloneNode(true);
        svg.removeAttribute("id");
        svg.setAttribute("role", "group");
        svg.setAttribute("data-map-zoom", "");
        svg.setAttribute("data-map-full-viewbox", source.getAttribute("viewBox"));
        stage.append(svg);
        dialog.append(header, stage);
        document.body.append(dialog);
        active = {dialog, svg, trigger};
        dialog.addEventListener("cancel", event => { event.preventDefault(); closePreview(); });
        dialog.addEventListener("click", event => {
            if (event.target !== dialog) return;
            const bounds = dialog.getBoundingClientRect();
            if (event.clientX < bounds.left || event.clientX > bounds.right
                || event.clientY < bounds.top || event.clientY > bounds.bottom) closePreview();
        });
        dialog.showModal();
        window.mapZoom.register(svg);
        close.focus({preventScroll: true});
    }

    function register(root = document) {
        const svgs = [...root.querySelectorAll(".catalog-preview svg")];
        if (root.matches?.(".catalog-preview svg")) svgs.push(root);
        for (const source of svgs) {
            if (registered.has(source) || !source.getAttribute("viewBox")) continue;
            registered.add(source);
            const preview = source.closest(".catalog-preview");
            let host = preview;
            // Party previews are links. Keep the new button outside the link,
            // and let the original link and card-selection behaviour continue.
            if (preview.tagName === "A") {
                host = document.createElement("div");
                host.className = "catalog-map-preview-wrap";
                preview.before(host);
                host.append(preview);
            }
            const button = document.createElement("button");
            button.type = "button";
            button.className = "catalog-map-enlarge";
            button.setAttribute("data-catalog-map-open", "");
            button.setAttribute("aria-haspopup", "dialog");
            button.textContent = gettext("Forstørr kartet");
            const name = source.closest(".catalog-card")?.querySelector("h3")?.textContent.trim();
            if (name) button.setAttribute("aria-label", interpolate(gettext("Forstørr kartet «%(name)s»"), {name}, true));
            button.addEventListener("click", event => {
                event.preventDefault(); event.stopPropagation();
                openPreview(source, button);
            });
            host.append(button);
        }
    }
    register();
    new MutationObserver(mutations => {
        for (const mutation of mutations) for (const node of mutation.addedNodes) {
            if (node.nodeType === Node.ELEMENT_NODE) register(node);
        }
    }).observe(document.body, {childList: true, subtree: true});
})();
