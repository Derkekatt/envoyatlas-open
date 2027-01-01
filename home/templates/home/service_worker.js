{% load static %}/* EnvoyAtlas service worker: shows push notifications and opens the right page.
   It caches no pages, so the site is never shown out of date. */
"use strict";
const ICON = "{% static 'home/app-icon-192.png' %}";
const BADGE = "{% static 'home/app-badge-96.png' %}";

self.addEventListener("install", () => self.skipWaiting());
self.addEventListener("activate", event => event.waitUntil(self.clients.claim()));

// The deadline is written in Norwegian time (home/notifications.py). The device
// shows its own instead; if it cannot, the notice stays as it was written.
function inOwnTime(data) {
    const body = data.body || "", deadline = data.deadline;
    if (!deadline) return body;
    try {
        const own = new Intl.DateTimeFormat(data.language === "nb" ? "nb-NO" : "en-GB",
            {day: "numeric", month: "short", year: "numeric", hour: "2-digit", minute: "2-digit"}).format(new Date(deadline.at));
        return body.replace(deadline.text, () => `${own} ${deadline.label}`);
    } catch (error) { return body; }
}

self.addEventListener("push", event => {
    let data = {};
    try { data = event.data ? event.data.json() : {}; } catch (error) { data = {}; }
    const options = {body: inOwnTime(data), tag: data.tag || "envoyatlas", icon: ICON, badge: BADGE,
        data: {url: typeof data.url === "string" ? data.url : "/"}};
    event.waitUntil(self.registration.showNotification(data.title || "EnvoyAtlas", options));
});

self.addEventListener("notificationclick", event => {
    event.notification.close();
    const target = new URL(event.notification.data && event.notification.data.url || "/", self.location.origin);
    // Only pages on this site; a notification can never open another address.
    if (target.origin !== self.location.origin) return;
    event.waitUntil((async () => {
        const windows = await self.clients.matchAll({type: "window", includeUncontrolled: true});
        for (const client of windows) {
            if (new URL(client.url).pathname === target.pathname && "focus" in client) return client.focus();
        }
        return self.clients.openWindow(target.href);
    })());
});
