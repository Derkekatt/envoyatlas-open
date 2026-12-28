(() => {
    "use strict";
    // A small progress card for calculations on the server. The bar is honest
    // about what it knows: it shows the phase (sending, waiting in the queue,
    // calculating, loading the result) and the elapsed time. Within a phase it
    // moves forward slowly, but it never reaches the end before the server is
    // done. Nothing here changes data; it only reports what other code does.
    const PHASES = {send: [2, 14], queue: [14, 26], work: [26, 92], load: [92, 99], done: [100, 100]};
    const ORDER = ["send", "queue", "work", "load"];
    let root = null;
    let active = null;

    function element(tag, className, text) {
        const node = document.createElement(tag);
        if (className) node.className = className;
        if (text !== undefined) node.textContent = text;
        return node;
    }

    function build() {
        if (root) return root;
        root = element("div", "server-progress");
        root.hidden = true;
        const card = element("div", "server-progress-card");
        const head = element("div", "server-progress-head");
        const title = element("strong", "server-progress-title");
        title.id = "server-progress-title";
        const time = element("span", "server-progress-time");
        head.append(title, time);
        const track = element("div", "server-progress-track");
        track.setAttribute("role", "progressbar");
        track.setAttribute("aria-valuemin", "0");
        track.setAttribute("aria-valuemax", "100");
        track.setAttribute("aria-labelledby", "server-progress-title");
        track.append(element("div", "server-progress-fill"));
        const text = element("p", "server-progress-text");
        text.setAttribute("role", "status");
        text.setAttribute("aria-live", "polite");
        const steps = element("ol", "server-progress-steps");
        const labels = {send: gettext("Sender"), queue: gettext("I kø"), work: gettext("Beregner"), load: gettext("Henter resultat")};
        for (const name of ORDER) {
            const item = element("li", "", labels[name]);
            item.dataset.phase = name;
            steps.append(item);
        }
        card.append(head, track, text, steps);
        root.append(card);
        document.body.append(root);
        return root;
    }

    function start(title, {expected = 8, delay = 250} = {}) {
        build();
        if (active) active.close();
        const started = performance.now();
        let phase = "send";
        let phaseStarted = started;
        let message = gettext("Sender endringene til serveren …");
        let closed = false;
        let finalValue = null;
        root.querySelector(".server-progress-title").textContent = title;
        root.classList.remove("is-error", "is-done");
        const show = window.setTimeout(() => { if (!closed) root.hidden = false; }, delay);
        function render() {
            if (closed) return;
            const now = performance.now();
            const [low, high] = PHASES[phase];
            const seconds = (now - phaseStarted) / 1000;
            const share = phase === "work" ? expected : 3;
            const value = finalValue ?? low + (high - low) * (1 - Math.exp(-seconds / share));
            root.querySelector(".server-progress-fill").style.width = value.toFixed(1) + "%";
            root.querySelector(".server-progress-track").setAttribute("aria-valuenow", String(Math.round(value)));
            const elapsed = Math.round((now - started) / 1000);
            root.querySelector(".server-progress-time").textContent = interpolate(ngettext("%(seconds)s sekund", "%(seconds)s sekunder", elapsed), {seconds: elapsed}, true);
            const text = root.querySelector(".server-progress-text");
            if (text.textContent !== message) text.textContent = message;
            const current = ORDER.indexOf(phase);
            root.querySelectorAll(".server-progress-steps li").forEach((item) => {
                const index = ORDER.indexOf(item.dataset.phase);
                item.classList.toggle("is-current", index === current);
                item.classList.toggle("is-done", phase === "done" || index < current);
            });
        }
        const timer = window.setInterval(render, 200);
        render();
        const task = {
            phase(name, text) {
                if (closed || !PHASES[name]) return task;
                if (name !== phase) { phase = name; phaseStarted = performance.now(); }
                if (text) message = text;
                render();
                return task;
            },
            message(text) { message = text; render(); return task; },
            done(text) {
                phase = "done"; finalValue = 100; message = text || gettext("Ferdig.");
                root.classList.add("is-done"); render();
                window.setTimeout(() => task.close(), 900);
                return task;
            },
            fail(text) {
                finalValue = finalValue ?? (Number(root.querySelector(".server-progress-track").getAttribute("aria-valuenow")) || 0);
                message = text || gettext("Beregningen ble ikke fullført.");
                root.classList.add("is-error"); root.hidden = false; render();
                window.setTimeout(() => task.close(), 6000);
                return task;
            },
            close() {
                if (closed) return;
                closed = true;
                window.clearTimeout(show);
                window.clearInterval(timer);
                if (active === task) { active = null; root.hidden = true; }
            },
        };
        active = task;
        return task;
    }

    // Wait for a queued map calculation and report its phase. Resolves with
    // the last status payload from the existing job status endpoint.
    async function followJob(url, task, {interval = 1200} = {}) {
        let wait = interval;
        for (;;) {
            const response = await fetch(url, {headers: {Accept: "application/json"}, credentials: "same-origin", cache: "no-store"});
            if (!response.ok || response.redirected) throw new Error(gettext("Status for beregningen kunne ikke hentes."));
            const data = await response.json();
            if (data.status === "queued") task.phase("queue", data.position ? interpolate(gettext("Venter i kø. Plass i køen: %(position)s."), {position: data.position}, true) : data.message);
            else if (data.status === "running") task.phase("work", data.message);
            else return data;
            await new Promise((resolve) => window.setTimeout(resolve, wait));
            wait = Math.min(4000, wait * 1.15);
        }
    }

    // Forms that post to a calculation get the card automatically.
    document.addEventListener("submit", (event) => {
        const form = event.target;
        if (!(form instanceof HTMLFormElement) || !form.dataset.progressTitle || event.defaultPrevented) return;
        const task = start(form.dataset.progressTitle, {expected: Number(form.dataset.progressExpected) || 10});
        task.phase("work", form.dataset.progressText || gettext("Serveren beregner kartet. Siden åpnes når resultatet er klart."));
        // A normal navigation replaces the page; keep the card until then.
        window.addEventListener("pageshow", () => task.close(), {once: true});
    });

    window.serverProgress = Object.freeze({start, followJob});
})();
