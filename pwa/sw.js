// Only cache this controller's public shell. Never intercept control requests.
const prefix = "xenox-controller-shell-";
const version = prefix + "8";
const paths = ["./", "app.js", "controller.js", "style.css", "manifest.webmanifest",
               "icon-192.png", "icon-512.png"].map(path => new URL(path, self.registration.scope).href);

self.addEventListener("install", event => {
  event.waitUntil(caches.open(version).then(cache => cache.addAll(paths)));
});

self.addEventListener("activate", event => {
  event.waitUntil((async () => {
    const names = await caches.keys();
    await Promise.all(names.filter(name => name.startsWith(prefix) && name !== version)
      .map(name => caches.delete(name)));
    await self.clients.claim();
  })());
});

self.addEventListener("fetch", event => {
  const { request } = event;
  if (request.method !== "GET" || !paths.includes(request.url)) return;
  event.respondWith(fetch(request).catch(async () => {
    const shell = await caches.open(version);
    return await shell.match(request) || Response.error();
  }));
});

