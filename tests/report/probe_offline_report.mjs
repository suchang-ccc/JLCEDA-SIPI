#!/usr/bin/env node
// Exercise the public synthetic H01 reports in an offline headless browser.

import { spawn } from "node:child_process";
import { createHash } from "node:crypto";
import { mkdir, mkdtemp, readFile, rm, stat, writeFile } from "node:fs/promises";
import { tmpdir } from "node:os";
import path from "node:path";
import { pathToFileURL } from "node:url";
import { parseArgs } from "node:util";


const REQUIRED_NODE_MAJOR = 24;
const VIEWPORT = { width: 1280, height: 720, deviceScaleFactor: 1 };
const ORANGE = "rgb(255, 180, 88)";
const P_COLOR = "rgb(113, 221, 219)";
const N_COLOR = "rgb(195, 178, 255)";
const INJECTED_SCRIPT = "<script>alert(1)</script>";
const INJECTED_IMAGE = '<img src="https://example.invalid/not-a-resource">';
const REQUIRED_NORMAL_TEXT = [
  "120.0 Ω",
  "run.json#/worst_point/impedance_ohm",
  "snapshot.json#/segments/1/p",
  "sections.json#/values/delay_s_per_m",
  "response.json#/frequency/sdd11/0",
  "[0.0, 0.0]",
  "回损无限",
  "未代成有限 dB",
  "闭眼（宽度为零）",
  "response.json#/eye/width_s",
  "response.json#/tdr/windows/0",
  "0.4000000000000001",
];
const REQUIRED_FAILURE_TEXT = [
  "FAILED",
  "证据不足",
  "MISSING_DK",
  "/stack/er",
  "补充带来源",
  "NOT_CONVERGED",
  "未发布最终截面值",
  "BUDGET_EXHAUSTED",
  "不复用旧曲线",
];


function requireNodeVersion() {
  const major = Number.parseInt(process.versions.node.split(".")[0], 10);
  if (major !== REQUIRED_NODE_MAJOR) {
    throw new Error(`Node ${REQUIRED_NODE_MAJOR}.x is required; found ${process.versions.node}`);
  }
}


function options() {
  const parsed = parseArgs({
    options: {
      normal: { type: "string" },
      failed: { type: "string" },
      out: { type: "string" },
      browser: { type: "string" },
      timeout: { type: "string", default: "15000" },
    },
    strict: true,
    allowPositionals: false,
  });
  for (const name of ["normal", "failed", "out"]) {
    if (!parsed.values[name]) throw new Error(`--${name} is required`);
  }
  const timeout = Number.parseInt(parsed.values.timeout, 10);
  if (!Number.isSafeInteger(timeout) || timeout < 1000 || timeout > 120000) {
    throw new Error("--timeout must be an integer from 1000 to 120000");
  }
  return { ...parsed.values, timeout };
}


async function isFile(file) {
  try {
    return (await stat(file)).isFile();
  } catch {
    return false;
  }
}


async function browserExecutable(requested) {
  const candidates = [];
  if (requested) candidates.push(requested);
  if (process.env.H01_BROWSER) candidates.push(process.env.H01_BROWSER);
  if (process.platform === "win32") {
    for (const root of [process.env["PROGRAMFILES(X86)"], process.env.PROGRAMFILES, process.env.LOCALAPPDATA]) {
      if (!root) continue;
      candidates.push(path.join(root, "Microsoft", "Edge", "Application", "msedge.exe"));
      candidates.push(path.join(root, "Google", "Chrome", "Application", "chrome.exe"));
    }
  } else if (process.platform === "darwin") {
    candidates.push("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome");
    candidates.push("/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge");
  } else {
    for (const name of ["chromium", "chromium-browser", "google-chrome", "microsoft-edge"]) {
      for (const directory of (process.env.PATH ?? "").split(path.delimiter)) {
        if (directory) candidates.push(path.join(directory, name));
      }
    }
  }
  for (const candidate of candidates) {
    if (await isFile(candidate)) return candidate;
  }
  throw new Error(requested ? "The requested browser executable is not a file" : "No Chromium/Edge executable found");
}


const sleep = (milliseconds) => new Promise((resolve) => setTimeout(resolve, milliseconds));
const sha256 = (bytes) => createHash("sha256").update(bytes).digest("hex");


class Cdp {
  constructor(url) {
    this.socket = new WebSocket(url);
    this.nextId = 1;
    this.pending = new Map();
    this.listeners = new Map();
    this.closed = false;
    this.socket.addEventListener("message", (event) => {
      const message = JSON.parse(typeof event.data === "string" ? event.data : Buffer.from(event.data).toString("utf8"));
      if ("id" in message) {
        const pending = this.pending.get(message.id);
        if (!pending) return;
        clearTimeout(pending.timer);
        this.pending.delete(message.id);
        if (message.error) pending.reject(new Error(`${pending.method}: ${message.error.message}`));
        else pending.resolve(message.result ?? {});
        return;
      }
      for (const listener of this.listeners.get(message.method) ?? []) listener(message.params ?? {});
    });
    this.socket.addEventListener("close", () => {
      this.closed = true;
      for (const pending of this.pending.values()) {
        clearTimeout(pending.timer);
        pending.reject(new Error(`${pending.method}: browser connection closed`));
      }
      this.pending.clear();
    });
  }

  async open(timeout) {
    if (this.socket.readyState === WebSocket.OPEN) return;
    await new Promise((resolve, reject) => {
      const timer = setTimeout(() => reject(new Error("Timed out opening the browser connection")), timeout);
      this.socket.addEventListener("open", () => {
        clearTimeout(timer);
        resolve();
      }, { once: true });
      this.socket.addEventListener("error", () => {
        clearTimeout(timer);
        reject(new Error("Could not open the browser connection"));
      }, { once: true });
    });
  }

  send(method, params = {}, timeout = 15000) {
    if (this.closed) return Promise.reject(new Error(`${method}: browser connection closed`));
    const id = this.nextId++;
    return new Promise((resolve, reject) => {
      const timer = setTimeout(() => {
        this.pending.delete(id);
        reject(new Error(`${method}: timed out`));
      }, timeout);
      this.pending.set(id, { method, resolve, reject, timer });
      this.socket.send(JSON.stringify({ id, method, params }));
    });
  }

  on(method, listener) {
    const listeners = this.listeners.get(method) ?? [];
    listeners.push(listener);
    this.listeners.set(method, listeners);
  }

  event(method, timeout) {
    return new Promise((resolve, reject) => {
      const listeners = this.listeners.get(method) ?? [];
      const timer = setTimeout(() => {
        const remaining = (this.listeners.get(method) ?? []).filter((item) => item !== listener);
        this.listeners.set(method, remaining);
        reject(new Error(`Timed out waiting for ${method}`));
      }, timeout);
      const listener = (params) => {
        clearTimeout(timer);
        this.listeners.set(method, (this.listeners.get(method) ?? []).filter((item) => item !== listener));
        resolve(params);
      };
      listeners.push(listener);
      this.listeners.set(method, listeners);
    });
  }

  close() {
    if (this.socket.readyState === WebSocket.OPEN || this.socket.readyState === WebSocket.CONNECTING) {
      this.socket.close();
    }
  }
}


async function launchBrowser(executable, timeout) {
  const profile = await mkdtemp(path.join(tmpdir(), "jlcsipi-h01-browser-"));
  const stderr = [];
  const child = spawn(executable, [
    "--headless=new",
    "--remote-debugging-port=0",
    `--user-data-dir=${profile}`,
    "--no-first-run",
    "--no-default-browser-check",
    "--disable-background-networking",
    "--disable-component-update",
    "--disable-domain-reliability",
    "--disable-sync",
    "--disable-extensions",
    "--metrics-recording-only",
    "--no-pings",
    "--host-resolver-rules=MAP * ~NOTFOUND",
    "--force-device-scale-factor=1",
    `--window-size=${VIEWPORT.width},${VIEWPORT.height}`,
    "about:blank",
  ], { stdio: ["ignore", "ignore", "pipe"], windowsHide: true });
  child.stderr.on("data", (chunk) => {
    stderr.push(chunk.toString("utf8"));
    if (stderr.join("").length > 8192) stderr.splice(0, stderr.length - 2);
  });
  const portFile = path.join(profile, "DevToolsActivePort");
  const deadline = Date.now() + timeout;
  let target;
  while (Date.now() < deadline) {
    if (child.exitCode !== null) throw new Error("Browser exited before its debugging endpoint became ready");
    try {
      const lines = (await readFile(portFile, "utf8")).trim().split(/\r?\n/);
      const port = Number.parseInt(lines[0], 10);
      if (Number.isSafeInteger(port) && port > 0) {
        const response = await fetch(`http://127.0.0.1:${port}/json/list`);
        if (response.ok) {
          const pages = await response.json();
          target = pages.find((page) => page.type === "page" && page.webSocketDebuggerUrl);
          if (target) break;
        }
      }
    } catch {
      // The profile marker and local debugging endpoint are created asynchronously.
    }
    await sleep(100);
  }
  if (!target) {
    child.kill();
    await rm(profile, { recursive: true, force: true, maxRetries: 3, retryDelay: 100 });
    const tail = stderr.join("").trim().split(/\r?\n/).slice(-2).join(" | ");
    throw new Error(`Browser debugging endpoint did not become ready${tail ? `: ${tail}` : ""}`);
  }
  return { child, profile, webSocketDebuggerUrl: target.webSocketDebuggerUrl };
}


async function closeBrowser(browser, cdp) {
  if (cdp) {
    await cdp.send("Browser.close", {}, 2000).catch(() => {});
    cdp.close();
  }
  await Promise.race([
    new Promise((resolve) => browser.child.once("exit", resolve)),
    sleep(3000),
  ]);
  if (browser.child.exitCode === null) browser.child.kill();
  await rm(browser.profile, { recursive: true, force: true, maxRetries: 5, retryDelay: 100 });
}


async function evaluate(cdp, expression) {
  const response = await cdp.send("Runtime.evaluate", {
    expression,
    returnByValue: true,
    awaitPromise: true,
  });
  if (response.exceptionDetails) {
    throw new Error(`Page evaluation failed: ${response.exceptionDetails.text}`);
  }
  return response.result.value;
}


function assertion(items, caseName, name, passed, detail = undefined) {
  const item = { case: caseName, name, passed: Boolean(passed) };
  if (detail !== undefined) item.detail = detail;
  items.push(item);
}


async function capture(cdp, output, name, { fullPage = true } = {}) {
  const response = await cdp.send("Page.captureScreenshot", {
    format: "png",
    fromSurface: true,
    captureBeyondViewport: fullPage,
  });
  const bytes = Buffer.from(response.data, "base64");
  if (bytes.length < 8 || !bytes.subarray(0, 8).equals(Buffer.from([137, 80, 78, 71, 13, 10, 26, 10]))) {
    throw new Error(`Screenshot ${name} is not a PNG`);
  }
  await writeFile(path.join(output, name), bytes, { flag: "wx" });
  return {
    name,
    mode: fullPage ? "full_page" : "viewport",
    sha256: sha256(bytes),
    bytes: bytes.length,
  };
}


async function loadReport(cdp, source, state, timeout) {
  const target = pathToFileURL(source).href;
  state.requests = [];
  state.dialogs = [];
  state.exceptions = [];
  const loaded = cdp.event("Page.loadEventFired", timeout);
  const navigation = await cdp.send("Page.navigate", { url: target }, timeout);
  if (navigation.errorText) throw new Error(`Could not load synthetic report: ${navigation.errorText}`);
  await loaded;
  await sleep(100);
  return target;
}


async function clickLink(cdp, href) {
  const expression = `(() => {
    const links = [...document.querySelectorAll("#layout a[href]")]
      .filter((link) => link.getAttribute("href") === ${JSON.stringify(href)});
    if (!links.length) return { found: 0 };
    const link = links[0];
    link.scrollIntoView({ block: "center", inline: "center" });
    for (const rect of link.getClientRects()) {
      const x = rect.left + rect.width / 2;
      const y = rect.top + rect.height / 2;
      if (x < 0 || y < 0 || x >= innerWidth || y >= innerHeight) continue;
      const hit = document.elementFromPoint(x, y);
      if (hit === link || link.contains(hit)) return { found: links.length, x, y };
    }
    return { found: links.length, x: NaN, y: NaN };
  })()`;
  const point = await evaluate(cdp, expression);
  if (!point.found || !Number.isFinite(point.x) || !Number.isFinite(point.y)) {
    throw new Error(`Could not locate link ${href}`);
  }
  await cdp.send("Input.dispatchMouseEvent", { type: "mouseMoved", x: point.x, y: point.y });
  await cdp.send("Input.dispatchMouseEvent", {
    type: "mousePressed", x: point.x, y: point.y, button: "left", clickCount: 1,
  });
  await cdp.send("Input.dispatchMouseEvent", {
    type: "mouseReleased", x: point.x, y: point.y, button: "left", clickCount: 1,
  });
  const deadline = Date.now() + 3000;
  while (Date.now() < deadline) {
    if (await evaluate(cdp, "location.hash") === href) return;
    await sleep(25);
  }
  throw new Error(`Clicking ${href} did not select its fragment`);
}


async function traceState(cdp, identifier) {
  return evaluate(cdp, `(() => {
    const group = document.getElementById(${JSON.stringify(identifier)});
    const line = group && group.querySelector("line");
    if (!line) return null;
    const style = getComputedStyle(line);
    return {
      target: group.matches(":target"),
      stroke: style.stroke,
      strokeWidth: style.strokeWidth,
    };
  })()`);
}


async function showBoard(cdp) {
  await evaluate(cdp, 'document.getElementById("segment-1").scrollIntoView({ block: "center" })');
  await sleep(75);
}


async function documentAudit(cdp) {
  return evaluate(cdp, `(() => {
    const handlers = [...document.querySelectorAll("*")].flatMap((element) =>
      [...element.attributes].map((attribute) => attribute.name).filter((name) => name.startsWith("on")));
    return {
      csp: document.querySelector('meta[http-equiv="Content-Security-Policy"]')?.content ?? "",
      scripts: document.querySelectorAll("script").length,
      images: document.querySelectorAll("img").length,
      frames: document.querySelectorAll("iframe,object,embed,link").length,
      externalSourceAttributes: [...document.querySelectorAll("[src],[srcset],[poster]")].length,
      inlineHandlers: handlers.length,
      externalAnchors: [...document.querySelectorAll("a[href]")]
        .filter((anchor) => !anchor.getAttribute("href").startsWith("#")).length,
      text: document.body.innerText,
      boardCount: document.querySelectorAll("svg.board").length,
      online: navigator.onLine,
      hash: location.hash,
    };
  })()`);
}


async function probeNormal(cdp, source, output, state, timeout, assertions) {
  const target = await loadReport(cdp, source, state, timeout);
  const audit = await documentAudit(cdp);
  const screenshots = [await capture(cdp, output, "normal-full.png")];
  const sourceBytes = await readFile(source);

  assertion(assertions, "normal", "CSP blocks external resources", audit.csp.includes("default-src 'none'"));
  assertion(assertions, "normal", "no executable or embedded resource elements",
    audit.scripts === 0 && audit.images === 0 && audit.frames === 0
      && audit.externalSourceAttributes === 0 && audit.inlineHandlers === 0,
    {
      scripts: audit.scripts, images: audit.images, frames: audit.frames,
      externalSourceAttributes: audit.externalSourceAttributes, inlineHandlers: audit.inlineHandlers,
    });
  assertion(assertions, "normal", "only fragment links", audit.externalAnchors === 0, {
    externalAnchors: audit.externalAnchors,
  });
  assertion(assertions, "normal", "browser is offline", audit.online === false, { online: audit.online });
  assertion(assertions, "normal", "injection text is literal text",
    audit.text.includes(INJECTED_SCRIPT) && audit.text.includes(INJECTED_IMAGE));
  assertion(assertions, "normal", "long Chinese text is present", audit.text.includes("长中文网络名称"));
  const missing = REQUIRED_NORMAL_TEXT.filter((text) => !audit.text.includes(text));
  assertion(assertions, "normal", "numeric evidence and zero/closed states are visible",
    missing.length === 0, { missing });
  assertion(assertions, "normal", "board diagram is present", audit.boardCount === 1, {
    boardCount: audit.boardCount,
  });

  await clickLink(cdp, "#segment-1");
  const segmentP = await traceState(cdp, "trace-1-p");
  const segmentN = await traceState(cdp, "trace-1-n");
  assertion(assertions, "normal", "segment click selects both P and N",
    segmentP?.target === false && segmentN?.target === false
      && segmentP?.stroke === ORANGE && segmentN?.stroke === ORANGE,
    { p: segmentP, n: segmentN });
  await showBoard(cdp);
  screenshots.push(await capture(cdp, output, "normal-segment.png", { fullPage: false }));

  await clickLink(cdp, "#trace-1-p");
  const selectedP = await traceState(cdp, "trace-1-p");
  const unselectedN = await traceState(cdp, "trace-1-n");
  assertion(assertions, "normal", "P click selects only the P trace",
    selectedP?.target === true && unselectedN?.target === false
      && selectedP?.stroke === ORANGE && unselectedN?.stroke === N_COLOR,
    { p: selectedP, n: unselectedN });
  await showBoard(cdp);
  screenshots.push(await capture(cdp, output, "normal-p.png", { fullPage: false }));

  await clickLink(cdp, "#trace-1-n");
  const unselectedP = await traceState(cdp, "trace-1-p");
  const selectedN = await traceState(cdp, "trace-1-n");
  assertion(assertions, "normal", "N click selects only the N trace",
    unselectedP?.target === false && selectedN?.target === true
      && unselectedP?.stroke === P_COLOR && selectedN?.stroke === ORANGE,
    { p: unselectedP, n: selectedN });
  await showBoard(cdp);
  screenshots.push(await capture(cdp, output, "normal-n.png", { fullPage: false }));

  const external = state.requests.filter((request) =>
    request !== target && !request.startsWith("data:") && !request.startsWith("blob:"));
  assertion(assertions, "normal", "no external page requests",
    external.length === 0 && state.requests.includes(target),
    { requestCount: state.requests.length, externalCount: external.length });
  assertion(assertions, "normal", "no script exception or browser dialog",
    state.exceptions.length === 0 && state.dialogs.length === 0,
    { exceptions: state.exceptions.length, dialogs: state.dialogs.length });
  return {
    name: "normal",
    report_sha256: sha256(sourceBytes),
    screenshots,
    network: {
      request_count: state.requests.length,
      external_count: external.length,
      schemes: [...new Set(state.requests.map((request) => new URL(request).protocol))].sort(),
    },
  };
}


async function probeFailure(cdp, source, output, state, timeout, assertions) {
  const target = await loadReport(cdp, source, state, timeout);
  const audit = await documentAudit(cdp);
  const screenshots = [await capture(cdp, output, "failed-full.png")];
  const sourceBytes = await readFile(source);
  const missing = REQUIRED_FAILURE_TEXT.filter((text) => !audit.text.includes(text));
  const external = state.requests.filter((request) =>
    request !== target && !request.startsWith("data:") && !request.startsWith("blob:"));

  assertion(assertions, "failed", "failure state and diagnostics are visible",
    missing.length === 0, { missing });
  assertion(assertions, "failed", "success, curves, and board are not reused",
    !audit.text.includes("建议修改") && !audit.text.includes("120.0 Ω") && audit.boardCount === 0,
    {
      recommendationVisible: audit.text.includes("建议修改"),
      oldValueVisible: audit.text.includes("120.0 Ω"),
      boardCount: audit.boardCount,
    });
  assertion(assertions, "failed", "browser is offline", audit.online === false, { online: audit.online });
  assertion(assertions, "failed", "no external page requests",
    external.length === 0 && state.requests.includes(target),
    { requestCount: state.requests.length, externalCount: external.length });
  assertion(assertions, "failed", "no script exception or browser dialog",
    state.exceptions.length === 0 && state.dialogs.length === 0,
    { exceptions: state.exceptions.length, dialogs: state.dialogs.length });
  return {
    name: "failed",
    report_sha256: sha256(sourceBytes),
    screenshots,
    network: {
      request_count: state.requests.length,
      external_count: external.length,
      schemes: [...new Set(state.requests.map((request) => new URL(request).protocol))].sort(),
    },
  };
}


async function main() {
  requireNodeVersion();
  const settings = options();
  for (const name of ["normal", "failed"]) {
    if (!(await isFile(settings[name]))) throw new Error(`--${name} must name a report file`);
  }
  if (path.resolve(settings.normal) === path.resolve(settings.failed)) {
    throw new Error("--normal and --failed must name different files");
  }
  const executable = await browserExecutable(settings.browser);
  const output = path.resolve(settings.out);
  await mkdir(output, { recursive: false });

  let browser;
  let cdp;
  try {
    browser = await launchBrowser(executable, settings.timeout);
    cdp = new Cdp(browser.webSocketDebuggerUrl);
    await cdp.open(settings.timeout);
    const state = {};
    cdp.on("Network.requestWillBeSent", ({ request }) => state.requests?.push(request.url));
    cdp.on("Page.javascriptDialogOpening", (dialog) => state.dialogs?.push(dialog.type ?? "dialog"));
    cdp.on("Runtime.exceptionThrown", ({ exceptionDetails }) =>
      state.exceptions?.push(exceptionDetails.text ?? "exception"));

    await cdp.send("Page.enable");
    await cdp.send("Runtime.enable");
    await cdp.send("Network.enable");
    await cdp.send("Network.emulateNetworkConditions", {
      offline: true,
      latency: 0,
      downloadThroughput: 0,
      uploadThroughput: 0,
      connectionType: "none",
    });
    await cdp.send("Emulation.setDeviceMetricsOverride", {
      width: VIEWPORT.width,
      height: VIEWPORT.height,
      deviceScaleFactor: VIEWPORT.deviceScaleFactor,
      mobile: false,
      screenWidth: VIEWPORT.width,
      screenHeight: VIEWPORT.height,
    });

    const assertions = [];
    const cases = [];
    cases.push(await probeNormal(
      cdp, path.resolve(settings.normal), output, state, settings.timeout, assertions,
    ));
    cases.push(await probeFailure(
      cdp, path.resolve(settings.failed), output, state, settings.timeout, assertions,
    ));
    const browserInfo = await cdp.send("Browser.getVersion");
    const evidence = {
      version: 1,
      node: process.versions.node,
      browser: {
        product: browserInfo.product,
        protocol_version: browserInfo.protocolVersion,
      },
      viewport: VIEWPORT,
      offline: true,
      passed: assertions.every((item) => item.passed),
      cases,
      assertions,
    };
    await writeFile(path.join(output, "probe.json"), `${JSON.stringify(evidence, null, 2)}\n`, {
      encoding: "utf8",
      flag: "wx",
    });
    if (!evidence.passed) {
      const failed = assertions.filter((item) => !item.passed).map((item) => `${item.case}:${item.name}`);
      throw new Error(`Browser assertions failed: ${failed.join(", ")}`);
    }
    process.stdout.write(
      `H01 browser probe passed with Node ${process.versions.node}; ${assertions.length} assertions, `
      + `${cases.reduce((count, item) => count + item.screenshots.length, 0)} screenshots.\n`,
    );
  } finally {
    if (browser) await closeBrowser(browser, cdp);
  }
}


main().catch((error) => {
  process.stderr.write(`${error.message}\n`);
  process.exitCode = 1;
});
