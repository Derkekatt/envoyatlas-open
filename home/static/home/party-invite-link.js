// «Kopier lenke» in the lobby (9 December 2026): copies the invite link.
// Where the browser does not allow copying, the link is selected so the
// player can copy it themselves.
(function () {
    "use strict";
    var box = document.querySelector("[data-invite-link]");
    if (!box) return;
    var input = box.querySelector("input");
    var button = box.querySelector("[data-copy-invite]");
    var status = document.querySelector("[data-copy-status]");
    var gettext = window.gettext || function (text) { return text; };

    function say(text) {
        if (status) status.textContent = text;
    }

    function selectLink() {
        input.focus();
        input.select();
        input.setSelectionRange(0, input.value.length);
    }

    function fallback() {
        selectLink();
        var copied = false;
        try {
            copied = document.execCommand("copy");
        } catch (error) {
            copied = false;
        }
        say(copied ? gettext("Lenken er kopiert. Lim den inn i en melding.")
                   : gettext("Lenken er merket. Kopier den med Ctrl+C, eller hold fingeren på den på mobilen."));
    }

    input.addEventListener("focus", selectLink);
    button.addEventListener("click", function () {
        if (navigator.clipboard && window.isSecureContext) {
            navigator.clipboard.writeText(input.value).then(function () {
                say(gettext("Lenken er kopiert. Lim den inn i en melding."));
            }, fallback);
        } else {
            fallback();
        }
    });
})();
