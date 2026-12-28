// «Kopier innstillinger» (16 December 2026): copies a short list of the
// party's main settings and its link. Where the browser does not allow
// copying, the text is shown and selected so the player can copy it.
(function () {
    "use strict";
    var box = document.querySelector("[data-copy-settings]");
    if (!box) return;
    var text = box.querySelector("textarea");
    var details = box.querySelector("[data-copy-settings-details]");
    var button = box.querySelector("[data-copy-settings-button]");
    var status = box.querySelector("[data-copy-settings-status]");
    var gettext = window.gettext || function (value) { return value; };

    function say(value) {
        if (status) status.textContent = value;
    }

    function fallback() {
        if (details) details.open = true;
        text.focus();
        text.select();
        text.setSelectionRange(0, text.value.length);
        var copied = false;
        try {
            copied = document.execCommand("copy");
        } catch (error) {
            copied = false;
        }
        say(copied ? gettext("Innstillingene er kopiert. Lim dem inn der du vil vise dem.")
                   : gettext("Teksten er merket. Kopier den med Ctrl+C, eller hold fingeren på den på mobilen."));
    }

    text.addEventListener("focus", function () { text.select(); });
    button.addEventListener("click", function () {
        if (navigator.clipboard && window.isSecureContext) {
            navigator.clipboard.writeText(text.value).then(function () {
                say(gettext("Innstillingene er kopiert. Lim dem inn der du vil vise dem."));
            }, fallback);
        } else {
            fallback();
        }
    });
})();
