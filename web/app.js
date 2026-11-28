// The page's side of DocShift: choosing files, showing progress, handing back
// what came out. All the Python runs in worker.js; this file only talks to it.
//
// Two jobs share one engine and one card: converting, and signing. The engine
// is 38 MB and takes a few seconds to wake, so it is started once, on the
// first file either job is given, and both wait on the same one.

import { initSigning } from "./sign.js";

const TYPES = {
  docx: "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
  pdf: "application/pdf",
};

const $ = (id) => document.getElementById(id);
const ui = {
  tabs: [...document.querySelectorAll("[data-mode]")],
  panels: { convert: $("panel-convert"), sign: $("panel-sign") },
  drop: $("drop"),
  file: $("file"),
  picked: $("picked"),
  status: $("status"),
  convert: $("convert"),
  working: $("working"),
  outcome: $("outcome"),
  done: $("done"),
  download: $("download"),
  gaps: $("gaps"),
  error: $("error"),
};

// What the engine reports while it loads, as the status line says it.
const LOADING = {
  "Starting Python": "Starting the converter…",
  "Downloading the converter": "Downloading the converter (about 38 MB, first time only)…",
  "Loading the conversion engine": "Almost ready…",
};

let worker = null;
let nextId = 1;
const waiting = new Map(); // id -> {resolve}
let onStatus = () => {};

let chosen = null;
let busy = false;
let downloadUrl = null;

/* ---------- talking to the worker ---------- */

function startWorker() {
  if (worker) return worker;
  worker = new Worker(new URL("worker.js", import.meta.url), { type: "module" });
  worker.onmessage = ({ data }) => {
    if (data.type === "status") {
      onStatus(LOADING[data.text] ?? `${data.text}…`);
      return;
    }
    const pending = waiting.get(data.id);
    if (!pending) return;
    waiting.delete(data.id);
    pending.resolve(data);
  };
  worker.onerror = (event) => {
    event.preventDefault();
    const message = event.message || "its script could not be loaded";
    for (const [id, pending] of waiting) {
      waiting.delete(id);
      pending.resolve({ id, ok: false, failedToStart: true, message });
    }
    resetWorker();
  };
  return worker;
}

function resetWorker() {
  worker?.terminate();
  worker = null;
}

/* Sends one job to the worker and waits for its answer. Never rejects: a
   refusal is an answer, and every caller has to show it either way. */
function call(type, payload = {}, transfer = []) {
  const id = nextId++;
  return new Promise((resolve) => {
    waiting.set(id, { resolve });
    try {
      startWorker().postMessage({ id, type, ...payload }, transfer);
    } catch (error) {
      waiting.delete(id);
      resolve({ id, ok: false, message: String(error?.message ?? error) });
    }
  }).then((reply) => {
    // A worker that died or never started leaves Python in no state to trust.
    if (reply.restart || reply.failedToStart) resetWorker();
    if (reply.failedToStart) {
      reply.message =
        `The converter could not load: ${reply.message}. Check your connection and ` +
        `try again, or use DocShift for Windows, which works offline.`;
    }
    return reply;
  });
}

/* ---------- modes ---------- */

function showMode(mode) {
  for (const tab of ui.tabs) {
    const mine = tab.dataset.mode === mode;
    tab.setAttribute("aria-selected", String(mine));
    tab.tabIndex = mine ? 0 : -1;
  }
  for (const [name, panel] of Object.entries(ui.panels)) panel.hidden = name !== mode;
}

for (const tab of ui.tabs) {
  tab.addEventListener("click", () => showMode(tab.dataset.mode));
  tab.addEventListener("keydown", (event) => {
    const order = ui.tabs.map((t) => t.dataset.mode);
    const at = order.indexOf(tab.dataset.mode);
    const to =
      event.key === "ArrowRight" ? (at + 1) % order.length
      : event.key === "ArrowLeft" ? (at - 1 + order.length) % order.length
      : null;
    if (to === null) return;
    event.preventDefault();
    showMode(order[to]);
    ui.tabs[to].focus();
  });
}

/* ---------- converting ---------- */

function say(text) {
  ui.status.textContent = text;
}

function setBusy(on) {
  busy = on;
  ui.working.hidden = !on;
  ui.convert.disabled = on || !chosen;
  ui.file.disabled = on;
  ui.drop.classList.toggle("locked", on);
}

function clearOutcome() {
  ui.outcome.hidden = true;
  ui.done.hidden = true;
  ui.gaps.hidden = true;
  ui.error.hidden = true;
  if (downloadUrl) {
    URL.revokeObjectURL(downloadUrl);
    downloadUrl = null;
  }
}

function showError(text) {
  ui.outcome.hidden = false;
  ui.error.textContent = text;
  ui.error.hidden = false;
}

function size(bytes) {
  return bytes < 1024 * 1024
    ? `${Math.max(1, Math.round(bytes / 1024))} KB`
    : `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
}

// Which way this file would convert, decided the way check_input() decides it
// in docshift/core/convert.py: on the file's first bytes, never on its name.
// Done here so a file that is neither is refused before 38 MB of converter
// downloads on its behalf.
async function sniff(file) {
  const head = new Uint8Array(await file.slice(0, 64 * 1024).arrayBuffer());
  const text = new TextDecoder("latin1").decode(head);
  if (text.slice(0, 1024).includes("%PDF-")) return "Convert to DOCX";
  if (head[0] === 0x50 && head[1] === 0x4b) {
    // Every Office file is a zip, so being one proves nothing. Word keeps its
    // main part near the front, which names a .docx without unzipping it; any
    // other zip still goes to the engine, which says exactly what it is.
    return text.includes("word/document.xml") ? "Convert to PDF" : "Convert";
  }
  return null;
}

async function choose(file) {
  if (!file) return;
  if (busy) {
    // Not the status line: the engine's own progress overwrites it.
    ui.outcome.hidden = false;
    ui.gaps.textContent =
      `Still busy with the last file, so ${file.name} was not opened. ` +
      `Choose it again once this one has finished.`;
    ui.gaps.hidden = false;
    return;
  }
  clearOutcome();
  chosen = null;
  ui.convert.disabled = true;
  ui.picked.textContent = `${file.name} · ${size(file.size)}`;
  ui.picked.hidden = false;

  const label = await sniff(file);
  if (label === null) {
    ui.convert.textContent = "Convert";
    say("That file is neither a PDF nor a Word document.");
    showError(`${file.name} is not a PDF or a Word document.`);
    return;
  }

  chosen = file;
  ui.convert.textContent = label;
  ui.convert.disabled = false;
  // Start the engine loading now, while they reach for the button.
  call("warm").then((reply) => {
    if (!reply.ok && reply.failedToStart) showError(reply.message);
    else if (!busy && chosen) say(`Ready to convert ${chosen.name}.`);
  });
  say("Loading the converter…");
}

async function runConversion() {
  if (!chosen || busy) return;
  clearOutcome();
  setBusy(true);
  onStatus = say;
  const file = chosen;
  say(`Converting ${file.name}…`);

  const bytes = new Uint8Array(await file.arrayBuffer());
  const result = await call("convert", { name: file.name, bytes }, [bytes.buffer]);
  setBusy(false);

  if (!result.ok) {
    say("Conversion failed.");
    showError(result.message);
    return;
  }

  const type = TYPES[result.kind] ?? "application/octet-stream";
  downloadUrl = URL.createObjectURL(new Blob([result.data], { type }));
  ui.download.href = downloadUrl;
  ui.download.download = result.name;
  ui.download.textContent = `Download ${result.name}`;
  ui.outcome.hidden = false;
  ui.done.hidden = false;
  say(`Done: ${result.name}, ${result.pages} page${result.pages === 1 ? "" : "s"}.`);

  // Whatever did not survive the conversion, in the same words the app uses.
  const gaps = [...(result.notes ?? [])];
  if (result.missing_count) {
    const missing = result.missing.charAt(0).toUpperCase() + result.missing.slice(1);
    const verb = result.missing_count === 1 ? "is" : "are";
    gaps.unshift(
      `${missing} could not be converted and ${verb} missing from the ${result.kind.toUpperCase()}.`,
    );
  }
  if (gaps.length) {
    ui.gaps.textContent = gaps.join(" ");
    ui.gaps.hidden = false;
  }
  ui.download.focus();
}

ui.convert.addEventListener("click", runConversion);
ui.file.addEventListener("change", () => {
  const file = ui.file.files[0];
  ui.file.value = ""; // so choosing the same file again still counts as a change
  choose(file);
});

/* ---------- signing ---------- */

const signing = initSigning({
  call,
  onBusy: (on) => {
    busy = on;
    ui.working.hidden = !on;
  },
});

// The engine is shared, so its progress belongs to whichever job is on screen.
onStatus = (text) => (ui.panels.sign.hidden ? say(text) : signing.say(text));

/* ---------- dropping a file anywhere ---------- */

// A file dropped on the page goes to whichever job is on screen, rather than
// the browser navigating away to display it and losing the page.
for (const type of ["dragenter", "dragover"]) {
  window.addEventListener(type, (event) => {
    event.preventDefault();
    if (!busy) document.body.classList.add("dropping");
  });
}
window.addEventListener("dragleave", (event) => {
  if (!event.relatedTarget) document.body.classList.remove("dropping");
});
window.addEventListener("drop", (event) => {
  event.preventDefault();
  document.body.classList.remove("dropping");
  const file = event.dataTransfer?.files?.[0];
  if (!file) return;
  if (ui.panels.sign.hidden) choose(file);
  else signing?.dropFile(file);
});

// Leaving mid-job throws the work away. Ask first, as the desktop app does
// when its window is closed partway through.
window.addEventListener("beforeunload", (event) => {
  if (busy) event.preventDefault();
});

if (typeof WebAssembly !== "object" || typeof Worker !== "function") {
  ui.file.disabled = true;
  ui.drop.classList.add("locked");
  showError(
    "This browser cannot run the converter: it needs WebAssembly and Web Workers, " +
      "which every current browser has.",
  );
}
