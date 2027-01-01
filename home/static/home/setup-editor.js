(() => {
    "use strict";
    const form = document.getElementById("setup-editor");
    if (!form) return;
    let data = JSON.parse(document.getElementById("setup-data").textContent);
    const board = JSON.parse(document.getElementById("setup-map-rules").textContent);
    const coastDisplay = JSON.parse(document.getElementById("setup-coast-display")?.textContent || "{}");
    const unitAnchors = JSON.parse(document.getElementById("setup-unit-anchors")?.textContent || "{}");
    const coastLabel = (regionId, code) => {
        const name = coastDisplay[regionId]?.[code]?.name || code;
        return window.mapCoastName?.(name) ?? name;
    };
    const regions = new Map(board.regions.map(region => [region.id, region]));
    const isBlocked = region => region?.terrain === "blocked" || region?.region_kind === "blocked";
    let revision = Number(form.dataset.revision), selected = "", dirty = false, saving = null;
    const removed = new Set();
    const $ = id => document.getElementById(id);
    const status = $("setup-save-status");
    // A home centre may belong to several countries (29 December 2026). As on
    // the server, homes has the first one and shared_homes the others.
    const homeNations = id => data.homes[id] ? [data.homes[id], ...(data.shared_homes?.[id] || [])] : [];
    function setHomeNations(id, nations) {
        const [first, ...others] = nations, shared = {...data.shared_homes};
        if (first) data.homes[id] = first; else delete data.homes[id];
        if (others.length) shared[id] = others; else delete shared[id];
        if (Object.keys(shared).length) data.shared_homes = shared; else delete data.shared_homes;
    }
    const homeNames = id => data.nations.filter(nation => homeNations(id).includes(nation.id)).map(nation => nation.name).join(", ");
    const counts = () => {
        const result = new Map(data.nations.map(n => [n.id, {territories: 0, supply_centers: 0, homes: 0, units: 0}]));
        const add = (field, id) => { if (result.has(id)) result.get(id)[field]++; };
        ["territories", "supply_centers"].forEach(field => Object.values(data[field]).forEach(id => add(field, id)));
        Object.keys(data.homes).forEach(place => homeNations(place).forEach(id => add("homes", id)));
        data.units.forEach(unit => add("units", unit.nation));
        return result;
    };
    const localIssues = () => {
        const issues = [];
        const playerChoice = data.units.length === 0;
        if (data.nations.length < 2) issues.push(gettext("Legg til minst to spillbare land før partiet åpnes."));
        const totals = counts();
        data.nations.forEach(nation => {
            const total = totals.get(nation.id), missing = [];
            if (!total.homes) missing.push(gettext("hjemmesenter"));
            if (!total.supply_centers) missing.push(gettext("startsenter"));
            if (!playerChoice && !total.units) missing.push(gettext("startenhet"));
            if (missing.length) issues.push(interpolate(gettext("%(value1)s mangler %(value2)s."), {value1: (nation.name), value2: (missing.join(", "))}, true));
            if (playerChoice && total.homes && total.supply_centers && !Object.keys(data.homes).some(id =>
                homeNations(id).includes(nation.id) && data.supply_centers[id] === nation.id && ["land", "coast"].includes(regions.get(id)?.terrain))) {
                issues.push(interpolate(gettext("%(value1)s mangler et eid hjemmesenter på land eller kyst som kan brukes som startsted."), {value1: (nation.name)}, true));
            }
        });
        return issues;
    };
    // Balance and colours (15 December 2026), from the AI map workshop:
    // moves between regions, neutral supply centres near each country,
    // home centres that touch, and colours that are hard to tell apart.
    const neighbours = new Map();
    board.regions.forEach(region => { if (!isBlocked(region)) neighbours.set(region.id, new Set()); });
    (board.connections || []).forEach(link => {
        const a = String(link.from).split("/")[0], b = String(link.to).split("/")[0];
        if (a !== b && neighbours.has(a) && neighbours.has(b)) { neighbours.get(a).add(b); neighbours.get(b).add(a); }
    });
    function movesFrom(sources) {
        const seen = new Map(sources.filter(id => neighbours.has(id)).map(id => [id, 0]));
        const queue = Array.from(seen.keys());
        for (let index = 0; index < queue.length; index++) {
            const id = queue[index];
            neighbours.get(id).forEach(other => { if (!seen.has(other)) { seen.set(other, seen.get(id) + 1); queue.push(other); } });
        }
        return seen;
    }
    function lab(hex) {
        const rgb = [1, 3, 5].map(i => parseInt(hex.slice(i, i + 2), 16) / 255).map(c => c > 0.04045 ? ((c + 0.055) / 1.055) ** 2.4 : c / 12.92);
        const x = (rgb[0] * 0.4124 + rgb[1] * 0.3576 + rgb[2] * 0.1805) / 0.95047, y = rgb[0] * 0.2126 + rgb[1] * 0.7152 + rgb[2] * 0.0722;
        const z = (rgb[0] * 0.0193 + rgb[1] * 0.1192 + rgb[2] * 0.9505) / 1.08883;
        const f = t => t > 0.008856 ? Math.cbrt(t) : 7.787 * t + 16 / 116;
        return [116 * f(y) - 16, 500 * (f(x) - f(y)), 200 * (f(y) - f(z))];
    }
    const difference = (a, b) => Math.hypot(a[0] - b[0], a[1] - b[1], a[2] - b[2]);
    // Neutral land and sea in the light and dark themes (theme.css).
    const themeColours = ["#ece0bd", "#a7d5ea", "#4b4632", "#0d3d57"].map(lab);
    const MANY = 20, MEET = 3;
    function balance() {
        const homes = new Map(data.nations.map(nation => [nation.id, []]));
        Object.keys(data.homes).forEach(id => homeNations(id).forEach(owner => homes.get(owner)?.push(id)));
        const reach = new Map(data.nations.map(nation => [nation.id, movesFrom(homes.get(nation.id))]));
        const rows = new Map(data.nations.map(nation => [nation.id, {nation, homes: homes.get(nation.id).length, near: 0, share: 0, touching: new Set()}]));
        const neutral = board.regions.filter(region => region.supply_center && !isBlocked(region) && !data.supply_centers[region.id]);
        neutral.forEach(region => {
            let best = Infinity, nearest = [];
            data.nations.forEach(nation => {
                const moves = reach.get(nation.id).get(region.id) ?? Infinity;
                if (moves <= 2) rows.get(nation.id).near++;
                if (moves < best) { best = moves; nearest = [nation.id]; } else if (moves === best && moves < Infinity) nearest.push(nation.id);
            });
            if (best < Infinity) nearest.forEach(id => { rows.get(id).share += 1 / nearest.length; });
        });
        data.nations.forEach(nation => homes.get(nation.id).forEach(home => (neighbours.get(home) || []).forEach(other => homeNations(other).forEach(owner => {
            if (owner !== nation.id && rows.has(owner)) rows.get(nation.id).touching.add(owner);
        }))));
        const pairs = [];
        data.nations.forEach((first, index) => data.nations.slice(index + 1).forEach(second => {
            const moves = Math.min(Infinity, ...homes.get(second.id).map(id => reach.get(first.id).get(id) ?? Infinity));
            pairs.push({a: first.id, b: second.id, moves});
        }));
        return {rows, pairs, neutral: neutral.length, homes};
    }
    function renderBalance() {
        const {rows, pairs, neutral, homes} = balance();
        const names = new Map(data.nations.map(nation => [nation.id, nation.name]));
        const number = new Intl.NumberFormat(document.documentElement.lang || undefined, {maximumFractionDigits: 1});
        const playing = data.nations.filter(nation => homes.get(nation.id).length);
        const summary = $("setup-balance-summary"), warnings = [], body = $("setup-balance-rows");
        if (!playing.length) {
            summary.textContent = gettext("Gi landene hjemmesentre for å se balansen.");
        } else {
            summary.textContent = interpolate(gettext("Nøytrale SC: %(neutral)s. Land: %(nations)s. Nøytrale SC nærmest hvert land, i snitt: %(share)s."),
                {neutral, nations: data.nations.length, share: number.format(neutral / data.nations.length)}, true);
            playing.forEach(nation => {
                const near = rows.get(nation.id).near;
                if (near === 0) warnings.push(interpolate(gettext("%(nation)s har ingen nøytrale SC innen to trekk."), {nation: nation.name}, true));
                else if (near < 2) warnings.push(interpolate(gettext("%(nation)s har bare ett nøytralt SC innen to trekk."), {nation: nation.name}, true));
            });
            const touching = Array.from(rows.values()).reduce((sum, row) => sum + row.touching.size, 0) / 2;
            if (touching) warnings.push(interpolate(gettext("Par av land med hjemmesentre som grenser til hverandre: %(count)s. De møtes i første trekk (se tabellen)."), {count: touching}, true));
        }
        const colours = new Map(data.nations.map(nation => [nation.id, lab(nation.color)]));
        const alike = pairs.filter(pair => (data.nations.length <= MANY || pair.moves <= MEET) && difference(colours.get(pair.a), colours.get(pair.b)) < 20);
        alike.slice(0, 8).forEach(pair => warnings.push(interpolate(gettext("%(first)s og %(second)s har farger som er vanskelige å skille."),
            {first: names.get(pair.a), second: names.get(pair.b)}, true)));
        if (alike.length > 8) warnings.push(interpolate(gettext("Flere par med farger som er vanskelige å skille: %(count)s."), {count: alike.length - 8}, true));
        data.nations.filter(nation => themeColours.some(theme => difference(colours.get(nation.id), theme) < 18)).forEach(nation =>
            warnings.push(interpolate(gettext("%(nation)s har en farge som ligner nøytralt land eller hav."), {nation: nation.name}, true)));
        $("setup-balance-warnings").replaceChildren(...warnings.map(text => { const item = document.createElement("li"); item.textContent = text; return item; }));
        body.replaceChildren(...data.nations.map(nation => {
            const row = rows.get(nation.id), tr = document.createElement("tr");
            const name = document.createElement("th"); name.scope = "row";
            const swatch = document.createElement("span"); swatch.className = "setup-balance-swatch"; swatch.style.background = nation.color;
            name.append(swatch, nation.name);
            const cells = [row.homes, row.near, number.format(row.share),
                Array.from(row.touching).map(id => names.get(id)).sort((x, y) => x.localeCompare(y)).join(", ") || "–"].map(value => {
                const cell = document.createElement("td"); cell.textContent = value; return cell;
            });
            tr.append(name, ...cells); return tr;
        }));
    }
    function suggestColours() {
        // Countries that meet early get the biggest differences; far apart they may look alike when there are many.
        const {pairs} = balance();
        const many = data.nations.length > MANY;
        const want = moves => moves <= 1 ? 50 : moves === 2 ? 38 : moves === MEET ? 28 : many ? 0 : 30;
        const links = new Map(data.nations.map(nation => [nation.id, []]));
        pairs.forEach(({a, b, moves}) => { const goal = want(moves); if (goal) { links.get(a).push([b, goal]); links.get(b).push([a, goal]); } });
        const pool = [];
        for (let r = 0; r < 256; r += 17) for (let g = 0; g < 256; g += 17) for (let b = 0; b < 256; b += 17) {
            const hex = "#" + [r, g, b].map(value => value.toString(16).padStart(2, "0")).join(""), value = lab(hex);
            if (value[0] >= 30 && value[0] <= 85 && themeColours.every(theme => difference(value, theme) >= 24)) pool.push([hex, value]);
        }
        let seed = 7;
        const random = () => {
            seed = (seed + 0x6D2B79F5) | 0;
            let t = Math.imul(seed ^ (seed >>> 15), 1 | seed);
            t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t;
            return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
        };
        const chosen = new Map(data.nations.map(nation => [nation.id, pool[Math.floor(random() * pool.length)]]));
        const cost = (id, colour) => links.get(id).reduce((sum, [other, goal]) => {
            const gap = goal - difference(colour[1], chosen.get(other)[1]);
            return gap > 0 ? sum + gap * gap * (goal >= 38 ? 4 : 1) : sum;
        }, 0);
        for (let sweep = 0; sweep < 40; sweep++) {
            let changed = false;
            data.nations.forEach(nation => {
                let best = chosen.get(nation.id), bestCost = cost(nation.id, best);
                for (let tries = 0; tries < 300 && bestCost > 0; tries++) {
                    const candidate = pool[Math.floor(random() * pool.length)], value = cost(nation.id, candidate);
                    if (value < bestCost) { best = candidate; bestCost = value; }
                }
                if (best !== chosen.get(nation.id)) { chosen.set(nation.id, best); changed = true; }
            });
            if (!changed) break;
        }
        data.nations.forEach(nation => { nation.color = chosen.get(nation.id)[0]; });
    }
    function renderSharedHomes() {
        // One line for each group of countries, with the centres they share.
        const groups = new Map();
        Object.keys(data.shared_homes || {}).forEach(id => {
            const names = homeNames(id);
            groups.set(names, [...(groups.get(names) || []), regions.get(id)?.name || id]);
        });
        $("setup-shared-homes").hidden = !groups.size;
        $("setup-shared-homes-list").replaceChildren(...Array.from(groups).sort(([x], [y]) => x.localeCompare(y)).map(([names, places]) => {
            const item = document.createElement("li"), countries = document.createElement("strong"); countries.textContent = names;
            item.append(countries, `: ${places.sort((x, y) => x.localeCompare(y)).join(", ")}`); return item;
        }));
    }
    function showIssues(issues = localIssues()) {
        renderBalance(); renderSharedHomes();
        $("setup-issues").replaceChildren(...(issues.length ? issues : [gettext("Oppsettet er klart til å velges i partiutkastet.")]).map(text => {
            const item = document.createElement("li"); item.textContent = text; return item;
        }));
        $("setup-country-count").textContent = interpolate(ngettext("%(count)s spillerplass", "%(count)s spillerplasser", data.nations.length), {count: data.nations.length}, true);
        const playerChoice = data.units.length === 0;
        $("setup-start-choice-help").hidden = !playerChoice;
        $("setup-preplaced-help").hidden = playerChoice;
        $("setup-export-help").hidden = !playerChoice;
        $("setup-export").hidden = dirty || playerChoice || Boolean(issues.length);
    }
    function markDirty() {
        dirty = true;
        status.textContent = gettext("Endringer er ikke lagret. Trykk Lagre utkast.");
        showIssues();
    }
    function nationSelect(select, neutral = true) {
        const previous = select.value;
        select.replaceChildren();
        if (neutral) select.add(new Option(gettext("Nøytral / ingen tilordning"), ""));
        else select.add(new Option(gettext("Velg land"), ""));
        data.nations.forEach(nation => select.add(new Option(nation.name, nation.id)));
        if (Array.from(select.options).some(option => option.value === previous)) select.value = previous;
    }
    function refreshCountrySelects() {
        [$("assignment-country"), ...form.querySelectorAll("[data-assignment]")].forEach(select => nationSelect(select));
        nationSelect($("region-unit-country"), false);
        $("region-shared-homes-list").replaceChildren(...data.nations.map(nation => {
            const label = document.createElement("label"), tick = document.createElement("input");
            tick.type = "checkbox"; tick.value = nation.id;
            tick.addEventListener("change", () => shareHome(nation.id));
            label.append(tick, nation.name); return label;
        }));
    }
    function renderCountryList() {
        const totals = counts();
        const list = $("setup-country-list");
        list.replaceChildren();
        data.nations.forEach(nation => {
            const row = document.createElement("div"); row.className = "setup-country-row"; row.dataset.nationId = nation.id;
            const choose = document.createElement("button"); choose.type = "button"; choose.className = "setup-country-select";
            choose.textContent = nation.name; choose.style.borderLeft = `6px solid ${nation.color}`;
            choose.addEventListener("click", () => { $("assignment-country").value = nation.id; $("region-unit-country").value = nation.id; });
            const nameLabel = document.createElement("label"); nameLabel.textContent = gettext("Landnavn");
            const name = document.createElement("input"); name.value = nation.name; name.maxLength = 100; name.setAttribute("aria-label", interpolate(gettext("Navn på %(value1)s"), {value1: (nation.name)}, true));
            name.addEventListener("change", () => {
                nation.name = name.value.trim(); choose.textContent = nation.name; refreshCountrySelects(); renderRegionFields(); markDirty();
            });
            nameLabel.append(name);
            const color = document.createElement("input"); color.type = "color"; color.value = nation.color; color.setAttribute("aria-label", interpolate(gettext("Farge for %(value1)s"), {value1: (nation.name)}, true));
            color.addEventListener("input", () => { nation.color = color.value; choose.style.borderLeftColor = nation.color; renderMap(); markDirty(); });
            const count = document.createElement("p"); const total = totals.get(nation.id); count.className = "field-note";
            count.textContent = interpolate(gettext("Territorier: %(value1)s · SC: %(value2)s · Hjemmesentre: %(value3)s · Enheter: %(value4)s"), {value1: (total.territories), value2: (total.supply_centers), value3: (total.homes), value4: (total.units)}, true);
            const remove = document.createElement("button"); remove.type = "button"; remove.className = "button button-secondary"; remove.textContent = gettext("Fjern land");
            remove.addEventListener("click", () => {
                const current = counts().get(nation.id);
                const question = interpolate(gettext("Fjern %(value1)s?\n%(value2)s territorier og %(value3)s startsentre blir nøytrale.\n%(value4)s hjemmesentre mister tilordningen. %(value5)s startenheter fjernes.\nGrunnkartet endres ikke."), {value1: (nation.name), value2: (current.territories), value3: (current.supply_centers), value4: (current.homes), value5: (current.units)}, true);
                if (!window.confirm(question)) return;
                data.nations = data.nations.filter(item => item.id !== nation.id);
                ["territories", "supply_centers"].forEach(field => Object.keys(data[field]).forEach(id => {
                    if (data[field][id] === nation.id) delete data[field][id];
                }));
                Object.keys(data.homes).forEach(id => setHomeNations(id, homeNations(id).filter(other => other !== nation.id)));
                data.units = data.units.filter(unit => unit.nation !== nation.id); removed.add(nation.id);
                render(); markDirty();
            });
            row.append(choose, nameLabel, color, count, remove); list.append(row);
        });
    }
    function renderMap() {
        const nations = new Map(data.nations.map(n => [n.id, n]));
        form.querySelectorAll("[data-setup-region]").forEach(path => {
            const owner = isBlocked(regions.get(path.dataset.setupRegion)) ? null : nations.get(data.territories[path.dataset.setupRegion]);
            if (owner) path.style.fill = owner.color; else path.style.removeProperty("fill");
        });
        form.querySelectorAll("[data-setup-sc]").forEach(marker => {
            const owner = nations.get(data.supply_centers[marker.dataset.setupSc]);
            marker.querySelector(".sc-star").style.fill = owner ? owner.color : "white";
        });
        const units = new Map(data.units.map(unit => [unit.region.split("/")[0], unit]));
        form.querySelectorAll("[data-setup-unit]").forEach(marker => {
            const unit = units.get(marker.dataset.setupUnit);
            marker.replaceChildren();
            if (!unit) { marker.removeAttribute("aria-label"); return; }
            const anchor = unitAnchors[unit.region] || {}, fleet = unit.type === "Fleet" && !unit.region.includes("/");
            marker.setAttribute("transform", `translate(${fleet ? anchor.fleet_x ?? anchor.x : anchor.x} ${fleet ? anchor.fleet_y ?? anchor.y : anchor.y})`);
            const coast = unit.region.split("/")[1];
            marker.setAttribute("aria-label", `${unit.type === "Army" ? gettext("Hær") : gettext("Flåte")}${coast && (regions.get(marker.dataset.setupUnit)?.coasts || []).length > 1 ? " / " + coastLabel(marker.dataset.setupUnit, coast) : ""}`);
            marker.append(window.mapSymbols.unit(unit.type, nations.get(unit.nation).color));
        });
        window.mapRegionLabels.refresh();
    }
    function showChoice(select, value, several = "") {
        // One country, or a note that there is more than one.
        select.querySelector('[value="__mixed"]')?.remove();
        if (several) { const note = new Option(several, "__mixed"); note.disabled = true; select.add(note, 0); }
        select.value = several ? "__mixed" : value;
    }
    function renderRegionFields() {
        const region = regions.get(selected); $("setup-region-fields").hidden = !region;
        $("setup-region-select").value = selected;
        if (!region) return;
        const blocked = isBlocked(region);
        const terrain = {land: "land", coast: gettext("kyst"), sea: gettext("sjø"), blocked: gettext("blokkert / utilgjengelig")}[region.terrain];
        $("setup-region-info").textContent = `${region.name} · ${terrain}${region.supply_center ? gettext(" · SC på grunnkartet") : gettext(" · uten SC")}`;
        const sharing = homeNations(selected);
        form.querySelectorAll("[data-assignment]").forEach(select => {
            const field = select.dataset.assignment;
            if (field === "all") {
                // One country for all three, or a note that they differ. It may share the home centre.
                const country = data.territories[selected] || "";
                const same = assignedFields(region).every(name => name === "homes" && sharing.includes(country) || (data[name][selected] || "") === country);
                showChoice(select, country, same ? "" : gettext("Ulike valg nedenfor"));
                select.disabled = blocked;
                return;
            }
            showChoice(select, data[field][selected] || "", field === "homes" && sharing.length > 1 ? gettext("Flere land (se listen under)") : "");
            select.disabled = blocked || (field !== "territories" && !region.supply_center);
        });
        const shared = $("region-shared-homes");
        shared.hidden = blocked || !region.supply_center;
        if (sharing.length > 1) shared.open = true;
        $("region-shared-homes-list").querySelectorAll("input").forEach(tick => { tick.checked = sharing.includes(tick.value); });
        const unit = data.units.find(item => item.region.split("/")[0] === selected);
        $("region-unit-type").querySelector('[value="Army"]').disabled = blocked || region.terrain === "sea";
        $("region-unit-type").querySelector('[value="Fleet"]').disabled = blocked || region.terrain === "land";
        [$("region-unit-type"), $("region-unit-country"), $("place-unit")].forEach(control => { control.disabled = blocked; });
        $("region-unit-type").value = unit ? unit.type : "";
        $("region-unit-country").value = unit ? unit.nation : $("assignment-country").value;
        fillCoasts(unit ? unit.region.split("/")[1] || "" : "");
    }
    function fillCoasts(value = "") {
        const region = regions.get(selected); if (!region) return;
        const codes = region.coasts || [];
        const coast = $("region-unit-coast"); coast.replaceChildren(new Option(gettext("Velg kyst"), ""));
        codes.forEach(code => coast.add(new Option(codes.length > 1 ? coastLabel(region.id, code) : gettext("Flåte ved kyst"), code)));
        coast.value = codes.length === 1 ? codes[0] : value;
        coast.disabled = isBlocked(region) || $("region-unit-type").value !== "Fleet" || codes.length < 2;
        $("unit-placement-help").textContent = isBlocked(region) ? gettext("Blokkert område: ingen eier, forsyningssenter, hjemmesenter, startsted eller enhet. Kartregionen beholdes som visuell hindring.") : codes.length > 1 ? gettext("Flåter må bruke en navngitt kyst. Hele provinsen kan ha høyst én enhet.") : gettext("Hæren kan stå på land eller kyst; flåten på sjø eller kyst.");
        highlightCoast();
    }
    function highlightCoast() {
        const code = $("region-unit-type").value === "Fleet" ? $("region-unit-coast").value : "";
        $("setup-selected-coast").setAttribute("d", coastDisplay[selected]?.[code]?.path || "");
    }
    function selectRegion(id) {
        selected = id;
        const path = Array.from(form.querySelectorAll("[data-setup-region]")).find(item => item.dataset.setupRegion === id);
        $("setup-selected-outline").setAttribute("d", path ? path.getAttribute("d") : "");
        $("setup-selected-coast").setAttribute("d", "");
        renderRegionFields();
    }
    function assignedFields(region) {
        // Territory always; start centre and home centre only on an SC.
        return region?.supply_center ? ["territories", "supply_centers", "homes"] : ["territories"];
    }
    function mayAssign(region, field) {
        if (isBlocked(region)) {
            status.textContent = interpolate(gettext("%(value1)s er blokkert. Området kan ikke eies eller brukes som SC eller hjemmesenter."), {value1: (region.name)}, true); return false;
        }
        if (!region || (["supply_centers", "homes"].includes(field) && !region.supply_center)) {
            status.textContent = gettext("Denne regionen har ikke SC på grunnkartet. Velg territorium eller et forsyningssenter."); return false;
        }
        return true;
    }
    function assign(field, nation, alone = false) {
        const region = regions.get(selected);
        if (!mayAssign(region, field)) return;
        for (const name of field === "all" ? assignedFields(region) : [field]) {
            // A click with a country that already has the home centre keeps the others that share it.
            if (name === "homes") { if (alone || !homeNations(selected).includes(nation)) setHomeNations(selected, nation ? [nation] : []); }
            else if (nation) data[name][selected] = nation; else delete data[name][selected];
        }
        renderCountryList(); renderMap(); renderRegionFields(); markDirty();
    }
    function shareHome(nation) {
        // The country also gets this home centre, or gives it up again.
        const region = regions.get(selected);
        if (!mayAssign(region, "homes")) return;
        if (!nation) { status.textContent = gettext("Velg først landet som skal dele hjemmesenteret."); return; }
        const before = homeNations(selected), others = before.filter(id => id !== nation);
        setHomeNations(selected, others.length < before.length ? others : [...others, nation]);
        renderCountryList(); renderRegionFields(); markDirty();
        // The map does not show home centres, so say what happened.
        status.textContent = interpolate(homeNations(selected).length ? gettext("%(region)s er nå hjemmesenter for: %(countries)s. Trykk Lagre utkast for å beholde endringen.")
            : gettext("%(region)s er ikke hjemmesenter for noen nå. Trykk Lagre utkast for å beholde endringen."), {region: region.name, countries: homeNames(selected)}, true);
    }
    function render() { refreshCountrySelects(); renderCountryList(); renderMap(); renderRegionFields(); showIssues(); }
    $("add-country").addEventListener("click", () => {
        const name = $("new-country-name").value.trim();
        if (!name || data.nations.some(n => n.name.trim().toLocaleLowerCase() === name.toLocaleLowerCase())) {
            status.textContent = gettext("Skriv et nytt landnavn som ikke allerede brukes."); return;
        }
        const nation = {id: crypto.randomUUID(), name, color: $("new-country-color").value}; data.nations.push(nation);
        $("new-country-name").value = ""; render(); $("assignment-country").value = nation.id; markDirty();
    });
    $("setup-suggest-colours").addEventListener("click", () => {
        if (data.nations.length < 2) { status.textContent = gettext("Legg til minst to land først."); return; }
        if (!window.confirm(gettext("Gi alle landene nye farger? Land i nærheten av hverandre får farger som er lette å skille. Ingenting lagres før du trykker Lagre utkast."))) return;
        suggestColours(); render(); markDirty();
        status.textContent = gettext("Nye farger er valgt. Trykk Lagre utkast for å beholde dem.");
    });
    $("setup-name").addEventListener("input", markDirty);
    $("setup-region-select").addEventListener("change", event => selectRegion(event.target.value));
    $("setup-region-search").addEventListener("input", event => {
        const term = event.target.value.trim().toLocaleLowerCase();
        Array.from($("setup-region-select").options).forEach(option => { option.hidden = Boolean(option.value && !option.text.toLocaleLowerCase().includes(term)); });
    });
    form.querySelectorAll("[data-setup-region]").forEach(path => {
        const click = () => {
            selectRegion(path.dataset.setupRegion);
            const mode = $("setup-mode").value, country = $("assignment-country").value;
            if (mode === "shared_homes") shareHome(country);
            else if (mode !== "inspect") assign(mode, country);
        };
        path.addEventListener("click", click);
        path.addEventListener("keydown", event => { if (["Enter", " "].includes(event.key)) { event.preventDefault(); click(); } });
    });
    function modeHelp() {
        const notes = {inspect: gettext("Klikk velger én hel region, uten å endre oppsettet."), all: gettext("Klikk gir regionen til valgt land: territoriet, og på et SC også startsenteret og hjemmesenteret. Nøytral fjerner alle tre."), territories: gettext("Klikk tildeler territoriet til valgt land. Nøytral fjerner bare territorieeieren."), supply_centers: gettext("Klikk tildeler eierskap til et SC. Andre regioner endres ikke."), homes: gettext("Klikk gjør et SC til hjemmesenter for valgt land. SC-eierskapet endres ikke."), shared_homes: gettext("Klikk gjør et SC til hjemmesenter også for valgt land, sammen med landene som har det fra før. Klikk en gang til for å ta det bort. Et land kan bare bygge der når det selv eier senteret og ingen står der.")};
        $("setup-mode-help").textContent = notes[$("setup-mode").value];
    }
    $("setup-mode").addEventListener("change", modeHelp);
    // Choosing a country while clicks only select regions: start assigning
    // everything at once. The map itself does not change until a click.
    $("assignment-country").addEventListener("change", event => {
        if (event.target.value && $("setup-mode").value === "inspect") { $("setup-mode").value = "all"; modeHelp(); }
    });
    // «Hjemmesenter for» chooses exactly one country. The list under it is for several.
    form.querySelectorAll("[data-assignment]").forEach(select => select.addEventListener("change", () => assign(select.dataset.assignment, select.value, select.dataset.assignment === "homes")));
    $("region-unit-type").addEventListener("change", () => fillCoasts());
    $("region-unit-coast").addEventListener("change", highlightCoast);
    $("place-unit").addEventListener("click", () => {
        const region = regions.get(selected); if (!region) return;
        if (isBlocked(region)) { status.textContent = gettext("Blokkerte områder kan ikke få startenheter."); return; }
        const type = $("region-unit-type").value, nation = $("region-unit-country").value, coast = $("region-unit-coast").value;
        if (type && !nation) { status.textContent = gettext("Velg et land for enheten."); return; }
        if (type === "Army" && region.terrain === "sea" || type === "Fleet" && region.terrain === "land") { status.textContent = gettext("Enhetstypen kan ikke stå på dette terrenget."); return; }
        if (type === "Fleet" && region.coasts && region.coasts.length && !coast) { status.textContent = gettext("Velg en navngitt flåtekyst."); return; }
        data.units = data.units.filter(unit => unit.region.split("/")[0] !== selected);
        if (type) data.units.push({region: selected + (type === "Fleet" && coast ? "/" + coast : ""), nation, type});
        renderCountryList(); renderMap(); markDirty();
    });
    async function save() {
        if (saving) return saving;
        if (!dirty) return true;
        const snapshot = JSON.stringify({revision, name: $("setup-name").value, setup_data: data, confirm_removed_nations: Array.from(removed)});
        status.textContent = gettext("Lagrer…"); $("setup-save").disabled = true;
        saving = (async () => {
            try {
                const response = await fetch(form.dataset.saveUrl, {method: "POST", credentials: "same-origin", headers: {"Content-Type": "application/json", "X-CSRFToken": form.querySelector('[name="csrfmiddlewaretoken"]').value}, body: snapshot});
                const result = await response.json();
                if (!response.ok) throw new Error(result.error || gettext("Oppsettet kunne ikke lagres."));
                revision = result.revision;
                // New input during the request stays dirty and is saved separately.
                const now = JSON.stringify({revision: JSON.parse(snapshot).revision, name: $("setup-name").value, setup_data: data, confirm_removed_nations: Array.from(removed)});
                if (now === snapshot) { data = result.setup_data; removed.clear(); dirty = false; status.textContent = gettext("Utkast lagret."); render(); showIssues(result.issues); }
                else { status.textContent = gettext("Tidligere endringer lagret. Nyere endringer må lagres også."); }
                return !dirty;
            } catch (error) { status.textContent = error.message; return false; }
            finally { saving = null; $("setup-save").disabled = false; }
        })();
        return saving;
    }
    $("setup-save").addEventListener("click", save);
    document.querySelectorAll("[data-setup-save-follow]").forEach(link => link.addEventListener("click", async event => {
        if (event.ctrlKey || event.metaKey || event.shiftKey || event.button !== 0) return;
        event.preventDefault(); if (await save()) window.location.assign(link.href);
    }));
    document.querySelectorAll("[data-setup-save-form]").forEach(nextForm => nextForm.addEventListener("submit", async event => {
        event.preventDefault();
        if (await save()) nextForm.submit();
    }));
    form.addEventListener("submit", event => event.preventDefault());
    window.addEventListener("beforeunload", event => { if (dirty) { event.preventDefault(); event.returnValue = ""; } });
    render();
})();
