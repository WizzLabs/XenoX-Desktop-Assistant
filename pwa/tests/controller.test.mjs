import assert from "node:assert/strict";
import { test } from "node:test";
import { readFile } from "node:fs/promises";
import { runInNewContext } from "node:vm";
import { canMute, createKey, request, validCode } from "../controller.js";

test("nonextractable key, SPKI fingerprint and raw signed v1 requests", async t => {
  const key = await createKey();
  assert.equal(key.privateKey.extractable, false);
  await assert.rejects(crypto.subtle.exportKey("pkcs8", key.privateKey));
  const spki = Buffer.from(key.publicKey, "base64");
  const hash = await crypto.subtle.digest("SHA-256", spki);
  assert.equal(key.fingerprint, Buffer.from(hash).toString("hex").slice(0, 16));
  const publicKey = await crypto.subtle.importKey("spki", spki,
      {name: "ECDSA", namedCurve: "P-256"}, false, ["verify"]);
  let nonce, seen = 0;
  t.mock.method(globalThis, "fetch", async (path, init) => {
    assert.equal(init.method, "POST");
    assert.equal(init.redirect, "error");
    assert.equal(init.mode, "same-origin");
    assert.equal(init.credentials, "omit");
    assert.equal(init.cache, "no-store");
    if (path === "/control/challenge") {
      assert.equal(init.body, "{}");
      nonce = crypto.randomUUID();
      return Response.json({nonce});
    }
    assert.equal(path, "/control/request");
    const body = JSON.parse(init.body);
    assert.equal(body.nonce, nonce);
    assert.equal(body.publicKey, key.publicKey);
    const message = new TextEncoder().encode(
      ["xenox-v1", nonce, body.action, key.publicKey, body.code].join("\n"));
    const signature = Buffer.from(body.signature, "base64");
    assert.equal(signature.length, 64);
    assert.ok(await crypto.subtle.verify({name:"ECDSA", hash:"SHA-256"}, publicKey, signature, message));
    nonce = null;
    seen++;
    return Response.json({state: body.action === "pair" ? "pending" :
      body.action === "revoke" ? "revoked" : "paired", permissions: ["status", "mute"],
      expiresIn: 120, muted: body.action === "mute"});
  });
  for (const action of ["pair", "status", "mute", "revoke"]) {
    await request(key, action, action === "pair" ? "mock-secret" : "");
  }
  assert.equal(seen, 4);
});

test("invalid code, unknown action and malformed challenge fail closed", async t => {
  assert.equal(validCode("a\nbbcdefgh"), false);
  const fake = t.mock.method(globalThis, "fetch", async () => Response.json({nonce: "a\nb"}));
  await assert.rejects(request({}, "unmute"));
  await assert.rejects(request({}, "status", "unexpected"));
  await assert.rejects(request({}, "pair", "bad"));
  assert.equal(fake.mock.callCount(), 0);
  await assert.rejects(request({}, "mute"), /challenge/);
  assert.equal(fake.mock.callCount(), 1);
});

test("missing session lifetime never enables a stale grant", async t => {
  const key = await createKey();
  t.mock.method(globalThis, "fetch", async path => Response.json(
    path.endsWith("challenge") ? {nonce: crypto.randomUUID()} :
      {state:"paired", permissions:["mute"], muted:false}));
  await assert.rejects(request(key, "status"), /lifetime/);
});

test("mute requires a paired result, grant and verified unmuted state", () => {
  const state = {state:"paired", permissions:["status","mute"], muted:false};
  assert.equal(canMute(state), true);
  for (const change of [{state:"pending"}, {permissions:["status"]}, {muted:true},
                        {muted:null}, {permissions:"mute"}, {state:"revoked"}]) {
    assert.equal(canMute({...state, ...change}), false);
  }
});

test("service worker only intercepts exact public shell GETs", async () => {
  const listeners = {};
  const scope = "https://example.invalid/pwa/";
  const source = await readFile(new URL("../sw.js", import.meta.url), "utf8");
  runInNewContext(source, {URL, self:{registration:{scope},
    addEventListener(name, handler) {listeners[name] = handler;}}, fetch: async () => ({})});
  let intercepted = 0;
  const check = (path, method) => listeners.fetch({
    request:{url:new URL(path, scope).href, method},
    respondWith() {intercepted++; }
  });
  check("/control/request", "POST");
  check("/control/challenge", "GET");
  check("/pwa/?code=test", "GET");
  check("https://different.invalid/pwa/", "GET");
  check("app.js", "POST");
  assert.equal(intercepted, 0);
  check("app.js", "GET");
  assert.equal(intercepted, 1);
});

test("manifest is scoped to the shell and both icon sizes exist", async () => {
  const manifest = JSON.parse(await readFile(new URL("../manifest.webmanifest", import.meta.url)));
  assert.equal(manifest.start_url, "./");
  assert.equal(manifest.scope, "./");
  assert.equal(manifest.display, "standalone");
  for (const icon of manifest.icons) {
    const png = await readFile(new URL("../" + icon.src, import.meta.url));
    assert.equal(icon.sizes, png.readUInt32BE(16) + "x" + png.readUInt32BE(20));
  }
});
