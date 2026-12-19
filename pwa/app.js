import { createKey, keyStore, request, canMute, validCode, RequestError } from "./controller.js";

const get = id => document.getElementById(id);
const labels = { pair: "Pairing", status: "Status", mute: "Mute", ask: "Question", task: "Desktop request", revoke: "Revocation" };
let store, key, result, busy = false;
let generation = 0, timer, expires = 0, nextRefresh = 0;
let invite = location.hash.slice(1);
if (location.hash || location.search) history.replaceState(null, "", location.pathname);

function log(message) {
  const row = document.createElement("li");
  const time = document.createElement("time");
  time.textContent = new Date().toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
  row.append(time, message);
  get("activity").hidden = false;
  const list = get("events");
  list.prepend(row);
  if (list.childElementCount > 10) list.lastChild.remove();
}

function render(note) {
  const paired = result?.state === "paired";
  const pending = result?.state === "pending";
  get("state").textContent = paired ? "Paired" : pending ? "Pending" : key ? "Unverified" : "Disconnected";
  get("message").textContent = note;
  document.body.classList.toggle("has-chat", paired && result.permissions.includes("ask"));
  document.body.classList.toggle("has-key", Boolean(key));

  document.body.dataset.state = pending ? "pending" : paired ? "paired" : "offline";
  if (paired && result.assistant && !busy) get("message").textContent += " · " + result.assistant;
  if (pending) get("message").setAttribute("role", "alert");
  else get("message").setAttribute("role", "status");
  get("identity").hidden = get("manage").hidden = !key;
  get("pairing").hidden = !store || paired || pending;
  get("fingerprint").textContent = key?.fingerprint ?? "";
  get("grants").textContent = paired ? "Permissions · " +
    ["status", "mute", "ask"].filter(p => result.permissions.includes(p)).join(", ") : "";
  get("mic").textContent = paired && typeof result.muted === "boolean"
    ? "Last check · Assistant microphone " + (result.muted ? "muted" : "unmuted") : "";
  get("mute").hidden = !canMute(result);
  get("read").hidden = !paired || !get("answer").textContent || !window.speechSynthesis;
  get("task").hidden = !paired || !result.permissions.includes("task");
  get("ask").hidden = !paired || !result.permissions.includes("ask");
  get("questions").hidden = get("ask").hidden && get("task").hidden;
  get("question").placeholder = get("ask").hidden ? "Request a desktop task" : "Type your question";
  if (paired && result.assistant) get("mic").textContent += " · " + result.assistant;
  if (get("questions").hidden) {
    window.speechSynthesis?.cancel();
    get("read").hidden=true;
    get("question").value = "";
    get("answer").textContent = get("asked").textContent = "";
  }
  for (const control of document.querySelectorAll("section:not(#settings) button, #manage button, #code, #question")) control.disabled = busy;
  get("cancel").disabled = false;
  document.body.classList.toggle("connecting",busy || pending);
  if (paired && result.assistant && !busy) get("message").textContent += " · " + result.assistant;
  if (pending) get("message").textContent = note + " · " + key.fingerprint;
  if (!get("code").value) for (const input of digits) input.value = "";
}

function invalidate(note) {
  generation++;
  clearTimeout(timer);
  result = null;
  expires = 0;
  render(note);
}

function refresh() {
  clearTimeout(timer);
  if (!key || busy || document.hidden || !navigator.onLine || get("code").value) return;
  const now = Date.now();
  if (expires && now >= expires) invalidate("Session time elapsed. Check status to reconnect.");
  // Avoid repeated status requests when switching rapidly between apps.
  if (now < nextRefresh) {
    timer = setTimeout(refresh, nextRefresh - now);
    return;
  }
  run("status", true);
}

async function run(action, automatic = false) {
  if (busy) return;
  if (action === 'pair') stopCamera();
  if ((action === "ask" || action === "mute") && expires && Date.now() >= expires) {
    invalidate("Session time elapsed. Check status before continuing.");
    return;
  }
  if (["task","ask"].includes(action) && !result?.permissions?.includes(action)) return;
  if (action === "task" && !confirm("Send this text to your desktop for local approval in the current assistant conversation?")) return;
  if (action === "mute" && !canMute(result)) return;
  if (action === "revoke" && !confirm("Revoke this device and remove its local key?")) return;
  if (action === "forget" && !confirm("Forget this key locally? This does not revoke access on your desktop. Revoke there as well.")) return;
  const code = action === "pair" ? get("code").value.trim() : "";
  get("code").value = "";
  const started = Date.now();
  const stamp = generation;
  const previous = result?.state;
  clearTimeout(timer);
  busy = true;
  let note;
  try {
    const content = action === "ask" || action === "task";
    get("cancel").hidden = !content || !result?.assistant;
    render(action === "task" ? "Waiting for desktop approval…" : action === "ask" ? "Waiting for XenoX…" : automatic ? "Checking access…" : "Working…");
    if (action === "forget") {
      localStorage.removeItem("xenox-route-"+key.fingerprint);
      await store.remove(key.fingerprint);
      key = result = null;
      showPage("home");
      note = "Local key removed. Check revocation on your desktop.";
      log(note);
      return;
    }
    if (action === "pair" && !key) {
      if (!validCode(code)) throw new RequestError("Check the pairing code and try again.");
      const fresh = await createKey();
      await store.add(fresh);
      key = fresh;
    }
    if (!key || (await store.read())?.fingerprint !== key.fingerprint) {
      key = result = null;
      showPage("home");
      throw new RequestError("The saved key changed. Reload this page.");
    }
    if (stamp !== generation) return;
    const reply = await request(key, action, code, content ? get("question").value : "");
    if (reply.state === "revoked") {
      localStorage.removeItem("xenox-route-"+key.fingerprint);
      await store.remove(key.fingerprint);
      key = result = null;
      showPage("home");
      note = "Access revoked. Pair again to reconnect.";
      log("Access revoked");
      return;
    }
    if (stamp !== generation) return;
    if (reply.assistant && reply.assistant !== result?.assistant) log("Assistant · "+reply.assistant);
    result = reply;
    if (reply.state === "paired" && previous === "pending") showPage("home");
    // Count network time against the grant. The desktop enforces the actual deadline.
    expires = started + Math.floor(reply.expiresIn * 1000);
    if (Date.now() >= expires) throw new RequestError("Session time elapsed. Check status again.");
    if (content) {
      get("asked").textContent = get("question").value;
      get("answer").textContent = result.answer || "No answer returned.";
      get("question").value = "";
    }
    note = result.state === "pending"
      ? "Compare the fingerprint and approve on the desktop. Then check status."
      : action === "mute" && !result.muted
        ? "Mute was not verified. Check status again."
        : "Connected. Access expires in up to " + Math.ceil((expires - Date.now()) / 60000) + " min.";
    if (!automatic || previous !== result.state) {
      log(labels[action] + " · " + result.state +
        (action === "mute" ? (result.muted ? " · muted" : " · unverified") : ""));
    }
  } catch (error) {
    result = null;
    expires = 0;
    note = error instanceof RequestError ? error.message :
      "No confirmation. Check status before retrying. Your previous action may have completed.";
    log((labels[action] ?? "Local key") + " · unconfirmed");
  } finally {
    get("cancel").hidden = true;
    busy = false;
    if (stamp !== generation) {
      result = null;
      render("Access needs verification. Check status before retrying.");
      refresh();
    } else {
      render(note);
      if (!result && key && automatic && navigator.onLine && !document.hidden) {
        nextRefresh = Date.now()+20000;
        timer=setTimeout(refresh,20000);
      }
      if (result) {
        nextRefresh = Date.now() + 5000;
        timer = setTimeout(refresh, Math.max(0, Math.min(result.state === "pending" ? 5000 : 60000, expires - Date.now())));
      }
    }
  }
}

for (const action of [...Object.keys(labels), "forget"]) {
  get(action).addEventListener("click", () => run(action));
}

const digits = [];
get("read").onclick=()=>{
  const voice=speechSynthesis.getVoices().find(v=>v.localService && v.lang.startsWith(navigator.language.split("-")[0]));
  if(!voice){get("message").textContent="No local speech voice is available.";return;}
  speechSynthesis.cancel();
  const speech=new SpeechSynthesisUtterance(get("answer").textContent);
  speech.voice=voice;
  speechSynthesis.speak(speech);
};
function fillCode(value) {
  if(value.length>6) get("legacy").open=true;
  get("code").value = value;
  digits.forEach((d,i)=>d.value = /^\d{1,6}$/.test(value) ? value[i] || "" : "");
}
for (let i=0;i<6;i++) {
  const d=document.createElement("input");
  d.inputMode="numeric";
  d.autocomplete=i===0?"one-time-code":"off";
  d.type="text";
  d.setAttribute("aria-label","Digit "+(i+1));
  d.onfocus=()=>d.select();
  d.oninput=()=>{
    const value=d.value.replace(/\D/g,"").slice(0,6);
    d.value=value[0] || "";
    if (value.length===6) fillCode(value);
    else {
      get("code").value=digits.map(x=>x.value).join("");
      if (value) digits[i+1]?.focus();
    }
  };
  d.onkeydown=e=>{
    if (e.key==="Backspace" && !d.value) digits[i-1]?.focus();
    if (e.key==="Enter") get("pair").click();
  };
  get("digits").append(d);
  digits.push(d);
}
get("code").oninput=()=>fillCode(get("code").value);
get("cancel").onclick=async()=>{
  try {
    const r=await request(key,"cancel");
    log(r.progress || "Check status before retrying");
  } catch { log("Cancellation unconfirmed"); }
};
let stream, cameraId=0;
function stopCamera() {
  cameraId++;
  stream?.getTracks().forEach(t=>t.stop());
  stream=null;
  get("preview").srcObject=null;
  get("preview").hidden=true;
  get("scan").textContent="Scan QR code";
}
if (window.BarcodeDetector && navigator.mediaDevices?.getUserMedia) {
  get("scan").hidden=false;
  get("scan").onclick=async()=>{
    if (stream) return stopCamera();
    const turn=++cameraId;
    try {
      const detector=new BarcodeDetector({formats:["qr_code"]});
      const camera=await navigator.mediaDevices.getUserMedia({video:{facingMode:"environment"}});
      if(turn!==cameraId) return camera.getTracks().forEach(t=>t.stop());
      stream=camera;
      const video=get("preview");
      video.srcObject=stream;
      video.hidden=false;
      get("scan").textContent="Stop scanning";
      await video.play();
      for(let n=0;n<180 && cameraId===turn;n++) {
        const [hit]=await detector.detect(video);
        if(cameraId!==turn) return;
        if(hit){
          const url=new URL(hit.rawValue);
          const code=url.hash.slice(1);
          if(url.origin!==location.origin || url.pathname!=="/pwa/" || !validCode(code)) throw Error();
          fillCode(code);
          stopCamera();
          get("pair").focus();
          return;
        }
        await new Promise(resolve=>setTimeout(resolve,180));
      }
    } catch {
      if(turn===cameraId) get("message").textContent="Use your phone camera or enter the code.";
    } finally { if(turn===cameraId) stopCamera(); }
  };
}

function suspend() {
  stopCamera();
  get("code").value = "";
  invalidate("Check status to verify this browser’s access.");
}

document.addEventListener("visibilitychange", () => document.hidden ? suspend() : refresh());
window.addEventListener("pagehide", suspend);
window.addEventListener("pageshow", event => { if (event.persisted) refresh(); });
window.addEventListener("offline", () => invalidate("Offline. No actions are queued."));
window.addEventListener("online", refresh);

async function start() {
  if (!isSecureContext || !crypto.subtle || window.top !== window.self) {
    render("Open this app directly from the secure address on your desktop.");
    return;
  }
  if ("serviceWorker" in navigator) {
    navigator.serviceWorker.register("./sw.js", {updateViaCache: "none"}).then(registration => {
      const notice = () => log("Update ready. Close all XenoX tabs and reopen the app.");
      if (registration.waiting) notice();
      registration.addEventListener("updatefound", () => {
        const worker = registration.installing;
        worker?.addEventListener("statechange", () => {
          if (worker.state === "installed" && navigator.serviceWorker.controller) notice();
        });
      });
    }).catch(() => log("Offline shell unavailable."));
  }
  try {
    store = await keyStore();
    key = await store.read();
    if (validCode(invite)) fillCode(invite);
    render(key ? "Check status to verify this browser’s access." : "Connect to your own computer.");
    if (!navigator.onLine) invalidate("Offline. No actions are queued.");
    else refresh();
  } catch {
    store = null;
    render("Secure key storage is unavailable. Allow browser storage and reload.");
  } finally {
    invite = "";
  }
}



for (const id of ["still", "solid"]) {
  const input = get(id);
  const pref = id === "still" ? "motion" : "transparency";
  input.checked = matchMedia("(prefers-reduced-" + pref + ": reduce)").matches;
  try {
    const saved = localStorage.getItem("appearance-" + id);
    if (saved !== null) input.checked = saved === "true";
  } catch {}
  const apply = () => {
    document.body.classList.toggle(id, input.checked);
    get("motion").setAttribute("aria-pressed", String(get("still").checked));
  };
  apply();
  input.onchange = () => {
    apply();
    try { localStorage.setItem("appearance-" + id, String(input.checked)); } catch {}
  };
}
get("motion").onclick = () => get("still").click();
for (const [id, button] of [["code","pair"], ["question","ask"]]) {
  get(id).onkeydown = event => {
    if (!event.isComposing && event.key === "Enter") {
      get(id).blur();
      get(button === "ask" && get("ask").hidden ? "task" : button).click();
    }
  };
}
const tabs = [...document.querySelectorAll("nav button")];
function showPage(name) {
  stopCamera();
  document.body.dataset.page = name;
  for (const item of tabs) {
    if (item.dataset.page === name) item.setAttribute("aria-current","page");
    else item.removeAttribute("aria-current");
  }
  window.scrollTo(0,0);
}
tabs.forEach(tab => tab.onclick = () => showPage(tab.dataset.page));
showPage("home");

// Project folded luminous ribbons from object space. Vary brightness by depth.
function animate() {
  const canvas = document.querySelector("canvas");
  const c = canvas.getContext("2d");
  if (!c) return;
  c.translate(260,210);
  const glow = c.createRadialGradient(0,0,50,0,0,210);
  glow.addColorStop(0,"#244bd240");
  glow.addColorStop(.56,"#3374ff52");
  glow.addColorStop(1,"#4b37ff00");
  let phase = 0, last = 0, visible = true, quality = 28, previous;
  const {sin,cos,PI} = Math;
  function draw(now) {
    cancelAnimationFrame(frame);
    if (!visible || document.hidden) return;
    const state = document.body.dataset.state;
    if (!get("still").checked) frame = requestAnimationFrame(draw);
    if (now-last < (busy ? 20 : 40) && previous === state) return;
    const start = performance.now();
    phase += Math.min(.08,(now-last)/1000) * (busy ? 1.6 : .51);
    previous = state;
    last = now;
    c.clearRect(-260,-210,520,420);
    c.fillStyle = glow;
    c.fillRect(-240,-210,480,420);
    c.globalCompositeOperation = "lighter";
    for(let i=0;i<quality*3;i++){
      const band = Math.floor(i/quality), k = (i%quality)/quality-.5;
      const tilt = band*PI/3+phase*.24, angle = phase+band*2;
      const line = c.createLinearGradient(-145,-65,145,65);
      line.addColorStop(0, state==="pending" ? "#ff9a29" : "#18eeff");
      line.addColorStop(.52,"#245fff");
      line.addColorStop(1,"#be52ff");
      c.strokeStyle = line;
      for(let side=0;side<2;side++) {
        c.beginPath();
        for(let j=0;j<=72;j++){
          const u=(side+j/72)*PI;
          const lat=.49*sin(u*2+angle+k)+k*(.7+.6*cos(3*u-phase))+.19*cos(3*u-phase);
          const radius=136+12*sin(angle+3*u)+8*cos(5*u+2*k-phase);
          const a=cos(u)*cos(lat), b=sin(lat), z=sin(u)*cos(lat);
          const scale=radius/(1-.2*z);
          const x=scale*(a*cos(tilt)-b*sin(tilt)), y=scale*(b*cos(tilt)+a*sin(tilt));
          c.lineTo(x,y);
        }
        c.globalAlpha=(side ? .095 : .36)*(1-.85*Math.abs(k));
        c.lineWidth=i%7===0 ? 2.5 : 1;
        c.stroke();
      }
    }
    for(let i=0;i<194;i++){
      const t=i*7.52+phase*(.22+i%6*.1);
      const r=185*Math.sqrt((i*131%197)/197);
      c.fillStyle=i%3?"#85dcff":"#bda4ff";
      c.globalAlpha=.47+.37*sin(phase*3+i);
      c.fillRect(r*cos(t),r*sin(t)*cos(phase*.29+i),i%4===0?3:1.6,2);
    }
    c.globalAlpha=1;
    c.globalCompositeOperation="source-over";
    if(performance.now()-start>18 && quality>12) quality-=2;
  }
  let frame;
  const update = () => draw(performance.now());
  new IntersectionObserver(([entry]) => {
    visible = entry.isIntersecting;
    update();
  }).observe(canvas);
  new MutationObserver(update).observe(document.body,{attributes:true});
  document.addEventListener("visibilitychange",update);
  update();
}
animate();
start();

