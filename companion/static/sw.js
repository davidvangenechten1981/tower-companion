// Minimal service worker: makes the app installable. Nothing is cached, so
// authenticated pages never end up in a cache.
self.addEventListener("install", function () { self.skipWaiting(); });
self.addEventListener("activate", function (e) { e.waitUntil(self.clients.claim()); });
self.addEventListener("fetch", function () { /* network only */ });
