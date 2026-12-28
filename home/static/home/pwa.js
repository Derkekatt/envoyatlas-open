/* The site as an app: registers the service worker and offers installation.
   In the installed app (9 December 2026) the window has no browser buttons,
   so the top bar gets «Tilbake» and «Last inn på nytt», and on a touch screen
   the page can be pulled down to load it again. */
(() => {
    "use strict";
    const script = document.currentScript;
    const url = script?.dataset.serviceWorker || "/sw.js";
    const gettext = window.gettext || (text => text);
    window.envoyAtlasServiceWorker = "serviceWorker" in navigator
        ? navigator.serviceWorker.register(url, {scope: "/"}).catch(() => null)
        : Promise.resolve(null);
    // Android and desktop browsers: offer "Install" where the page asks for it.
    let offer = null;
    const buttons = () => document.querySelectorAll("[data-install-app]");
    window.addEventListener("beforeinstallprompt", event => {
        event.preventDefault();
        offer = event;
        buttons().forEach(button => { button.hidden = false; });
    });
    window.addEventListener("appinstalled", () => { offer = null; buttons().forEach(button => { button.hidden = true; }); });

    // Loads the page again with a fresh GET, never by sending a form again.
    // Without the #fragment it is a real navigation, so the page is fetched.
    function reloadPage() {
        window.location.replace(window.location.href.split("#")[0]);
    }
    window.envoyAtlasReload = reloadPage;

    document.addEventListener("click", async event => {
        const reload = event.target.closest?.("[data-reload-page]");
        if (reload) { event.preventDefault(); reloadPage(); return; }
        const back = event.target.closest?.("[data-history-back]");
        if (back) {
            event.preventDefault();
            // The first page of the app has nothing to go back to: go to the front page.
            if (window.history.length > 1) window.history.back();
            else window.location.assign("/");
            return;
        }
        const button = event.target.closest?.("[data-install-app]");
        if (!button || !offer) return;
        const current = offer; offer = null;
        await current.prompt();
        buttons().forEach(item => { item.hidden = true; });
    });

    const media = query => window.matchMedia?.(query).matches;
    const installed = media("(display-mode: standalone)") || media("(display-mode: fullscreen)")
        || media("(display-mode: window-controls-overlay)") || navigator.standalone === true;
    if (!installed) return;
    // CSS also shows the buttons with @media (display-mode: standalone); the
    // class covers older iPhones, which only report navigator.standalone.
    document.documentElement.classList.add("is-installed-app");
    if (!("ontouchstart" in window)) return;

    // Pull to refresh, only from the very top of the page and never from a map,
    // a list that scrolls by itself, a form field or a panel such as the chat.
    const PULL = 90;
    let start = null, distance = 0, hint = null;
    function blocked(element) {
        for (let node = element; node && node !== document.body && node !== document.documentElement; node = node.parentElement) {
            if (node.matches?.("input, textarea, select, [contenteditable], dialog, [data-no-pull-refresh]")) return true;
            const style = window.getComputedStyle(node);
            if (style.position === "fixed" || style.touchAction === "none") return true;
            if (/(auto|scroll)/.test(style.overflowY) && node.scrollHeight > node.clientHeight) return true;
        }
        return false;
    }
    function showHint(ready) {
        if (!hint) {
            hint = document.createElement("div");
            hint.className = "app-pull-hint";
            hint.setAttribute("role", "status");
            document.body.append(hint);
        }
        hint.textContent = ready ? gettext("Slipp for å laste inn på nytt") : gettext("Dra ned for å laste inn på nytt");
        hint.classList.toggle("is-ready", ready);
        hint.style.setProperty("--pull", Math.min(distance, PULL * 1.4).toFixed(0) + "px");
        hint.hidden = false;
    }
    function reset() {
        start = null; distance = 0;
        if (hint) hint.hidden = true;
    }
    document.addEventListener("touchstart", event => {
        if (event.touches.length !== 1 || window.scrollY > 0 || blocked(event.target)) { reset(); return; }
        start = {x: event.touches[0].clientX, y: event.touches[0].clientY};
        distance = 0;
    }, {passive: true});
    document.addEventListener("touchmove", event => {
        if (!start) return;
        const dx = event.touches[0].clientX - start.x, dy = event.touches[0].clientY - start.y;
        // A sideways swipe or scrolling up is not a pull.
        if (dy <= 0 || Math.abs(dx) > dy || window.scrollY > 0) { reset(); return; }
        distance = dy;
        if (distance > 24) showHint(distance >= PULL);
    }, {passive: true});
    document.addEventListener("touchend", () => {
        const pulled = start && distance >= PULL;
        if (!pulled) { reset(); return; }
        if (hint) { hint.textContent = gettext("Laster inn på nytt …"); hint.classList.add("is-ready"); }
        start = null;
        reloadPage();
    }, {passive: true});
    document.addEventListener("touchcancel", reset, {passive: true});
})();
