/* Applies the account's light/dark choice to the administrator pages.
   A static file instead of an inline script, so the Content Security Policy
   can forbid inline scripts everywhere. Loaded without defer: it must run
   before the page is painted. */
(function () {
    const script = document.currentScript;
    const theme = script ? script.dataset.theme : "";
    if (theme === "dark" || theme === "light") {
        document.documentElement.dataset.theme = theme;
    }
})();
