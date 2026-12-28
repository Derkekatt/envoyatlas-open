// The «Veiledninger» menu in the info pages (9 December 2026). It is a
// <details> element, so it opens and closes without this file. This file
// closes it on a click outside it and on Escape, as people expect of a menu.
(function () {
    "use strict";
    function menus() {
        return document.querySelectorAll("details[data-info-menu][open]");
    }
    document.addEventListener("click", function (event) {
        menus().forEach(function (menu) {
            if (!menu.contains(event.target)) menu.open = false;
        });
    });
    document.addEventListener("keydown", function (event) {
        if (event.key !== "Escape") return;
        menus().forEach(function (menu) {
            menu.open = false;
            var summary = menu.querySelector("summary");
            if (summary && menu.contains(document.activeElement)) summary.focus();
        });
    });
})();
