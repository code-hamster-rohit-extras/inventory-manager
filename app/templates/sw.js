/* Keeps the app's own files on the device, so that it opens quickly. Data and sign-in never go through here. */
const VERSION = "{{VERSION}}";
const CACHE = `app-${VERSION}`;
const OFFLINE_PAGE = "/offline";
const FILES = "{{PRECACHE}}"; // the server puts the list of scripts, styles and fonts here

self.addEventListener("install", (event) => {
  event.waitUntil((async () => {
    const cache = await caches.open(CACHE);
    await cache.addAll([OFFLINE_PAGE, ...FILES]);
    await self.skipWaiting();
  })());
});

self.addEventListener("activate", (event) => {
  event.waitUntil((async () => {
    const outdated = (await caches.keys()).filter((name) => name !== CACHE);
    await Promise.all(outdated.map((name) => caches.delete(name)));
    await self.clients.claim();
    for (const client of await self.clients.matchAll()) client.postMessage({ version: VERSION });
  })());
});

self.addEventListener("fetch", (event) => {
  const { request } = event;
  const { origin, pathname } = new URL(request.url);
  if (request.method !== "GET" || origin !== self.location.origin) return;
  if (pathname.startsWith("/assets/")) {
    event.respondWith(caches.match(request).then((file) => file ?? fetch(request)));
  } else if (request.mode === "navigate" && !pathname.startsWith("/api/")) {
    event.respondWith(fetch(request).catch(() => caches.match(OFFLINE_PAGE)));
  }
});
