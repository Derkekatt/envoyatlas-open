(() => {
    "use strict";
    if (document.documentElement.dataset.catalogConnected) return;
    document.documentElement.dataset.catalogConnected = "true";
    const search = document.querySelector("#catalog-filter-form");
    if (search && window.ResizeObserver) new ResizeObserver(() => {
        document.documentElement.style.setProperty("--catalog-search-height", `${search.getBoundingClientRect().height + 24}px`);
    }).observe(search);
    document.querySelectorAll("[data-region-range]").forEach(range => {
        const from = range.querySelector("[data-range-from-input]"), to = range.querySelector("[data-range-to-input]");
        function update(changed) {
            if (+from.value > +to.value) {
                if (changed === from) to.value = from.value;
                else from.value = to.value;
            }
            range.querySelector("[data-range-from]").textContent = from.value;
            range.querySelector("[data-range-to]").textContent = to.value;
            const span = +from.max - +from.min || 1;
            range.style.setProperty("--range-from", `${(+from.value - +from.min) / span * 100}%`);
            range.style.setProperty("--range-to", `${(+to.value - +to.min) / span * 100}%`);
            if (changed) {
                range.querySelector("[data-range-from-value]").value = from.value === from.min ? "" : from.value;
                range.querySelector("[data-range-to-value]").value = to.value === to.max ? "" : to.value;
            }
        }
        from.addEventListener("input", () => update(from));
        to.addEventListener("input", () => update(to));
        update();
    });
    function selectCards(group) {
        const checked = group.querySelector('input[type="radio"]:checked');
        if (!checked) return;
        group.querySelectorAll(".catalog-card-selectable").forEach(card => {
            const selected = card.dataset.catalogId === checked.value;
            card.classList.toggle("is-selected", selected);
            card.querySelector("[data-catalog-choose]")?.setAttribute("aria-pressed", String(selected));
        });
    }
    document.querySelectorAll("[data-catalog-picker]").forEach(group => {
        selectCards(group);
        group.addEventListener("change", event => {if (event.target.matches('input[type="radio"]')) selectCards(group);});
        group.addEventListener("click", event => {
            const card = event.target.closest(".catalog-card-selectable");
            if (!card || event.target.closest("a,button,input,select,textarea,label,summary")) return;
            const radio = card.querySelector('input[type="radio"]');
            if (radio) {radio.checked = true;radio.dispatchEvent(new Event("change", {bubbles: true}));}
        });
    });
    function syncReaction(kind, id, data) {
        document.querySelectorAll(".catalog-card").forEach(card => {
            if (card.dataset.catalogKind !== kind || card.dataset.catalogId !== id) return;
            card.querySelectorAll("[data-catalog-like-count]").forEach(count => {count.textContent = interpolate(ngettext("%(count)s likerklikk", "%(count)s likerklikk", data.likes), {count: data.likes}, true);});
            card.querySelectorAll("[data-catalog-reaction]").forEach(form => {
                const liked = form.dataset.action === "like", enabled = liked ? data.liked : data.favorite;
                const button = form.querySelector("button");
                button.setAttribute("aria-pressed", String(enabled));
                button.querySelector("[aria-hidden]").textContent = liked ? enabled ? "♥" : "♡" : enabled ? "★" : "☆";
                button.querySelector("[data-reaction-label]").textContent = liked ? enabled ? gettext("Likt") : gettext("Lik") : enabled ? gettext("Stjernemerket") : gettext("Favoritt");
                form.elements.enabled.value = enabled ? "no" : "yes";
            });
        });
    }
    let favoriteRefresh = 0;
    async function refreshFavorites() {
        const current = document.querySelector("#catalog-favorites");
        if (!current) return;
        const revision = ++favoriteRefresh, url = new URL(location.href);
        url.searchParams.set("category", "favorites");
        const response = await fetch(url, {credentials: "same-origin"});
        if (!response.ok || response.redirected) return;
        const page = new DOMParser().parseFromString(await response.text(), "text/html");
        const replacement = page.querySelector("#catalog-favorites");
        if (replacement && revision === favoriteRefresh) {
            current.replaceWith(replacement);
            if (new URL(location.href).searchParams.get("category") === "favorites") {
                const count = page.querySelector(".catalog-result-count");
                if (count) document.querySelector(".catalog-result-count").textContent = count.textContent;
            }
        }
    }
    document.addEventListener("submit", async event => {
            const form = event.target.closest("[data-catalog-reaction]");
            if (!form) return;
            if (!window.fetch || !window.FormData) return;
            event.preventDefault();
            const button = form.querySelector("button"), card = form.closest(".catalog-card");
            const status = card.querySelector(".catalog-reaction-status");
            if (button.disabled) return;
            button.disabled = true;status.textContent = gettext("Lagrer …");
            try {
                const response = await fetch(form.getAttribute("action"), {method: "POST", credentials: "same-origin", headers: {Accept: "application/json"}, body: new FormData(form)});
                if (response.redirected && new URL(response.url).pathname.includes("/accounts/")) {location.assign(response.url);return;}
                const isJSON = response.headers.get("Content-Type")?.includes("application/json");
                const data = isJSON ? await response.json() : {};
                if (!response.ok) throw new Error(data.error || gettext("Markeringen kunne ikke lagres. Prøv igjen."));
                if (!isJSON || typeof data.liked !== "boolean" || typeof data.favorite !== "boolean" || !Number.isInteger(data.likes)) throw new Error(gettext("Svaret kunne ikke bekreftes. Last siden på nytt før du prøver igjen."));
                syncReaction(form.dataset.kind, form.dataset.id, data);
                status.textContent = form.dataset.action === "like" ? data.liked ? gettext("Likerklikk lagret.") : gettext("Likerklikk fjernet.") : data.favorite ? gettext("Lagret som din private favoritt.") : gettext("Favoritt fjernet.");
                if (form.dataset.action === "favorite") {
                    try { await refreshFavorites(); }
                    catch (_) { status.textContent += gettext(" Last siden på nytt for å oppdatere favorittlisten."); }
                }
            } catch (error) {status.textContent = error.message || gettext("Nettverksfeil. Markeringen er ikke bekreftet lagret.");}
            finally {button.disabled = false;}
    });
    document.querySelectorAll("[data-catalog-back]").forEach(link => {
        try {
            const previous = new URL(document.referrer);
            if (previous.origin === location.origin && !previous.pathname.includes("/catalog/")) link.href = previous.href;
        } catch (_) { /* A direct visit uses the normal overview link. */ }
    });
})();
