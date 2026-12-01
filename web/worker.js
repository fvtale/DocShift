// The Web Worker that runs DocShift's Python for the page.
//
// Pyodide lives here rather than on the page's own thread: a conversion is
// seconds of solid computation, and on the page's thread it would freeze
// scrolling, clicks and the progress line until it finished -- the same
// reason the desktop app converts on a worker thread.
//
// Every message from the page carries an id and gets exactly one reply with
// the same id, so the page can await a call. Status lines are the exception:
// they arrive whenever there is something to say, with no id.
//
//   in   {id, type: "warm" | "convert" | "open" | "page" | "sign", ...}
//   out  {id, ok: true, ...} | {id, ok: false, message, restart?}
//   out  {type: "status", text}

import { PYODIDE_URL, startEngine } from "./engine.js";

let starting = null;

function engine() {
  starting ??= (async () => {
    const { loadPyodide } = await import(`${PYODIDE_URL}pyodide.mjs`);
    return startEngine({
      loadPyodide,
      pyodideOptions: { indexURL: PYODIDE_URL },
      readAsset: async (path) => {
        const response = await fetch(new URL(path, import.meta.url));
        if (!response.ok) throw new Error(`${path}: HTTP ${response.status}`);
        return new Uint8Array(await response.arrayBuffer());
      },
      onStatus: (text) => postMessage({ type: "status", text }),
    });
  })();
  return starting;
}

// What each job does, and which of its reply's fields can be handed over
// rather than copied.
const JOBS = {
  warm: () => ({}),
  convert: (ready, { name, bytes }) =>
    ready.convert(name, bytes, (text) => postMessage({ type: "status", text })),
  open: (ready, { name, bytes }) => ready.open(name, bytes),
  page: (ready, { index, dpi }) => ready.page(index, dpi),
  sign: (ready, { signature, placements }) => ready.sign(signature, placements),
};

self.onmessage = async ({ data }) => {
  const { id, type } = data;
  const job = JOBS[type];
  if (!job) {
    postMessage({ id, ok: false, message: `The worker was asked for "${type}", which it has no idea about.` });
    return;
  }

  let ready;
  try {
    ready = await engine();
  } catch (error) {
    postMessage({
      id,
      ok: false,
      failedToStart: true,
      message: String(error?.message ?? error),
    });
    return;
  }

  try {
    const reply = { id, ok: true, ...job(ready, data) };
    // Hand the bytes over rather than copying them: a signed PDF can be large,
    // and a copy would mean two of it in the tab at once.
    const transfer = [reply.data, reply.png].filter(Boolean).map((bytes) => bytes.buffer);
    postMessage(reply, transfer);
  } catch (error) {
    // A bug in DocShift, or the tab running out of memory on a huge file --
    // not a bad file, which comes back from Python as ok: false. Python may be
    // left in a broken state, so the page starts a fresh engine next time.
    postMessage({
      id,
      ok: false,
      restart: true,
      message: `Something went wrong inside DocShift: ${error?.message ?? error}`,
    });
  }
};
