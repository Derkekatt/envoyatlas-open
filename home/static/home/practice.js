// «Øv mot datamaskinen»: show the chosen map at once. Without JavaScript the
// button «Vis kartet» does the same.
(() => {
    "use strict";
    const select = document.querySelector("[data-practice-setup]");
    if (!select) return;
    select.addEventListener("change", () => select.form.submit());
    select.form.querySelector("button").hidden = true;
})();
