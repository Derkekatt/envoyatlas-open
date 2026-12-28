/* «Endre navn» in the map editor (14 December 2026): saves only the name, without leaving the page,
   so unsaved work in the editor stays. Without JavaScript the form posts and the page reloads. */
(() => {
    "use strict";
    const form = document.getElementById("map-rename-form");
    const input = document.getElementById("map-rename-name");
    const title = document.querySelector(".editor-intro h1");
    const status = document.getElementById("map-rename-status");
    if (!form || !input || !title || !status) return;
    let busy = false;
    form.addEventListener("submit", async (event) => {
        event.preventDefault();
        if (busy) return;
        const name = input.value.trim().replace(/\s+/g, " ");
        if (!name) { status.textContent = gettext("Skriv inn et navn på opptil 100 tegn."); status.classList.add("save-error"); input.focus(); return; }
        busy = true;
        status.classList.remove("save-error");
        status.textContent = gettext("Lagrer navnet …");
        try {
            const response = await fetch(form.action, {method: "POST", credentials: "same-origin", body: new FormData(form),
                                                       headers: {"Accept": "application/json"}});
            let result = {};
            try { result = await response.json(); } catch { /* handled below */ }
            if (!response.ok || !result.name) throw new Error(result.error || gettext("Navnet kunne ikke lagres. Prøv igjen."));
            const old = title.textContent;
            title.textContent = result.name;
            input.value = result.name;
            if (document.title.startsWith(old)) document.title = result.name + document.title.slice(old.length);
            status.textContent = result.message;
        } catch (error) {
            status.textContent = error.message;
            status.classList.add("save-error");
        } finally {
            busy = false;
        }
    });
})();
