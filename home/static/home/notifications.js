/* Turn push notifications on or off for this device (account → Varsler). */
(() => {
    "use strict";
    const section = document.querySelector("[data-push]");
    const enable = section?.querySelector("[data-push-enable]");
    if (!section || !enable) return;
    const status = section.querySelector("[data-push-status]");
    const testButton = section.querySelector("[data-push-test]"), disable = section.querySelector("[data-push-disable]");
    const csrf = document.querySelector("[name=csrfmiddlewaretoken]")?.value || "";
    const say = text => { if (status) status.textContent = text; };
    const supported = "serviceWorker" in navigator && "PushManager" in window && "Notification" in window;
    const standalone = window.matchMedia?.("(display-mode: standalone)").matches || navigator.standalone === true;
    const apple = /iPhone|iPad|iPod/.test(navigator.userAgent) || (navigator.platform === "MacIntel" && navigator.maxTouchPoints > 1);

    function show(on) {
        enable.hidden = on; testButton.hidden = !on; disable.hidden = !on;
    }
    function keyBytes(text) {
        const padded = (text + "=".repeat((4 - text.length % 4) % 4)).replace(/-/g, "+").replace(/_/g, "/");
        return Uint8Array.from(atob(padded), character => character.charCodeAt(0));
    }
    async function post(url, body) {
        const response = await fetch(url, {method: "POST", credentials: "same-origin",
            headers: {"Content-Type": "application/json", "X-CSRFToken": csrf, "Accept": "application/json"},
            body: JSON.stringify(body)});
        const result = await response.json().catch(() => ({}));
        if (!response.ok) throw new Error(result.error || gettext("Det gikk ikke. Prøv igjen."));
        return result;
    }
    async function registration() {
        const registered = await (window.envoyAtlasServiceWorker || Promise.resolve(null));
        return registered || await navigator.serviceWorker.ready;
    }

    if (!supported) {
        enable.hidden = true;
        section.querySelector(apple && !standalone ? "[data-push-ios]" : "[data-push-unsupported]").hidden = false;
        say("");
        return;
    }
    if (apple && !standalone) section.querySelector("[data-push-ios]").hidden = false;

    (async () => {
        const current = await (await registration()).pushManager.getSubscription();
        if (current && Notification.permission === "granted") {
            show(true);
            say(gettext("Varsler er slått på for denne enheten."));
            // Keeps the device tied to the account that is logged in now.
            post(section.dataset.subscribeUrl, current.toJSON()).catch(() => {});
        }
    })().catch(() => {});

    enable.addEventListener("click", async () => {
        enable.disabled = true;
        try {
            const permission = await Notification.requestPermission();
            if (permission !== "granted") {
                say(gettext("Varsler er blokkert. Tillat varsler for envoyatlas.site i nettleserens innstillinger, og prøv igjen."));
                return;
            }
            const subscription = await (await registration()).pushManager.subscribe({
                userVisibleOnly: true, applicationServerKey: keyBytes(section.dataset.publicKey)});
            await post(section.dataset.subscribeUrl, subscription.toJSON());
            say(gettext("Varsler er slått på for denne enheten."));
            window.setTimeout(() => window.location.reload(), 800);
        } catch (error) {
            say(error.message || gettext("Det gikk ikke. Prøv igjen."));
        } finally {
            enable.disabled = false;
        }
    });
    testButton.addEventListener("click", async () => {
        testButton.disabled = true;
        try {
            await post(section.dataset.testUrl, {});
            say(gettext("Prøven er sendt. Den kommer om noen sekunder."));
        } catch (error) {
            say(error.message);
        } finally {
            testButton.disabled = false;
        }
    });
    disable.addEventListener("click", async () => {
        disable.disabled = true;
        try {
            const subscription = await (await registration()).pushManager.getSubscription();
            if (subscription) {
                await post(section.dataset.removeUrl, {endpoint: subscription.endpoint}).catch(() => {});
                await subscription.unsubscribe();
            }
            say(gettext("Denne enheten får ikke lenger varsler."));
            window.setTimeout(() => window.location.reload(), 800);
        } catch (error) {
            say(error.message);
        } finally {
            disable.disabled = false;
        }
    });
})();
