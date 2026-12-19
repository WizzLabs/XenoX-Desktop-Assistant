// A key is scoped to this browser and this origin. Never serialize private key material.
export async function createKey() {
  const { publicKey, privateKey } = await crypto.subtle.generateKey(
    { name: "ECDSA", namedCurve: "P-256" }, false, ["sign", "verify"]
  );
  const spki = await crypto.subtle.exportKey("spki", publicKey);
  const hash = new Uint8Array(await crypto.subtle.digest("SHA-256", spki));
  const fingerprint = Array.from(hash.slice(0, 8), n => n.toString(16).padStart(2, "0")).join("");
  return { publicKey: base64(spki), privateKey, fingerprint };
}

function base64(bytes) {
  return btoa(String.fromCharCode(...new Uint8Array(bytes)));
}

export async function keyStore() {
  const db = await new Promise((resolve, reject) => {
    const req = indexedDB.open("xenox-controller", 1);
    req.onupgradeneeded = () => req.result.createObjectStore("identity");
    req.onsuccess = () => resolve(req.result);
    req.onerror = () => reject(req.error);
  });
  // Add rather than overwrite if a second tab starts pairing concurrently.
  function transact(mode, operation) {
    return new Promise((resolve, reject) => {
      const tx = db.transaction("identity", mode);
      const req = operation(tx.objectStore("identity"));
      tx.oncomplete = () => resolve(req.result);
      tx.onabort = () => reject(tx.error);
    });
  }
  return {
    read: () => transact("readonly", store => store.get("key")),
    add: key => transact("readwrite", store => store.add(key, "key")),
    remove: fingerprint => transact("readwrite", store => {
      const req = store.get("key");
      req.onsuccess = () => {
        if (req.result?.fingerprint === fingerprint) store.delete("key");
      };
      return req;
    })
  };
}

export class RequestError extends Error {}

async function post(path, data) {
  const response = await fetch("/control/" + path, {
    method: "POST", credentials: "omit", mode: "same-origin", redirect: "error",
    headers: { "Content-Type": "application/json" }, cache: "no-store",
    signal: AbortSignal.timeout(data.action === "task" ? 60000 : data.action === "ask" ? 28000 : 10000), body: JSON.stringify(data)
  });
  if (!response.ok) {
    throw new RequestError(response.status === 429
      ? "Too many requests. Wait before trying again."
      : "Request declined. Verify access and pairing on your desktop.");
  }
  return response.json();
}

export function canMute(result) {
  return result?.state === "paired" && result.muted === false &&
    Array.isArray(result.permissions) && result.permissions.includes("mute");
}

export function validCode(code) {
  return /^[0-9]{6}$/.test(code) || /^[A-Za-z0-9_-]{8,256}$/.test(code);
}

export async function request(key, action, code = "", question = "") {
  if (!["pair", "status", "mute", "revoke", "ask", "task", "cancel"].includes(action) ||
      (action === "pair" ? !validCode(code) : code !== "")) {
    throw new RequestError("Check the pairing code and try again.");
  }
  const text = new TextEncoder().encode(question.trim());
  const content = action === "ask" || action === "task";
  if (content && (!text.length || text.length > 1024)) {
    throw new RequestError("Enter a question up to 1024 bytes.");
  }
  const extra = content ? {question: base64(text)} : {};
  const routeKey = "xenox-route-" + key.fingerprint;
  const route = globalThis.localStorage?.getItem(routeKey);
  const challenge = await post("challenge", /^[0-9]{6}$/.test(code) ? {code} : route ? {route} : {});
  const {nonce} = challenge;
  if (route && action !== "pair" && challenge.route !== route) throw new RequestError("Desktop changed. Pair again.");
  if (typeof nonce !== "string" || !/^[a-zA-Z0-9_+=/-]{16,512}$/.test(nonce)) {
    throw new RequestError("The desktop challenge is invalid.");
  }
  const { publicKey, privateKey } = key;
  const fields = ["xenox-v1", nonce, action, publicKey, code];
  if (content) fields.push(extra.question);
  const message = fields.join("\n");
  const bytes = await crypto.subtle.sign(
    { name: "ECDSA", hash: "SHA-256" }, privateKey, new TextEncoder().encode(message)
  );
  const result = await post("request", { nonce, action, publicKey, signature: base64(bytes), code, ...extra });
  if (!["pending", "paired", "revoked"].includes(result.state) ||
      (action === "revoke" && result.state !== "revoked") ||
      (result.state === "paired" && !Array.isArray(result.permissions))) {
    throw new RequestError("Unexpected desktop response. Check status again.");
  }
  if (result.state !== "revoked" && (!Number.isInteger(result.expiresIn) ||
      result.expiresIn < 0 || result.expiresIn > 28800)) {
    throw new RequestError("Invalid session lifetime. Check access on your desktop.");
  }
  if (action === "pair" && result.state === "pending" && /^[a-f0-9]{64}$/.test(challenge.route)) {
    localStorage.setItem(routeKey, challenge.route);
  }
  return result;
}
