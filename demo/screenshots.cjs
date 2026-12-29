#!/usr/bin/env node
// Capture README screenshots from an isolated demo server. Requires Node 22+, Chromium and Python 3.
// Usage: node demo/screenshots.cjs [--out docs/screenshots]
// Optional: CHROMIUM=/path/to/chromium. Create the contact sheet with demo/contact_sheet.py.
const { spawn } = require("child_process");
const fs = require("fs");
const os = require("os");
const path = require("path");
const net = require("net");

const root = path.resolve(__dirname, "..");
const outArg = process.argv.indexOf("--out");
const out = path.resolve(outArg > 0 ? process.argv[outArg + 1] : path.join(root, "docs", "screenshots"));
const tmp = fs.mkdtempSync(path.join(os.tmpdir(), "rl-companion-shots-"));
const sleep = ms => new Promise(r => setTimeout(r, ms));
const children = [];
let ws;

function freePort() {
  return new Promise((resolve, reject) => {
    const s = net.createServer();
    s.on("error", reject);
    s.listen(0, "127.0.0.1", () => {
      const p = s.address().port;
      s.close(() => resolve(p));
    });
  });
}
function browserPath() {
  if (process.env.CHROMIUM) return process.env.CHROMIUM;
  for (const name of ["chromium", "chromium-browser", "google-chrome", "google-chrome-stable"]) {
    for (const dir of (process.env.PATH || "").split(path.delimiter)) {
      const p = path.join(dir, name);
      try { fs.accessSync(p, fs.constants.X_OK); return p; } catch (_) {}
    }
  }
  throw new Error("Chromium not found; set CHROMIUM to its executable path");
}
async function until(fn, label) {
  let last;
  for (let i = 0; i < 100; i++) {
    try { const v = await fn(); if (v) return v; } catch (e) { last = e; }
    await sleep(100);
  }
  throw new Error("Timed out waiting for " + label + (last ? ": " + last.message : ""));
}

(async () => {
  fs.mkdirSync(out, { recursive: true });
  const port = await freePort();
  const base = "http://127.0.0.1:" + port;
  const server = spawn(process.env.PYTHON || "python3", [path.join(__dirname, "serve_demo.py"), "--port", String(port)], { stdio: ["ignore", "ignore", "inherit"] });
  children.push(server);
  await until(async () => (await fetch(base + "/version")).ok, "demo server");

  const profile = path.join(tmp, "browser");
  const args = ["--headless=new", "--use-angle=swiftshader",
    "--enable-unsafe-swiftshader", "--enable-webgl", "--ignore-gpu-blocklist",
    "--hide-scrollbars", "--mute-audio", "--no-first-run", "--no-default-browser-check",
    "--disable-background-networking", "--window-size=1024,600",
    "--user-data-dir=" + profile, "--remote-debugging-port=0", "about:blank"];
  const browser = spawn(browserPath(), args, { stdio: ["ignore", "ignore", "pipe"] });
  children.push(browser);
  let browserLog = "";
  browser.stderr.on("data", d => { browserLog = (browserLog + d).slice(-4000); });
  const debugPort = await until(() => fs.readFileSync(path.join(profile, "DevToolsActivePort"), "utf8").split("\n")[0], "browser")
    .catch(e => { throw new Error(e.message + "\n" + browserLog); });
  const targets = await (await fetch("http://127.0.0.1:" + debugPort + "/json")).json();
  ws = new WebSocket(targets.find(t => t.type === "page").webSocketDebuggerUrl);
  await new Promise((resolve, reject) => { ws.onopen = resolve; ws.onerror = reject; });

  let id = 0;
  const pending = new Map();
  const errors = [];
  function send(method, params = {}) {
    return new Promise((resolve, reject) => {
      const i = ++id;
      pending.set(i, { resolve, reject });
      ws.send(JSON.stringify({ id: i, method, params }));
    });
  }
  ws.onmessage = m => {
    const d = JSON.parse(m.data);
    if (d.id && pending.has(d.id)) {
      const p = pending.get(d.id);
      pending.delete(d.id);
      if (d.error) p.reject(new Error(JSON.stringify(d.error))); else p.resolve(d.result);
    } else if (d.method === "Runtime.exceptionThrown") {
      errors.push(d.params.exceptionDetails.exception?.description || d.params.exceptionDetails.text);
    } else if (d.method === "Fetch.requestPaused") {
      const url = d.params.request.url;
      if (url.startsWith(base + "/") || url.startsWith("data:") || url.startsWith("blob:")) {
        if (d.params.resourceType === "Document" && url.startsWith(base + "/kiosk")) {
          (async () => {
            // Expose demo controls only inside this capture browser; kiosk.html is unchanged.
            let html = await (await fetch(url)).text();
            const end = html.lastIndexOf("})();", html.lastIndexOf("<\/script>"));
            html = html.slice(0, end) +
              "window.__demoCapture = { close: () => { clearTimeout(retry); if (es) es.close(); }, viewer: () => rp3dViewer, announce: () => annOverlay(annLabels.flawless_victory) };\n" +
              html.slice(end);
            await send("Fetch.fulfillRequest", {
              requestId: d.params.requestId, responseCode: 200,
              responseHeaders: [{ name: "Content-Type", value: "text/html; charset=utf-8" }],
              body: Buffer.from(html).toString("base64")
            });
          })().catch(e => errors.push(String(e)));
        } else {
          send("Fetch.continueRequest", { requestId: d.params.requestId }).catch(() => {});
        }
      } else {
        errors.push("Blocked external request: " + url);
        send("Fetch.failRequest", { requestId: d.params.requestId, errorReason: "BlockedByClient" }).catch(() => {});
      }
    } else if (d.method === "Network.responseReceived") {
      const r = d.params.response;
      if (r.status >= 400 && !r.url.endsWith("/favicon.ico")) errors.push("HTTP " + r.status + " " + r.url);
    }
  };
  async function ev(expression) {
    const r = await send("Runtime.evaluate", { expression, returnByValue: true, awaitPromise: true });
    if (r.exceptionDetails) throw new Error(r.exceptionDetails.exception?.description || r.exceptionDetails.text);
    return r.result.value;
  }
  await send("Page.enable");
  await send("Runtime.enable");
  await send("Network.enable");
  await send("Fetch.enable", { patterns: [{ urlPattern: "*" }] });
  await send("Emulation.setDeviceMetricsOverride", { width: 1024, height: 600, deviceScaleFactor: 1, mobile: false });

  const shots = [
    ["live", "live", true],
    ["overview", "overview", false],
    ["session", "session", false],
    ["last", "last", false],
    ["replay", "replay", false],
    ["replay3d", "replay3d", false],
    ["opps", "opps", false],
    ["playstyle", "playstyle", false],
    ["announcer", "live", true]
  ];
  for (const [name, view, live] of shots) {
    await ev("window.__demoCapture && window.__demoCapture.close()").catch(() => {});
    await send("Page.navigate", { url: "about:blank" });
    await sleep(100);
    await send("Page.navigate", { url: base + "/kiosk?nocursor=1&view=" + view + (name === "announcer" ? "&demo_victory=1" : live ? "&demo_live=1" : "") });
    await until(() => ev("document.readyState === 'complete' && location.pathname === '/kiosk' && !!document.querySelector('.view.on') && document.body.innerText.length > 100"), name);
    await sleep(1200);
    if (name === "replay3d") {
      await until(() => ev("!!window.__demoCapture && !!window.__demoCapture.viewer()?.data"), "3D replay").catch(e => {
        throw new Error(e.message + (errors.length ? "\n" + errors.join("\n") : ""));
      });
      await ev("(" + (() => {
        for (const [id, value] of [["rp3d-trail-mode","both"],["rp3d-trail-sec","15"],["rp3d-heat-mode","all"]]) {
          const el = document.getElementById(id);
          el.value = value;
          el.dispatchEvent(new Event("change", {bubbles:true}));
        }
        const scrub = document.getElementById("rp3d-scrub");
        scrub.value = "340";
        scrub.dispatchEvent(new Event("input", {bubbles:true}));
        const viewer = window.__demoCapture.viewer();
        viewer.resize();
        viewer.camera.position.set(82, 52, 15);
        viewer.controls.target.set(0, 0, 0);
        viewer.controls.update();
      }).toString() + ")()");
      await sleep(1800);
    }
    if (name === "announcer") {
      await ev("(" + (() => {
        window.__demoCapture.announce();
        const el = document.querySelector("#announcer-overlay span");
        for (const a of el.getAnimations()) { a.pause(); a.currentTime = 900; }
      }).toString() + ")()");
      await sleep(200);
    }
    await ev("document.fonts.ready.then(() => new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r))))");
    const shot = await send("Page.captureScreenshot", { format: "png", captureBeyondViewport: false });
    const file = path.join(out, "kiosk-" + name + ".png");
    fs.writeFileSync(file, Buffer.from(shot.data, "base64"));
    console.log(file);
    if (process.env.SHOT_DEBUG) {
      fs.writeFileSync(path.join(out, "kiosk-" + name + ".txt"), await ev("document.body.innerText"));
    }
  }
  if (errors.length) {
    console.error([...new Set(errors)].join("\n"));
    process.exitCode = 1;
  }
})().catch(e => {
  console.error(e);
  process.exitCode = 1;
}).finally(async () => {
  if (ws) ws.close();
  for (const c of children.reverse()) c.kill("SIGTERM");
  await sleep(400);
  for (const c of children) if (c.exitCode === null) c.kill("SIGKILL");
  fs.rmSync(tmp, { recursive: true, force: true });
});
