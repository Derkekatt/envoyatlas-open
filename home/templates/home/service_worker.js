{% load static %}/* EnvoyAtlas service worker: shows push notifications and opens the right page.
   It caches no pages, so the site is never shown out of date. */
"use strict";
const ICON = "{% static 'home/app-icon-192.png' %}";
const BADGE = "{% static 'home/app-badge-96.png' %}";

self.addEventListener("install", () => self.skipWaiting());
self.addEventListener("activate", event => event.waitUntil(self.clients.claim()));

self.addEventListener("push", event => {
    let data = {};
    try { data = event.data ? event.data.json() : {}; } catch (error) { data = {}; }
    const options = {body: data.body || "", tag: data.tag || "envoyatlas", icon: ICON, badge: BADGE,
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
