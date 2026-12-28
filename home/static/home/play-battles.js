/* The game master decides the battles (home/battles.py): the list beside the
   map. play-screen.js has the data, the map and the saving. The page without
   a map shows the same list in battles.html. */
(() => {
    "use strict";
    window.playBattles = ({node, save, changed}) => {
        const $ = id => document.getElementById(id);
        const panel = $("play-battles"), list = $("play-battles-list");
        // ``draft``: choices that are not saved yet, by battle ID.
        let battles = null, draft = {}, message = "", drawn = "";
        const choice = row => draft[row.id] ?? row.choice;
        const unsaved = () => Object.keys(draft).length > 0;

        function side(item) {
            const colour = node("span", {class: "play-battle-colour", "aria-hidden": "true"}), text = node("span");
            colour.style.backgroundColor = item.color;
            text.append(node("strong", {}, item.nation), " " + item.text);
            if (item.supports) text.append(node("small", {}, item.supports));
            return [colour, text];
        }
        function option(row, value, content) {
            const label = node("label"), input = node("input", {type: "radio", name: `battle-${row.id}`, value});
            input.checked = choice(row) === value;
            input.addEventListener("change", () => {
                if (value === row.choice) delete draft[row.id]; else draft[row.id] = value;
                message = "";
                status(); changed();
            });
            label.append(input, ...content);
            return label;
        }
        function battle(row) {
            const item = node("li", {class: `play-battle${row.choice ? " is-decided" : ""}`, "data-battle": row.id});
            const details = node("details"), summary = node("summary"), title = node("span"), body = node("div", {class: "play-battle-body"});
            details.open = !row.choice;
            title.append(node("strong", {}, row.title), node("small", {}, row.outcome || gettext("Ikke avgjort ennå")));
            summary.append(node("span", {class: "play-battle-number"}, row.number), title);
            if (row.note) body.append(node("p", {}, row.note));
            if (battles.can_decide) {
                const group = node("fieldset");
                group.append(node("legend", {}, gettext("Hvem vant?")), ...row.sides.map(value => option(row, value.value, side(value))));
                if (row.nobody) group.append(option(row, "-", [node("span", {}, row.nobody)]));
                group.append(option(row, "", [node("span", {}, gettext("Ikke avgjort ennå"))]));
                body.append(group);
            } else {
                const sides = node("ul", {class: "play-battle-sides"});
                for (const value of row.sides) { const line = node("li"); line.append(...side(value)); sides.append(line); }
                body.append(sides);
            }
            body.append(node("p", {class: "party-muted"}, row.usual));
            details.append(summary, body); item.append(details);
            return item;
        }
        function status(busy = false) {
            const decides = !!battles?.can_decide;
            $("play-battles-status").textContent = message || (unsaved() ? gettext("Valgene dine er ikke lagret ennå.") : battles?.status || "");
            $("play-battles-buttons").hidden = !decides;
            $("play-battles-rules").hidden = !decides || !battles.rows.some(row => !choice(row));
            for (const item of $("play-battles-buttons").querySelectorAll("button")) item.disabled = busy;
        }
        function render(next, {history = false, busy = false} = {}) {
            // Another window saved something, or this is another round: the
            // choices here belonged to the old list.
            if (next?.stamp !== battles?.stamp) { draft = {}; message = ""; }
            battles = next || null;
            panel.hidden = !battles;
            const signature = battles ? JSON.stringify([battles.rows, battles.can_decide, history]) : "";
            if (signature !== drawn) {
                const focused = list.contains(document.activeElement) ? document.activeElement : null;
                drawn = signature;
                list.replaceChildren(...(battles?.rows || []).map(battle));
                if (focused?.name) [...list.querySelectorAll("input")].find(item => item.name === focused.name && item.value === focused.value)?.focus({preventScroll: true});
            }
            if (!battles) return;
            $("play-battles-title").textContent = battles.can_decide ? gettext("Avgjør slagene") : gettext("Slagene i denne runden");
            $("play-battles-text").textContent = battles.text;
            status(busy);
        }
        // From a click on the map: open the battle in the list.
        function show(id, {focus = false} = {}) {
            for (const item of list.children) {
                const chosen = item.dataset.battle === id;
                item.classList.toggle("is-selected", chosen);
                if (!chosen) continue;
                item.querySelector("details").open = true;
                item.scrollIntoView({block: "nearest"});
                if (focus) (item.querySelector("input:checked") || item.querySelector("summary")).focus({preventScroll: true});
            }
        }
        // The battle in a province, or else the one that its unit takes part in.
        function at(place) {
            const base = value => String(value).split("/")[0], rows = battles?.rows || [];
            return rows.find(row => row.places.includes(base(place))) || rows.find(row => row.sides.some(item => base(item.value) === base(place))) || null;
        }
        const send = step => save({action: "battles", step, stamp: battles.stamp, choices: Object.fromEntries(battles.rows.map(row => [row.id, choice(row)]))});
        $("play-battles-save").addEventListener("click", () => send("save"));
        $("play-battles-rules").addEventListener("click", () => send("rules"));
        $("play-battles-complete").addEventListener("click", () => send("complete"));
        return {render, show, at, unsaved, say: text => { message = text; status(); },
            reveal: () => panel.scrollIntoView({block: "nearest"})};
    };
})();
