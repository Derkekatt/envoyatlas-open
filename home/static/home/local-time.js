// Times in the reader's own time (29 December 2026, home/local_time.py).
// The server writes Norwegian time, so a page is right without this file too.
// The browser knows its own time zone; it is never sent to the site.
(() => {
    "use strict";
    // The month is a word: 5 January can never be read as 1 May.
    const format = new Intl.DateTimeFormat(document.documentElement.lang === "nb" ? "nb-NO" : "en-GB",
        {day: "numeric", month: "short", year: "numeric", hour: "2-digit", minute: "2-digit"});
    const moment = value => { const date = new Date(value || NaN); return Number.isFinite(date.getTime()) ? date : null; };
    const text = value => { const date = moment(value); return date ? format.format(date) : ""; };
    const labelled = value => `${text(value)} ${gettext("(din tid)")}`;

    function show(root = document) {
        for (const element of root.querySelectorAll("time[data-local-time]:not([data-own-time])")) {
            if (!moment(element.dateTime)) continue;
            const withLabel = element.dataset.localTime === "labelled";
            if (withLabel) element.title = element.textContent;  // the Norwegian time
            element.textContent = withLabel ? labelled(element.dateTime) : text(element.dateTime);
            element.dataset.ownTime = "";
        }
    }

    // A game notice is stored with the Norwegian time in its text.
    const notice = (value, times) => (times || []).reduce(
        (result, item) => moment(item.at) ? result.replace(item.text, () => labelled(item.at)) : result, value);

    // What a date field holds: the wall clock where the reader is.
    function wallClock(date) {
        const two = number => String(number).padStart(2, "0");
        return `${date.getFullYear()}-${two(date.getMonth() + 1)}-${two(date.getDate())}T${two(date.getHours())}:${two(date.getMinutes())}`;
    }

    // The organiser writes a deadline in their own time too. The form sends the
    // moment itself. Without «formdata» (Safari before 15) the field stays in
    // Norwegian time, and its label says so.
    function own(input) {
        if (!input.form || !("FormDataEvent" in window)) return;
        const start = moment(input.dataset.localInput), shown = start ? wallClock(start) : "";
        const typed = input.value !== input.defaultValue;  // restored by the browser when the reader goes back
        input.defaultValue = shown;
        if (!typed) input.value = shown;
        for (const label of input.labels) label.textContent = label.textContent.replace(gettext("(norsk tid)"), gettext("(din tid)"));
        input.form.addEventListener("formdata", event => {
            const chosen = moment(input.value);
            if (!chosen || !event.formData.has(input.name)) return;
            event.formData.set(input.name, input.value === shown ? input.dataset.localInput : chosen.toISOString());
        });
    }

    window.EnvoyTime = {text, show, notice};
    show();
    document.querySelectorAll("input[data-local-input]").forEach(own);
})();
