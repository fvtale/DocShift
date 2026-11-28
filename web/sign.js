// Signing a PDF in the browser: make a signature, put it where it belongs.
//
// Three things happen here. A signature is drawn or typed onto a canvas and
// trimmed to its ink. A page of the PDF is shown as a picture. Boxes are laid
// over that picture and dragged about, and each one is remembered in PDF
// points -- not pixels -- so the preview can be any size on any screen and the
// signature still lands where it looked like it would.
//
// Nothing here knows how to sign anything. It collects placements and hands
// them to the worker, which runs docshift.core.sign.

const $ = (id) => document.getElementById(id);

// A signature's default footprint, in PDF points: about 2.5 by 0.8 inches.
const DEFAULT_WIDTH = 180;
const DEFAULT_HEIGHT = 58;
const MIN_WIDTH = 24;

// The preview is rendered at this many dots per inch and then scaled to fit,
// so it stays sharp on a high-density screen without sending a huge PNG.
const PREVIEW_DPI = 110;

const TYPEFACES = [
  { name: "Flowing", css: '"Segoe Script", "Brush Script MT", "Snell Roundhand", cursive' },
  { name: "Upright", css: '"Palatino Linotype", Palatino, Georgia, serif' },
  { name: "Plain", css: 'system-ui, "Segoe UI", sans-serif' },
];

export function initSigning({ call, onBusy }) {
  const ui = {
    drop: $("sign-drop"),
    file: $("sign-file"),
    signer: $("signer"),
    picked: $("sign-picked"),
    pad: $("pad"),
    padHint: $("pad-hint"),
    draw: $("pen-draw"),
    type: $("pen-type"),
    typed: $("typed"),
    typeface: $("typeface"),
    clear: $("pad-clear"),
    sheet: $("sheet"),
    image: $("sheet-image"),
    boxes: $("sheet-boxes"),
    pageLabel: $("page-label"),
    previous: $("page-previous"),
    next: $("page-next"),
    placed: $("placed-count"),
    apply: $("apply-signature"),
    status: $("sign-status"),
    outcome: $("sign-outcome"),
    download: $("sign-download"),
    notes: $("sign-notes"),
    error: $("sign-error"),
  };
  if (!ui.drop) return;

  const pad = createPad(ui, () => refreshBoxes());
  const pages = new Map(); // page index -> rendered PNG as a data URL
  let document_ = null; // {name, pages, sizes}
  let current = 0;
  let placements = []; // {id, page, x, y, width, height} in PDF points
  let nextId = 1;
  let busy = false;
  let downloadUrl = null;

  /* ---------- the PDF ---------- */

  async function choose(file) {
    if (!file) return;
    if (busy) {
      // Dropping it silently is how a file disappears with no explanation --
      // and the window where that happens is the first one, while 38 MB of
      // engine is still arriving. The status line is no good for saying so:
      // the engine's own progress overwrites it a moment later.
      ui.outcome.hidden = false;
      ui.notes.textContent =
        `Still busy with the last file, so ${file.name} was not opened. ` +
        `Choose it again once this one has finished.`;
      ui.notes.hidden = false;
      return;
    }
    clearOutcome();
    placements = [];
    announce(); // or the last document's count, and its live Sign button, linger
    pages.clear();
    document_ = null;
    ui.signer.hidden = true;
    ui.picked.textContent = `${file.name} · ${size(file.size)}`;
    ui.picked.hidden = false;

    const head = new Uint8Array(await file.slice(0, 1024).arrayBuffer());
    if (!new TextDecoder("latin1").decode(head).includes("%PDF-")) {
      // Said here rather than after 38 MB of engine downloads for nothing.
      fail(`${file.name} is not a PDF. Only PDFs can be signed — convert it first.`);
      return;
    }

    setBusy(true, "Opening the PDF…");
    const bytes = new Uint8Array(await file.arrayBuffer());
    const opened = await call("open", { name: file.name, bytes }, [bytes.buffer]);
    setBusy(false);
    if (!opened.ok) {
      fail(opened.message);
      return;
    }

    document_ = opened;
    current = 0;
    ui.signer.hidden = false;
    await showPage(0);
    say("Draw or type your signature, then click the page to place it.");
  }

  async function showPage(index) {
    if (!document_) return;
    current = Math.max(0, Math.min(index, document_.pages - 1));
    ui.pageLabel.textContent = `Page ${current + 1} of ${document_.pages}`;
    ui.previous.disabled = current === 0;
    ui.next.disabled = current === document_.pages - 1;

    if (!pages.has(current)) {
      setBusy(true, `Drawing page ${current + 1}…`);
      const rendered = await call("page", { index: current, dpi: PREVIEW_DPI });
      setBusy(false);
      if (!rendered.ok) {
        fail(rendered.message);
        return;
      }
      pages.set(current, URL.createObjectURL(new Blob([rendered.png], { type: "image/png" })));
    }
    ui.image.src = pages.get(current);
    // The page's own shape, so the sheet reserves the right space before the
    // picture arrives and the boxes never jump.
    const [width, height] = document_.sizes[current];
    ui.sheet.style.aspectRatio = `${width} / ${height}`;
    refreshBoxes();
  }

  /* ---------- placing ---------- */

  function scale() {
    // Displayed pixels per PDF point.
    const [width] = document_.sizes[current];
    return (ui.image.clientWidth || ui.sheet.clientWidth) / width;
  }

  function place(atX, atY) {
    if (!pad.hasInk()) {
      say("Draw or type your signature first.");
      pad.flash();
      return;
    }
    const [pageWidth, pageHeight] = document_.sizes[current];
    const ratio = pad.ratio();
    const width = Math.min(DEFAULT_WIDTH, pageWidth * 0.6);
    const height = width / ratio;
    const placement = {
      id: nextId++,
      page: current,
      x: clamp(atX - width / 2, 0, pageWidth - width),
      y: clamp(atY - height / 2, 0, pageHeight - height),
      width,
      height,
    };
    placements.push(placement);
    refreshBoxes(placement.id);
    announce();
  }

  function refreshBoxes(focusId = null) {
    ui.boxes.textContent = "";
    if (!document_) return;
    const px = scale();
    const ink = pad.url();

    for (const placement of placements.filter((p) => p.page === current)) {
      const box = document.createElement("div");
      box.className = "placement";
      box.tabIndex = 0;
      box.setAttribute("role", "group");
      box.setAttribute("aria-label", `Signature on page ${placement.page + 1}. Arrow keys move it, Delete removes it.`);
      box.style.left = `${placement.x * px}px`;
      box.style.top = `${placement.y * px}px`;
      box.style.width = `${placement.width * px}px`;
      box.style.height = `${placement.height * px}px`;
      if (ink) box.style.backgroundImage = `url("${ink}")`;

      const remove = document.createElement("button");
      remove.type = "button";
      remove.className = "placement-remove";
      remove.title = "Remove this signature";
      remove.setAttribute("aria-label", "Remove this signature");
      remove.textContent = "×";
      remove.addEventListener("pointerdown", (event) => event.stopPropagation());
      remove.addEventListener("click", (event) => {
        event.stopPropagation();
        placements = placements.filter((p) => p.id !== placement.id);
        refreshBoxes();
        announce();
      });

      const handle = document.createElement("div");
      handle.className = "placement-handle";
      handle.title = "Drag to resize";

      box.append(remove, handle);
      ui.boxes.appendChild(box);
      dragging(box, handle, placement);
      if (placement.id === focusId) box.focus({ preventScroll: true });
    }
  }

  function dragging(box, handle, placement) {
    const [pageWidth, pageHeight] = document_.sizes[current];

    const start = (event, mode) => {
      if (busy || event.button > 0) return;
      event.preventDefault();
      event.stopPropagation();
      const px = scale();
      // Where the pointer started, and where the box was when it did.
      const from = {
        pointerX: event.clientX,
        pointerY: event.clientY,
        x: placement.x,
        y: placement.y,
        width: placement.width,
      };
      box.setPointerCapture(event.pointerId);

      const move = (moved) => {
        const dx = (moved.clientX - from.pointerX) / px;
        const dy = (moved.clientY - from.pointerY) / px;
        if (mode === "move") {
          placement.x = clamp(from.x + dx, 0, pageWidth - placement.width);
          placement.y = clamp(from.y + dy, 0, pageHeight - placement.height);
        } else {
          // Resizing keeps the signature's own proportions: stretched ink
          // reads as a forgery even when it is not.
          const width = clamp(from.width + dx, MIN_WIDTH, pageWidth - placement.x);
          placement.width = width;
          placement.height = width / pad.ratio();
          if (placement.y + placement.height > pageHeight) {
            placement.height = pageHeight - placement.y;
            placement.width = placement.height * pad.ratio();
          }
        }
        box.style.left = `${placement.x * px}px`;
        box.style.top = `${placement.y * px}px`;
        box.style.width = `${placement.width * px}px`;
        box.style.height = `${placement.height * px}px`;
      };

      const stop = () => {
        box.removeEventListener("pointermove", move);
        box.removeEventListener("pointerup", stop);
        box.removeEventListener("pointercancel", stop);
      };
      box.addEventListener("pointermove", move);
      box.addEventListener("pointerup", stop);
      box.addEventListener("pointercancel", stop);
    };

    box.addEventListener("pointerdown", (event) => start(event, "move"));
    handle.addEventListener("pointerdown", (event) => start(event, "resize"));
    box.addEventListener("keydown", (event) => {
      const step = event.shiftKey ? 10 : 2;
      const moves = {
        ArrowLeft: [-step, 0],
        ArrowRight: [step, 0],
        ArrowUp: [0, -step],
        ArrowDown: [0, step],
      };
      if (moves[event.key]) {
        event.preventDefault();
        const [dx, dy] = moves[event.key];
        placement.x = clamp(placement.x + dx, 0, pageWidth - placement.width);
        placement.y = clamp(placement.y + dy, 0, pageHeight - placement.height);
        refreshBoxes(placement.id);
      }
      if (event.key === "Delete" || event.key === "Backspace") {
        event.preventDefault();
        placements = placements.filter((p) => p.id !== placement.id);
        refreshBoxes();
        announce();
      }
    });
  }

  function announce() {
    const count = placements.length;
    ui.placed.textContent = count
      ? `${count} signature${count === 1 ? "" : "s"} placed`
      : "Nothing placed yet";
    ui.apply.disabled = !count || busy;
  }

  /* ---------- signing ---------- */

  async function apply() {
    if (!placements.length || busy) return;
    clearOutcome();
    setBusy(true, "Signing…");
    const signature = await pad.png();
    const result = await call("sign", {
      signature,
      placements: placements.map(({ page, x, y, width, height }) => ({ page, x, y, width, height })),
    });
    setBusy(false);

    if (!result.ok) {
      fail(result.message);
      return;
    }
    downloadUrl = URL.createObjectURL(new Blob([result.data], { type: "application/pdf" }));
    ui.download.href = downloadUrl;
    ui.download.download = result.name;
    ui.download.textContent = `Download ${result.name}`;
    ui.outcome.hidden = false;
    ui.download.hidden = false;
    if (result.notes?.length) {
      ui.notes.textContent = result.notes.join(" ");
      ui.notes.hidden = false;
    }
    say(`Done: ${result.name}.`);
    ui.download.focus();
  }

  /* ---------- odds and ends ---------- */

  function setBusy(on, text) {
    busy = on;
    onBusy(on);
    ui.file.disabled = on;
    ui.drop.classList.toggle("locked", on);
    ui.apply.disabled = on || !placements.length;
    if (text) say(text);
  }

  function clearOutcome() {
    ui.outcome.hidden = true;
    ui.download.hidden = true;
    ui.notes.hidden = true;
    ui.error.hidden = true;
    if (downloadUrl) {
      URL.revokeObjectURL(downloadUrl);
      downloadUrl = null;
    }
  }

  function fail(message) {
    say("That did not work.");
    ui.outcome.hidden = false;
    ui.error.textContent = message;
    ui.error.hidden = false;
  }

  function say(text) {
    ui.status.textContent = text;
  }

  /* ---------- wiring ---------- */

  ui.file.addEventListener("change", () => {
    const file = ui.file.files[0];
    ui.file.value = ""; // so the same file again still counts as a change
    choose(file);
  });
  ui.previous.addEventListener("click", () => showPage(current - 1));
  ui.next.addEventListener("click", () => showPage(current + 1));
  ui.apply.addEventListener("click", apply);

  ui.sheet.addEventListener("pointerdown", (event) => {
    if (busy || !document_ || event.target.closest(".placement")) return;
    const rect = ui.image.getBoundingClientRect();
    const px = scale();
    place((event.clientX - rect.left) / px, (event.clientY - rect.top) / px);
  });

  // The boxes are positioned in pixels, so they have to be redrawn when the
  // page preview changes size underneath them.
  if (window.ResizeObserver) {
    new ResizeObserver(() => refreshBoxes()).observe(ui.sheet);
  }

  announce();
  // say() goes back to the page so engine progress -- loading, drawing --
  // lands on whichever job the reader is actually looking at.
  return { dropFile: choose, say };
}

/* ========================================================================
   The signature pad
   ======================================================================== */

function createPad(ui, onChange) {
  const canvas = ui.pad;
  const context = canvas.getContext("2d", { willReadFrequently: true });
  // Backed at twice the drawn size so the ink is still crisp when it is
  // scaled up to fill a signature box on the page.
  const SCALE = 2;
  canvas.width = canvas.clientWidth * SCALE || 1100;
  canvas.height = canvas.clientHeight * SCALE || 300;

  let mode = "draw";
  let drawing = false;
  let marked = false;
  let cached = null; // {url, ratio, png}

  context.lineCap = "round";
  context.lineJoin = "round";
  context.strokeStyle = "#101014";
  context.lineWidth = 2.6 * SCALE;

  function pointAt(event) {
    const rect = canvas.getBoundingClientRect();
    return {
      x: ((event.clientX - rect.left) / rect.width) * canvas.width,
      y: ((event.clientY - rect.top) / rect.height) * canvas.height,
    };
  }

  function begin(event) {
    if (mode !== "draw") return;
    event.preventDefault();
    drawing = true;
    canvas.setPointerCapture(event.pointerId);
    const { x, y } = pointAt(event);
    context.beginPath();
    context.moveTo(x, y);
    // A dot, so a tap leaves a mark rather than nothing.
    context.lineTo(x + 0.01, y);
    context.stroke();
    changed();
  }

  function extend(event) {
    if (!drawing) return;
    event.preventDefault();
    const { x, y } = pointAt(event);
    context.lineTo(x, y);
    context.stroke();
    changed();
  }

  function end() {
    drawing = false;
  }

  function changed() {
    marked = true;
    cached = null;
    ui.padHint.hidden = true;
    onChange();
  }

  function clear() {
    context.clearRect(0, 0, canvas.width, canvas.height);
    marked = false;
    cached = null;
    ui.padHint.hidden = false;
    onChange();
  }

  function typeOut() {
    const text = ui.typed.value.trim();
    context.clearRect(0, 0, canvas.width, canvas.height);
    if (!text) {
      marked = false;
      cached = null;
      onChange();
      return;
    }
    const face = TYPEFACES[ui.typeface.selectedIndex] ?? TYPEFACES[0];
    let fontSize = canvas.height * 0.52;
    context.fillStyle = "#101014";
    context.textBaseline = "middle";
    context.textAlign = "center";
    // Shrink until it fits: a long name should not run off its own signature.
    for (; fontSize > 10; fontSize -= 2) {
      context.font = `${fontSize}px ${face.css}`;
      if (context.measureText(text).width < canvas.width * 0.9) break;
    }
    context.fillText(text, canvas.width / 2, canvas.height / 2);
    marked = true;
    cached = null;
    ui.padHint.hidden = true;
    onChange();
  }

  // The ink, cropped to itself: the pad is mostly empty space, and a signature
  // box holding all that padding would show a tiny signature adrift in it.
  function trimmed() {
    if (cached) return cached;
    const { data, width, height } = context.getImageData(0, 0, canvas.width, canvas.height);
    let left = width;
    let top = height;
    let right = -1;
    let bottom = -1;
    for (let y = 0; y < height; y++) {
      for (let x = 0; x < width; x++) {
        if (data[(y * width + x) * 4 + 3] > 8) {
          if (x < left) left = x;
          if (x > right) right = x;
          if (y < top) top = y;
          if (y > bottom) bottom = y;
        }
      }
    }
    if (right < 0) return null;

    const margin = Math.round(Math.min(width, height) * 0.02);
    left = Math.max(0, left - margin);
    top = Math.max(0, top - margin);
    right = Math.min(width - 1, right + margin);
    bottom = Math.min(height - 1, bottom + margin);

    const cut = document.createElement("canvas");
    cut.width = right - left + 1;
    cut.height = bottom - top + 1;
    cut.getContext("2d").drawImage(canvas, left, top, cut.width, cut.height, 0, 0, cut.width, cut.height);
    cached = { canvas: cut, ratio: cut.width / cut.height, url: cut.toDataURL("image/png") };
    return cached;
  }

  canvas.addEventListener("pointerdown", begin);
  canvas.addEventListener("pointermove", extend);
  canvas.addEventListener("pointerup", end);
  canvas.addEventListener("pointercancel", end);
  canvas.addEventListener("pointerleave", end);

  ui.clear.addEventListener("click", () => {
    if (mode === "type") ui.typed.value = "";
    clear();
  });
  ui.typed.addEventListener("input", typeOut);
  ui.typeface.addEventListener("change", typeOut);

  for (const [button, which] of [[ui.draw, "draw"], [ui.type, "type"]]) {
    button.addEventListener("click", () => {
      mode = which;
      ui.draw.setAttribute("aria-selected", String(which === "draw"));
      ui.type.setAttribute("aria-selected", String(which === "type"));
      ui.typed.closest(".typed-row").hidden = which !== "type";
      canvas.classList.toggle("drawable", which === "draw");
      ui.padHint.textContent =
        which === "draw" ? "Draw your signature here" : "Type your name below";
      clear();
      if (which === "type") {
        typeOut();
        ui.typed.focus();
      }
    });
  }

  for (const face of TYPEFACES) {
    const option = document.createElement("option");
    option.textContent = face.name;
    option.style.fontFamily = face.css;
    ui.typeface.appendChild(option);
  }
  canvas.classList.add("drawable");

  return {
    hasInk: () => marked && Boolean(trimmed()),
    ratio: () => trimmed()?.ratio ?? DEFAULT_WIDTH / DEFAULT_HEIGHT,
    url: () => trimmed()?.url ?? null,
    flash() {
      canvas.classList.remove("wants-ink");
      void canvas.offsetWidth; // restart the animation
      canvas.classList.add("wants-ink");
    },
    async png() {
      const ink = trimmed();
      if (!ink) return new Uint8Array();
      const blob = await new Promise((resolve) => ink.canvas.toBlob(resolve, "image/png"));
      return new Uint8Array(await blob.arrayBuffer());
    },
  };
}

function clamp(value, low, high) {
  return Math.max(low, Math.min(value, Math.max(low, high)));
}

function size(bytes) {
  return bytes < 1024 * 1024
    ? `${Math.max(1, Math.round(bytes / 1024))} KB`
    : `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
}
