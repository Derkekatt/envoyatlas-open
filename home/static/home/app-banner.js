/* The banner about the app on the front page (8 December 2026). */
(() => {
    "use strict";
    const banner = document.querySelector("[data-app-banner]");
    if (!banner) return;
    const installed = window.matchMedia?.("(display-mode: standalone)").matches || navigator.standalone === true;
    let dismissed = false;
    try { dismissed = window.localStorage.getItem("envoyatlas-app-banner") === "hidden"; } catch (error) { dismissed = false; }
    if (installed || dismissed) return;
    const apple = /iPhone|iPad|iPod/.test(navigator.userAgent) || (navigator.platform === "MacIntel" && navigator.maxTouchPoints > 1);
    banner.querySelector("[data-app-banner-ios]").hidden = !apple;
    banner.hidden = false;
    banner.querySelector("[data-app-banner-close]").addEventListener("click", () => {
        banner.hidden = true;
        try { window.localStorage.setItem("envoyatlas-app-banner", "hidden"); } catch (error) { /* shown again next time */ }
    });
})();
