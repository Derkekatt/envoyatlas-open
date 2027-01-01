(() => {
    "use strict";
    const root = document.getElementById("party-chat");
    if (!root || root.dataset.initialized) return;
    root.dataset.initialized = "true";
    const $ = suffix => document.getElementById(`party-chat-${suffix}`);
    const state = {data: null, selected: "", conversation: null, messages: new Map(), open: false, loading: false, busy: false, sending: false, hasMore: false, create: false, chosen: new Set(), invite: false, revision: 0, known: new Set(), pending: null, reading: false, readAgain: false, initialSelection: false, seen: null, toasts: new Map(), cursor: 0, behind: false};
    const TOAST_SECONDS = 12;
    const MAX_TOASTS = 3;
    const list = $("messages");
    const text = $("text");
    const node = (tag, content, className) => {
        const result = document.createElement(tag);
        if (content !== undefined) result.textContent = content;
        if (className) result.className = className;
        return result;
    };
    const button = (label, handler) => {
        const result = node("button", label);
        result.type = "button";
        result.addEventListener("click", handler);
        return result;
    };
    const userId = value => String(value?.user_id ?? value?.id ?? "");
    const me = () => userId(state.data?.me);
    const csrf = () => decodeURIComponent(document.cookie.split(";").map(item => item.trim()).find(item => item.startsWith("csrftoken="))?.slice(10) || document.querySelector("[name=csrfmiddlewaretoken]")?.value || "");
    const storagePrefix = () => `diplomacy-chat:${state.data?.party?.id || root.dataset.chatUrl}:${me()}:`;
    const storageKey = (kind, id = state.selected) => `${storagePrefix()}${id}:${kind}`;
    const getStored = (kind, id) => { try { return sessionStorage.getItem(storageKey(kind, id)) || ""; } catch (_) { return ""; } };
    const putStored = (kind, value, id) => { try { if (value) sessionStorage.setItem(storageKey(kind, id), value); else sessionStorage.removeItem(storageKey(kind, id)); } catch (_) { /* The text remains in the textarea if browser storage is unavailable. */ } };
    function clearStored(id) { putStored("draft", "", id); putStored("pending", "", id); }
    function error(message = "") { $("error").textContent = message; $("error").hidden = !message; }
    function notice(message = "") { $("notice").textContent = message; }
    function date(value, compact = false) {
        const parsed = new Date(value);
        if (!value || Number.isNaN(parsed.getTime())) return "";
        return new Intl.DateTimeFormat(document.documentElement.lang === "nb" ? "nb-NO" : "en-GB", compact ? {day: "numeric", month: "short", hour: "2-digit", minute: "2-digit"} : {day: "numeric", month: "short", year: "numeric", hour: "2-digit", minute: "2-digit"}).format(parsed);
    }
    async function request(url, options = {}) {
        const controller = new AbortController();
        const timeout = window.setTimeout(() => controller.abort(), 20000);
        try {
            const response = await fetch(url, {credentials: "same-origin", signal: controller.signal, headers: {Accept: "application/json", ...(options.headers || {})}, ...options});
            let data;
            try { data = await response.json(); } catch (_) { const failure = new Error(gettext("Samtalen kunne ikke lastes. Kontroller at du er innlogget og prøv igjen.")); failure.status = response.status; throw failure; }
            if (!response.ok || data.ok === false) { const failure = new Error(data.error || gettext("Handlingen kunne ikke utføres.")); failure.status = response.status; throw failure; }
            return data;
        } catch (failure) {
            if (failure.name === "AbortError") throw new Error(gettext("Sendingen er ikke bekreftet. Serveren svarte ikke i tide. Du kan prøve igjen uten å sende samme melding to ganger."));
            if (failure instanceof TypeError) throw new Error(gettext("Forbindelsen er brutt. Teksten er beholdt. Prøv igjen når du er på nett."));
            throw failure;
        } finally { window.clearTimeout(timeout); }
    }
    async function post(payload) {
        return request(root.dataset.actionUrl, {method: "POST", headers: {"Content-Type": "application/json", "X-CSRFToken": csrf(), Accept: "application/json"}, body: JSON.stringify(payload)});
    }
    function messagesURL(id, parameters = {}) {
        const template = root.dataset.messagesUrl;
        const url = new URL(template.replace("{conversation}", encodeURIComponent(id)).replace("__conversation__", encodeURIComponent(id)), window.location.origin);
        for (const [key, value] of Object.entries(parameters)) if (value) url.searchParams.set(key, value);
        return url;
    }
    // A picture address from the site itself (uploaded art), else "".
    function localPicture(value) {
        try {
            const url = new URL(value || "", window.location.origin);
            return value && url.origin === window.location.origin && ["http:", "https:"].includes(url.protocol) ? url.href : "";
        } catch (_) { return ""; }
    }
    function avatar(person) {
        let url, picture;
        try { url = new URL(person?.avatar_url || "", window.location.origin); } catch (_) { url = null; }
        if (person?.avatar_url && url?.origin === window.location.origin && ["http:", "https:"].includes(url.protocol)) {
            const image = node("img", undefined, "chat-avatar");
            image.src = url.href; image.alt = ""; image.loading = "lazy";
            image.addEventListener("error", () => image.replaceWith(node("span", "●", "chat-avatar")), {once: true});
            picture = image;
        } else {
            picture = node("span", "●", "chat-avatar"); picture.setAttribute("aria-hidden", "true");
        }
        // The chosen profile frame (home/cosmetics.py); its look is in cosmetics.css.
        if (!person?.frame) return picture;
        const art = localPicture(person.frame_art);
        const frame = node("span", undefined, "avatar-frame chat-avatar-frame" + (art ? " has-art" : ""));
        frame.dataset.frame = person.frame; frame.append(picture);
        if (art) {
            // A drawn frame is a picture over the profile picture (cosmetics.css).
            const drawn = node("img", undefined, "avatar-frame-art");
            drawn.src = art; drawn.alt = ""; drawn.loading = "lazy"; frame.append(drawn);
        }
        return frame;
    }
    function badges(person, target) {
        if (person?.role_label) target.append(node("span", person.role_label, "role-badge"));
        if (person?.tag_label) {
            const icon = localPicture(person.tag_icon);
            const tag = node("span", undefined, "role-badge cosmetic-tag" + (icon ? " has-icon" : ""));
            if (icon) {
                const picture = node("img", undefined, "cosmetic-tag-icon");
                picture.src = icon; picture.alt = ""; tag.append(picture);
            }
            tag.append(document.createTextNode(person.tag_label));
            tag.dataset.tag = person.tag || "";
            if (person.tag_style) tag.dataset.tagStyle = person.tag_style;
            target.append(tag);
        }
    }
    function personLabel(person) {
        const wrapper = node("span");
        const name = node(person?.profile_url ? "a" : "span", person?.display_name || gettext("Deltaker"), "chat-person-name");
        if (person?.profile_url) name.href = person.profile_url;
        wrapper.append(name);
        badges(person, wrapper);
        // Anonymous chat: the name already is the country.
        if (!person?.anonymous || !person?.nation_id) wrapper.append(node("span", person?.nation_name || gettext("Land ikke tildelt"), "chat-person-nation"));
        if (person?.active) wrapper.append(node("span", gettext("Nylig aktiv"), "chat-active"));
        return wrapper;
    }
    function conversationName(conversation) {
        if (conversation.kind === "common") return gettext("Felles partichat");
        if (conversation.name) return conversation.name;
        const people = (conversation.members || []).filter(person => userId(person) !== me());
        return people.map(person => person.display_name || person.nation_name || gettext("Deltaker")).join(", ") || gettext("Samtale");
    }
    function nearBottom() { return list.scrollHeight - list.clientHeight - list.scrollTop < 65; }
    function bottom() {
        list.scrollTop = list.scrollHeight;
        $("new-messages").hidden = true;
        markRead();
    }
    function lastMessageId() { return Math.max(0, ...[...state.messages.keys()].map(Number)); }
    // Everything up to the cursor is fetched. A message of your own does not move
    // it: somebody else may have written just before you.
    function fetched(response) {
        state.cursor = Math.max(state.cursor, ...(response.messages || []).map(item => Number(item.id)));
        state.behind = Boolean(response.has_more);
    }
    function clearConversation(removeDraft = false) {
        if (removeDraft && state.selected) clearStored(state.selected);
        state.revision += 1; state.selected = ""; state.conversation = null; state.messages.clear(); state.pending = null;
        list.replaceChildren(); text.value = ""; text.readOnly = false;
        $("thread").hidden = true; $("empty").hidden = false; $("members").hidden = true;
        $("members-toggle").setAttribute("aria-expanded", "false"); $("retry").hidden = true; $("send-status").textContent = "";
    }
    function lostAccess(all = false) {
        if (all) {
            for (const id of state.known) clearStored(id);
            for (const id of [...state.toasts.keys()]) removeToast(id);
            state.data = null; state.seen = null; state.known.clear();
            $("conversations").replaceChildren(); $("participants").replaceChildren();
            $("create").hidden = true; $("new").disabled = true;
        }
        clearConversation(true);
        error(gettext("Du har ikke lenger tilgang til denne samtalen. Innhold og lokalt utkast er fjernet."));
    }
    function setComposeState() {
        // The party's chat choice («press», 16 December 2026) can close a
        // conversation for writing while the party is still going.
        const closedReason = state.conversation && state.conversation.writable === false ? state.conversation.closed_reason || "" : "";
        const writable = Boolean(state.data?.party?.writable) && Boolean(state.selected) && !closedReason;
        text.disabled = !writable;
        text.readOnly = Boolean(state.pending);
        $("send").disabled = !writable || state.sending || Boolean(state.pending) || !text.value.trim();
        $("retry").disabled = !writable || state.sending;
        $("length").textContent = `${text.value.length} / 4000`;
        if (!writable && state.selected) $("send-status").textContent = state.data?.party?.writable && closedReason ? closedReason : gettext("Partiet er avsluttet. Chatten er skrivebeskyttet.");
    }
    function renderOverview() {
        if (!state.data) return;
        const search = $("conversation-search").value.trim().toLocaleLowerCase("nb");
        const conversations = state.data.conversations || [];
        const currentIds = new Set(conversations.map(conversation => String(conversation.id)));
        for (const id of state.known) if (!currentIds.has(id)) { clearStored(id); state.known.delete(id); }
        $("conversations").replaceChildren();
        for (const conversation of conversations) {
            state.known.add(String(conversation.id));
            const name = conversationName(conversation);
            if (search && !name.toLocaleLowerCase("nb").includes(search)) continue;
            const item = button("", () => selectConversation(String(conversation.id)));
            item.className = "chat-conversation"; item.dataset.conversationId = conversation.id;
            item.title = name;
            item.setAttribute("aria-label", `${name}${conversation.unread ? interpolate(gettext(", %(value1)s uleste meldinger"), {value1: (conversation.unread)}, true) : ""}`);
            item.setAttribute("aria-current", String(String(conversation.id) === state.selected));
            const content = node("span");
            content.append(node("span", name, "chat-conversation-name"));
            const kind = {common: gettext("Alle deltakere"), private: gettext("Privat"), group: gettext("Gruppe")}[conversation.kind] || gettext("Samtale");
            content.append(node("span", `${kind}${conversation.updated_at ? ` · ${date(conversation.updated_at, true)}` : ""}`, "chat-conversation-meta"));
            item.append(content);
            if (conversation.unread) item.append(node("span", String(conversation.unread), "chat-count"));
            $("conversations").append(item);
        }
        const total = conversations.reduce((sum, row) => sum + Number(row.unread || 0), 0);
        $("total-unread").textContent = String(total); $("total-unread").hidden = !total;
        // The visible name stays "Chat"; screen readers also hear the count.
        if (total) $("toggle").setAttribute("aria-label", interpolate(ngettext("Chat, %(count)s ulest melding", "Chat, %(count)s uleste meldinger", total), {count: total}, true));
        else $("toggle").removeAttribute("aria-label");
        const party = state.data.party || {};
        $("new").disabled = !party.writable || (party.can_private === false && party.can_group === false);
        $("new").hidden = party.can_private === false && party.can_group === false;
        // Say which chat choice the party uses, unless it is the usual one.
        $("press").hidden = !party.press || party.press === "full";
        $("press").replaceChildren();
        if (!$("press").hidden) $("press").append(node("strong", party.press_label || ""), node("span", ` ${party.press_description || ""}`));
        $("retention").textContent = party.purged ? gettext("Meldingsinnholdet er slettet etter oppbevaringsfristen.") : party.delete_at ? interpolate(gettext("Skrivebeskyttet. Meldingsinnhold slettes %(value1)s."), {value1: (date(party.delete_at))}, true) : interpolate(gettext("Meldinger beholdes under partiet og slettes %(value1)s dager etter avslutning eller avlysning."), {value1: (party.retention_days ?? 30)}, true);
        if (state.selected) {
            const conversation = conversations.find(item => String(item.id) === state.selected);
            if (!conversation) { lostAccess(); return; }
            state.conversation = conversation;
            $("thread-title").textContent = conversationName(conversation);
            if (!$("members").hidden) renderMembers();
        }
        setComposeState();
    }
    function renderParticipants() {
        const search = $("participant-search").value.trim().toLocaleLowerCase("nb");
        $("participants").replaceChildren();
        const members = new Set((state.conversation?.members || []).map(userId));
        let count = 0;
        for (const person of state.data?.participants || []) {
            const id = userId(person);
            if (!id || id === me() || (state.invite && members.has(id))) continue;
            if (search && !`${person.display_name} ${person.nation_name || ""}`.toLocaleLowerCase("nb").includes(search)) continue;
            const label = node("label", undefined, "chat-participant");
            // Private press allows no groups: then exactly one person is chosen.
            const check = node("input"); check.type = state.single ? "radio" : "checkbox"; check.value = id; check.checked = state.chosen.has(id);
            if (state.single) check.name = "party-chat-single-person";
            check.addEventListener("change", () => {
                if (state.single) state.chosen = new Set(check.checked ? [id] : []);
                else if (check.checked) state.chosen.add(id); else state.chosen.delete(id);
                updateChosen();
            });
            label.append(check, avatar(person), personLabel(person)); $("participants").append(label); count += 1;
        }
        if (!count) $("participants").append(node("p", gettext("Ingen deltakere passer søket."), "chat-muted"));
        updateChosen();
    }
    function updateChosen() {
        $("chosen-count").textContent = state.chosen.size ? interpolate(gettext("%(value1)s valgt"), {value1: (state.chosen.size)}, true) : gettext("Ingen valgt");
        $("create-confirm").disabled = !state.chosen.size || state.busy;
        $("new-name").disabled = state.invite || state.chosen.size < 2;
    }
    function openCreate(invite = false, initial = []) {
        state.create = true; state.invite = invite; state.chosen = new Set(initial.map(String));
        state.single = !invite && state.data?.party?.can_group === false;
        if (state.single && state.chosen.size > 1) state.chosen = new Set();
        $("new-name-row").hidden = state.single;
        // There are no invitations to accept: the people chosen are members
        // at once, and anyone can leave a group again.
        $("create-heading").textContent = invite ? gettext("Legg til i gruppen") : gettext("Ny samtale");
        $("create-help").textContent = invite ? gettext("De du velger, er med i gruppen med en gang. De ser bare meldinger som kommer etter at de ble lagt til, og kan forlate gruppen når de vil.") : state.single ? gettext("Velg én deltaker for en privat samtale. Dette partiet bruker private press, så grupper er ikke tillatt.") : gettext("Velg én deltaker for privat samtale, eller flere for en gruppe. De du velger, er med i gruppen med en gang og kan forlate den når de vil.");
        $("create-confirm").textContent = invite ? gettext("Legg til") : gettext("Opprett samtale");
        $("create").hidden = false; $("thread").hidden = true; $("empty").hidden = true;
        $("participant-search").value = ""; $("new-name").value = "";
        renderParticipants(); $("participant-search").focus();
    }
    function closeCreate() { state.create = false; $("create").hidden = true; $("thread").hidden = !state.selected; $("empty").hidden = Boolean(state.selected); }
    function renderMembers() {
        const conversation = state.conversation;
        const container = $("members"); container.replaceChildren();
        if (!conversation) return;
        for (const person of conversation.members || []) {
            const row = node("div", undefined, "chat-member");
            row.append(avatar(person), personLabel(person));
            if (person.report_url && userId(person) !== me()) {
                const report = node("a", gettext("Rapporter spiller")); report.href = person.report_url; row.append(report);
            }
            const admin = person.role === "admin" || person.is_admin;
            if (admin) row.append(node("small", gettext("Administrator")));
            if (conversation.kind === "group" && conversation.can_manage && state.data?.party?.writable && userId(person) !== me()) {
                if (!admin) row.append(button(gettext("Gjør admin"), () => act({action: "grant_admin", conversation_id: state.selected, user_id: person.user_id})));
                row.append(button(gettext("Fjern"), () => { if (window.confirm(interpolate(gettext("Fjerne %(value1)s fra gruppen? Tilgangen opphører med en gang."), {value1: (person.display_name || gettext("deltakeren"))}, true))) act({action: "remove", conversation_id: state.selected, user_id: person.user_id}); }));
            }
            container.append(row);
        }
        const actions = node("div", undefined, "chat-actions");
        if (conversation.kind === "group") {
            if (conversation.can_manage && state.data?.party?.writable) {
                const nameLabel = node("label", gettext("Gruppenavn"));
                const name = node("input"); name.value = conversation.name || ""; name.maxLength = 100; name.setAttribute("aria-label", gettext("Gruppenavn"));
                container.append(nameLabel, name);
                actions.append(button(gettext("Lagre navn"), () => act({action: "rename", conversation_id: state.selected, name: name.value.trim()})), button(gettext("Legg til deltakere"), () => openCreate(true)));
            }
            actions.append(button(gettext("Forlat gruppen"), () => {
                const administrators = (conversation.members || []).filter(person => person.role === "admin" || person.is_admin);
                const ownAdmin = administrators.some(person => userId(person) === me());
                const transfer = ownAdmin && administrators.length === 1 ? gettext(" En annen deltaker overtar administrasjonen hvis det er medlemmer igjen.") : "";
                if (window.confirm(interpolate(gettext("Forlate gruppen? Du mister tilgangen. Ved ny innmelding får du bare se nye meldinger.%(value1)s"), {value1: (transfer)}, true))) act({action: "leave", conversation_id: state.selected});
            }));
        } else if (conversation.kind === "private" && state.data?.party?.writable && state.data?.party?.can_group !== false) {
            const people = (conversation.members || []).filter(person => userId(person) !== me()).map(userId);
            actions.append(button(gettext("Opprett gruppe med flere"), () => openCreate(false, people)));
            container.append(node("p", gettext("En ny gruppe får sin egen historikk. Den private samtalen beholdes.")));
        }
        if (actions.childNodes.length) container.append(actions);
    }
    function safeText(content, value) {
        const pattern = /https?:\/\/[^\s<>]+/gi;
        let previous = 0;
        for (const match of String(value || "").matchAll(pattern)) {
            content.append(document.createTextNode(value.slice(previous, match.index)));
            let url;
            try { url = new URL(match[0]); } catch (_) { url = null; }
            if (url && ["http:", "https:"].includes(url.protocol)) {
                const link = node("a", match[0]); link.href = url.href; link.target = "_blank"; link.rel = "noopener noreferrer"; content.append(link);
            } else content.append(document.createTextNode(match[0]));
            previous = match.index + match[0].length;
        }
        content.append(document.createTextNode(String(value || "").slice(previous)));
    }
    function messageNode(message) {
        const item = node("article", undefined, `chat-message${message.kind === "system" ? " chat-message-system" : ""}`);
        item.dataset.messageId = message.id; item.dataset.own = String(userId(message.sender) === me());
        if (message.kind !== "system" || message.sender) {
            const header = node("header", undefined, "chat-message-head");
            const info = node("div", undefined, "chat-message-author");
            info.append(node("strong", message.sender?.display_name || gettext("Deltaker")));
            if (!message.sender?.anonymous || !message.sender?.nation_id) info.append(node("span", ` · ${message.sender?.nation_name || gettext("Land ikke tildelt")}`));
            badges(message.sender, info);
            const stamp = node("time", date(message.sent_at)); stamp.dateTime = message.sent_at; info.append(stamp);
            header.append(avatar(message.sender), info); item.append(header);
        } else {
            const stamp = node("time", date(message.sent_at)); stamp.dateTime = message.sent_at; item.append(stamp);
        }
        const body = node("p", undefined, "chat-message-text"); safeText(body, window.EnvoyTime.notice(message.text || "", message.times)); item.append(body);
        if (message.report_url && userId(message.sender) !== me()) {
            const report = node("a", gettext("Rapporter melding"), "chat-report-link"); report.href = message.report_url; item.append(report);
        }
        return item;
    }
    function mergeMessages(incoming, mode = "new") {
        const wasBottom = nearBottom();
        const oldHeight = list.scrollHeight;
        const oldTop = list.scrollTop;
        let changed = false;
        for (const message of incoming || []) {
            const id = Number(message.id);
            if (!state.messages.has(id)) { state.messages.set(id, message); changed = true; }
        }
        if (!changed && mode !== "initial") return;
        list.replaceChildren(...[...state.messages.values()].sort((a, b) => Number(a.id) - Number(b.id)).map(messageNode));
        if (!state.messages.size) list.append(node("p", gettext("Ingen meldinger ennå."), "chat-muted"));
        if (mode === "older") list.scrollTop = oldTop + list.scrollHeight - oldHeight;
        else if (mode === "initial" || wasBottom || mode === "sent") bottom();
        else { list.scrollTop = oldTop; $("new-messages").hidden = false; }
    }
    async function markRead() {
        if (!state.open || document.hidden || !state.selected || !nearBottom() || !lastMessageId()) return;
        // A request made while another is on its way (for example when the
        // panel opens and new messages arrive at once) runs right after it,
        // instead of being dropped until the next poll.
        if (state.reading) { state.readAgain = true; return; }
        const conversation = state.data?.conversations?.find(item => String(item.id) === state.selected);
        if (!conversation?.unread) return;
        state.reading = true;
        try {
            const response = await post({action: "read", conversation_id: state.selected, message_id: lastMessageId()});
            if (response.data) applyData(response.data);
            else { conversation.unread = 0; renderOverview(); }
        } catch (_) { /* Polling retries the marker without changing the text or scroll. */ }
        finally {
            state.reading = false;
            if (state.readAgain) { state.readAgain = false; markRead(); }
        }
    }
    function unreadConversation() {
        // Opening the chat goes to the newest conversation with unread
        // messages, so the number on the button leads straight to them.
        const conversations = state.data?.conversations || [];
        if (conversations.some(item => String(item.id) === state.selected && Number(item.unread || 0) > 0)) return "";
        const waiting = conversations.filter(item => Number(item.unread || 0) > 0);
        waiting.sort((a, b) => (Date.parse(b.updated_at) || 0) - (Date.parse(a.updated_at) || 0));
        return waiting.length ? String(waiting[0].id) : "";
    }
    // ---- Notifications ------------------------------------------------------
    // You only see one conversation at a time. A new message anywhere else
    // (or anywhere, while the chat is closed) shows a short notification with
    // a button that opens that conversation. The numbers stay on the button
    // and in the list until the messages are read.
    function applyData(data) {
        state.data = data;
        state.behind = true;  // The open conversation may have new messages too.
        notifyNew();
        renderOverview();
    }
    function onScreen(id) {
        return state.open && !state.create && !document.hidden && id === state.selected;
    }
    function notifyNew() {
        const conversations = state.data?.conversations || [];
        const previous = state.seen;
        state.seen = new Map(conversations.map(row => [String(row.id), Number(row.last_message?.id || 0)]));
        if (previous) {
            // The first load only remembers what is there; older unread
            // messages are already shown by the number on the button.
            for (const conversation of conversations) {
                const id = String(conversation.id);
                const last = conversation.last_message;
                if (!last || !Number(conversation.unread || 0) || Number(last.id) <= (previous.get(id) || 0)) continue;
                if (userId(last.sender) === me() || onScreen(id)) continue;
                showToast(conversation, !previous.has(id));
            }
        }
        for (const id of [...state.toasts.keys()]) {
            const conversation = conversations.find(row => String(row.id) === id);
            if (!conversation || !Number(conversation.unread || 0) || onScreen(id)) removeToast(id);
        }
    }
    function toastTitle(conversation, added) {
        const count = Number(conversation.unread || 0);
        const name = conversationName(conversation);
        if (added && conversation.kind === "group") return interpolate(gettext("Du er lagt til i gruppen «%(name)s»"), {name}, true);
        if (conversation.kind === "common") return interpolate(ngettext("Ny melding i felles partichat", "%(count)s nye meldinger i felles partichat", count), {count}, true);
        if (conversation.kind === "private") return interpolate(ngettext("Ny privat melding fra %(name)s", "%(count)s nye private meldinger fra %(name)s", count), {count, name}, true);
        return interpolate(ngettext("Ny melding i gruppen «%(name)s»", "%(count)s nye meldinger i gruppen «%(name)s»", count), {count, name}, true);
    }
    function toastText(message) {
        const text = window.EnvoyTime.notice(String(message?.text || ""), message?.times).replace(/\s+/g, " ").trim();
        const short = text.length > 120 ? `${text.slice(0, 119)}…` : text;
        if (!message?.sender) return short;
        return `${message.sender.display_name || gettext("Deltaker")}: ${short}`;
    }
    function removeToast(id) {
        const item = state.toasts.get(id);
        if (!item) return;
        window.clearTimeout(item.timer);
        item.element.remove();
        state.toasts.delete(id);
    }
    function holdToast(id, hold) {
        const item = state.toasts.get(id);
        if (!item) return;
        window.clearTimeout(item.timer);
        if (!hold) item.timer = window.setTimeout(() => removeToast(id), TOAST_SECONDS * 1000);
    }
    function showToast(conversation, added) {
        const id = String(conversation.id);
        removeToast(id);
        const title = toastTitle(conversation, added);
        const body = toastText(conversation.last_message);
        const element = node("div", undefined, "party-chat-toast");
        element.dataset.conversationId = id;
        const content = node("div", undefined, "party-chat-toast-text");
        content.append(node("strong", title), node("span", body));
        const open = button(gettext("Åpne"), () => { removeToast(id); openPanel(true, id); });
        open.className = "party-chat-toast-open";
        const close = button("×", () => removeToast(id));
        close.className = "party-chat-toast-close";
        close.setAttribute("aria-label", gettext("Lukk varselet"));
        const actions = node("div", undefined, "party-chat-toast-actions");
        actions.append(open, close);
        element.append(content, actions);
        // Pointing at it or tabbing into it keeps it until you move away.
        element.addEventListener("mouseenter", () => holdToast(id, true));
        element.addEventListener("mouseleave", () => holdToast(id, false));
        element.addEventListener("focusin", () => holdToast(id, true));
        element.addEventListener("focusout", event => { if (!element.contains(event.relatedTarget)) holdToast(id, false); });
        $("toasts").prepend(element);
        state.toasts.set(id, {element, timer: 0});
        holdToast(id, false);
        while (state.toasts.size > MAX_TOASTS) removeToast(state.toasts.keys().next().value);
        $("announce").textContent = `${title}. ${body}`;
    }
    async function selectConversation(id) {
        removeToast(id);
        state.initialSelection = true;
        if (state.selected && !state.pending) putStored("draft", text.value);
        state.revision += 1;
        const revision = state.revision;
        state.selected = id; state.messages.clear(); list.replaceChildren(); state.create = false;
        state.cursor = 0; state.behind = true;
        state.conversation = state.data?.conversations?.find(item => String(item.id) === id) || null;
        $("create").hidden = true; $("thread").hidden = false; $("empty").hidden = true;
        $("members").hidden = true; $("members-toggle").setAttribute("aria-expanded", "false");
        $("new-messages").hidden = true; $("send-status").textContent = ""; error();
        text.value = getStored("draft", id);
        state.pending = null;
        try { state.pending = JSON.parse(getStored("pending", id) || "null"); } catch (_) { putStored("pending", "", id); }
        $("retry").hidden = !state.pending;
        if (state.pending) { text.value = state.pending.text; $("send-status").textContent = gettext("Forrige sending er ikke bekreftet. Prøv samme melding igjen."); }
        renderOverview();
        try {
            const response = await request(messagesURL(id));
            if (revision !== state.revision) return;
            state.hasMore = Boolean(response.has_more); $("older").hidden = !state.hasMore;
            fetched({messages: response.messages});
            if (response.conversation) { state.conversation = response.conversation; $("thread-title").textContent = conversationName(state.conversation); }
            mergeMessages(response.messages, "initial");
        } catch (failure) { if (revision !== state.revision) return; if ([401, 403, 404].includes(failure.status)) lostAccess(); else error(failure.message); }
        setComposeState();
    }
    async function act(payload) {
        if (state.busy) return null;
        state.busy = true; error();
        try {
            const response = await post(payload);
            if (["leave"].includes(payload.action)) clearConversation(true);
            if (response.data) applyData(response.data);
            else await refresh();
            if (payload.action === "add") notice(response.added ? interpolate(ngettext("%(count)s deltaker er lagt til i gruppen.", "%(count)s deltakere er lagt til i gruppen.", response.added), {count: response.added}, true) : gettext("De valgte er allerede med i gruppen."));
            if (payload.action === "create") notice((payload.user_ids || []).length > 1 ? gettext("Gruppen er klar. De du valgte, er med i den nå.") : gettext("Samtalen er klar."));
            return response;
        } catch (failure) {
            if ([401, 403, 404].includes(failure.status)) await refresh();
            error(failure.message); return null;
        } finally { state.busy = false; updateChosen(); }
    }
    async function send(retry = false) {
        if (state.sending || !state.selected || !state.data?.party?.writable) return;
        if (!retry) {
            if (state.pending || !text.value.trim()) return;
            if (!window.crypto?.randomUUID) { error(gettext("Nettleseren støtter ikke sikker meldingsidentitet. Bruk en oppdatert nettleser.")); return; }
            state.pending = {client_id: window.crypto.randomUUID(), text: text.value};
            putStored("pending", JSON.stringify(state.pending)); putStored("draft", text.value);
        }
        if (!state.pending) return;
        const conversationId = state.selected;
        const pending = {...state.pending};
        state.sending = true; $("retry").hidden = true; $("send-status").textContent = gettext("Sender …"); error(); setComposeState();
        try {
            const response = await post({action: "send", conversation_id: conversationId, ...pending});
            clearStored(conversationId);
            if (response.data) { state.data = response.data; state.behind = true; notifyNew(); }
            if (state.selected === conversationId) {
                state.pending = null; text.value = ""; text.readOnly = false;
                if (response.message) mergeMessages([response.message], "sent");
                $("send-status").textContent = gettext("Sendt"); $("retry").hidden = true;
            }
            renderOverview();
        } catch (failure) {
            if (state.selected === conversationId) {
                if ([401, 403, 404].includes(failure.status)) { lostAccess(); }
                else if ([400, 422].includes(failure.status)) {
                    state.pending = null; putStored("pending", ""); text.readOnly = false;
                    $("send-status").textContent = interpolate(gettext("%(value1)s Teksten er beholdt og kan rettes."), {value1: (failure.message)}, true);
                    $("retry").hidden = true;
                } else {
                    $("send-status").textContent = interpolate(gettext("%(value1)s Samme melding og meldings-ID brukes ved nytt forsøk."), {value1: (failure.message)}, true);
                    $("retry").hidden = false;
                }
            }
        } finally { state.sending = false; setComposeState(); }
        // Somebody wrote just before: show it at once.
        if (state.data?.conversations?.some(item => String(item.id) === state.selected && Number(item.unread || 0) > 0)) refresh();
    }
    async function refresh() {
        if (state.loading) return;
        state.loading = true;
        const selected = state.selected;
        const revision = state.revision;
        let overviewLoaded = false;
        try {
            const url = new URL(root.dataset.chatUrl, window.location.origin);
            if (state.data?.mark) url.searchParams.set("seen", state.data.mark);
            const response = await request(url);
            overviewLoaded = true;
            $("new").disabled = false;
            if (!response.unchanged) applyData(response);
            // Nothing new in the overview means no new messages either.
            if (state.behind && state.selected && state.selected === selected && state.open && !state.create && revision === state.revision) {
                const messages = await request(messagesURL(selected, {after: state.cursor}));
                if (state.selected === selected && revision === state.revision) { fetched(messages); mergeMessages(messages.messages); if (nearBottom()) markRead(); }
            }
            if (!state.selected && state.open && !state.create && !state.initialSelection) {
                const common = state.data.conversations?.find(item => item.kind === "common");
                const target = unreadConversation() || (common ? String(common.id) : "");
                if (target) await selectConversation(target);
            }
        } catch (failure) {
            if ([401, 403, 404].includes(failure.status)) lostAccess(!overviewLoaded);
            else error(failure.message);
        } finally { state.loading = false; }
    }
    function openPanel(open = true, conversationId = "") {
        state.open = open; $("panel").hidden = !open;
        $("toggle").setAttribute("aria-expanded", String(open));
        $("toggle").hidden = open && root.dataset.standalone !== "true";
        if (root.dataset.standalone !== "true") document.body.classList.toggle("party-chat-open", open);
        // Notifications sit above the chat button, or at the top of the panel.
        $("toasts").classList.toggle("is-in-panel", open && root.dataset.standalone !== "true");
        if (!open) return;
        const target = conversationId || (state.create ? "" : unreadConversation());
        if (target) selectConversation(target);
        else if (state.selected) markRead();
        refresh();
    }
    $("toggle").addEventListener("click", () => openPanel(!state.open));
    $("close").addEventListener("click", () => openPanel(false));
    $("new").addEventListener("click", () => { if (state.data) openCreate(); });
    $("create-cancel").addEventListener("click", closeCreate);
    $("conversation-search").addEventListener("input", renderOverview);
    $("participant-search").addEventListener("input", renderParticipants);
    $("create-confirm").addEventListener("click", async () => {
        if (!state.chosen.size) return;
        const payload = state.invite ? {action: "add", conversation_id: state.selected, user_ids: [...state.chosen]} : {action: "create", user_ids: [...state.chosen], name: $("new-name").value.trim()};
        const response = await act(payload);
        if (!response) return;
        closeCreate();
        const id = response.conversation_id || response.conversation?.id;
        if (id) await selectConversation(String(id));
    });
    $("members-toggle").addEventListener("click", () => { const open = $("members").hidden; $("members").hidden = !open; $("members-toggle").setAttribute("aria-expanded", String(open)); if (open) renderMembers(); });
    text.addEventListener("input", () => { if (!state.pending) putStored("draft", text.value); setComposeState(); });
    $("compose").addEventListener("submit", event => { event.preventDefault(); send(); });
    text.addEventListener("keydown", event => { if (event.key === "Enter" && (event.ctrlKey || event.metaKey)) { event.preventDefault(); send(); } });
    $("retry").addEventListener("click", () => send(true));
    $("new-messages").addEventListener("click", bottom);
    list.addEventListener("scroll", () => { if (nearBottom()) { $("new-messages").hidden = true; markRead(); } }, {passive: true});
    $("older").addEventListener("click", async () => {
        if (!state.selected || !state.hasMore || $("older").disabled) return;
        const id = state.selected, revision = state.revision;
        $("older").disabled = true;
        try {
            const first = Math.min(...state.messages.keys());
            const response = await request(messagesURL(id, {before: first}));
            if (id !== state.selected || revision !== state.revision) return;
            state.hasMore = Boolean(response.has_more); $("older").hidden = !state.hasMore; mergeMessages(response.messages, "older");
        } catch (failure) { if ([401, 403, 404].includes(failure.status)) lostAccess(); else error(failure.message); }
        finally { $("older").disabled = false; }
    });
    document.addEventListener("visibilitychange", () => { if (!document.hidden) refresh(); });
    window.addEventListener("online", refresh);
    if (root.dataset.standalone === "true") openPanel();
    else refresh();
    window.setInterval(() => { if (!document.hidden) refresh(); }, 6000);
})();
