(() => {
    "use strict";
    const csrf = () => document.cookie.split("; ").find(row => row.startsWith("csrftoken="))?.split("=").slice(1).join("=") || document.querySelector("[name=csrfmiddlewaretoken]")?.value || "";
    let pending = false, lastInteraction = Date.now();
    for (const event of ["pointerdown", "keydown", "touchstart"]) document.addEventListener(event, () => {lastInteraction=Date.now()}, {passive:true});
    async function refresh() {
        if (document.hidden || pending) return;
        pending = true;
        try {
            const token = csrf();
            if (token && Date.now()-lastInteraction < 180000) await fetch("/social/presence/", {method:"POST",credentials:"same-origin",headers:{"X-CSRFToken":decodeURIComponent(token)}});
            const response = await fetch("/social/notifications/", {credentials:"same-origin",headers:{"Accept":"application/json"}});
            if (!response.ok || !response.headers.get("content-type")?.includes("application/json")) return;
            const data = await response.json(), count = data.friend_requests + data.party_invitations;
            let banner = document.getElementById("social-notifications");
            if (!banner) {
                banner = document.createElement("aside");banner.id = "social-notifications";banner.className = "social-notification";banner.setAttribute("aria-live","polite");
                const anchor = document.createElement("a");anchor.href = "/friends/";banner.append(anchor);
                document.querySelector(".topbar")?.after(banner);
            }
            banner.hidden = count === 0;
            banner.firstElementChild.textContent = interpolate(gettext("%(friends)s · %(games)s – åpne venner"), {friends: interpolate(ngettext("%(count)s venneforespørsel", "%(count)s venneforespørsler", data.friend_requests), {count: data.friend_requests}, true), games: interpolate(ngettext("%(count)s partiinvitasjon", "%(count)s partiinvitasjoner", data.party_invitations), {count: data.party_invitations}, true)}, true);
        } catch (_) { /* The next polling interval retries without changing the page. */ }
        finally { pending = false; }
    }
    refresh();setInterval(refresh,60000);document.addEventListener("visibilitychange",()=>{if(!document.hidden)refresh()});
    const name = document.getElementById("id_display_name"), image = document.getElementById("id_avatar");
    name?.addEventListener("input",()=>{document.getElementById("profile-preview-name").textContent=name.value});
    let previewURL;
    image?.addEventListener("change",()=>{const file=image.files?.[0];if(!file)return;if(previewURL)URL.revokeObjectURL(previewURL);previewURL=URL.createObjectURL(file);document.getElementById("profile-preview-image").src=previewURL});
})();
