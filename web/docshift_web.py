"""DocShift's browser side: conversions and signatures, bytes in and bytes out.

Pyodide runs this in a Web Worker on datarail.org/docshift. It calls the same
engines as the desktop app -- docshift.core, unchanged -- on a file system that
exists only in the browser tab's memory. Nothing is uploaded: there is nowhere
for it to go.

Converting is one shot, bytes in and bytes out. Signing is a conversation --
open the PDF, look at a page, place the signature, sign -- so the file stays
in the tab's memory between calls, under WORK/sign.
"""

from __future__ import annotations

import logging
import re
import shutil
from collections.abc import Callable
from pathlib import Path

from docshift.core.convert import ConversionError, convert, describe_pages
from docshift.core.sign import Placement, page_sizes, render_page, sign

WORK = Path("/tmp/docshift")
CONVERTING = WORK / "converting"
SIGNING = WORK / "signing"

_ANSI = re.compile(r"\x1b\[[0-9;]*m")
_PAGE = re.compile(r"^\((\d+)/(\d+)\) Page \d+$")

# The PDF the signing side currently has open.
_open: dict[str, object] = {}


class _Progress(logging.Handler):
    """Turns pdf2docx's progress log into short lines for the page's status.

    pdf2docx logs its four stages, then one line per page twice: once while
    reading the layout, once while writing the DOCX. The stage tells the two
    apart.
    """

    STAGES = {
        "[1/4]": "Opening the PDF",
        "[2/4]": "Reading the layout",
        "[3/4]": "Reading pages",
        "[4/4]": "Writing the DOCX",
    }

    def __init__(self, report: Callable[[str], None]) -> None:
        super().__init__(logging.INFO)
        self.report = report
        self.writing = False

    def emit(self, record: logging.LogRecord) -> None:
        message = _ANSI.sub("", record.getMessage()).strip()
        for marker, text in self.STAGES.items():
            if message.startswith(marker):
                self.writing = marker == "[4/4]"
                self.report(text)
                return
        page = _PAGE.match(message)
        if page:
            verb = "Writing" if self.writing else "Reading"
            self.report(f"{verb} page {page[1]} of {page[2]}")


def convert_bytes(name: str, data: bytes, report: Callable[[str], None]) -> dict:
    """Convert one file held in memory. Returns what the page needs to show."""
    source = _stage(CONVERTING, name, data)

    root = logging.getLogger()
    progress = _Progress(report)
    level = root.level
    root.addHandler(progress)
    root.setLevel(logging.INFO)
    try:
        result = convert(source, CONVERTING / "out")
    except ConversionError as exc:
        return {"ok": False, "message": str(exc)}
    finally:
        root.removeHandler(progress)
        root.setLevel(level)

    return {
        "ok": True,
        "name": result.output.name,
        "data": result.output.read_bytes(),
        "kind": result.conversion.target_suffix.lstrip("."),
        "direction": result.conversion.name,
        "pages": result.pages,
        "missing": describe_pages(result.skipped) if result.skipped else "",
        "missing_count": len(result.skipped),
        "notes": list(result.notes),
    }


def open_pdf(name: str, data: bytes) -> dict:
    """Hold a PDF for signing, and report the shape of it.

    Sizes come back in points, as a reader sees each page, because that is what
    placements are measured in later.
    """
    source = _stage(SIGNING, name, data)
    try:
        sizes = page_sizes(source)
    except ConversionError as exc:
        _open.clear()
        return {"ok": False, "message": str(exc)}

    _open["source"] = source
    return {
        "ok": True,
        "name": source.name,
        "pages": len(sizes),
        "sizes": [[width, height] for width, height in sizes],
    }


def page_png(index: int, dpi: int = 96) -> dict:
    """One page of the open PDF, as a picture to place a signature on."""
    source = _open.get("source")
    if source is None:
        return {"ok": False, "message": "No PDF is open."}
    try:
        return {"ok": True, "png": render_page(source, int(index), int(dpi))}
    except ConversionError as exc:
        return {"ok": False, "message": str(exc)}


def sign_pdf(signature: bytes, placements: object) -> dict:
    """Sign the open PDF wherever the page says, and hand back the result."""
    source = _open.get("source")
    if source is None:
        return {"ok": False, "message": "No PDF is open."}

    try:
        result = sign(source, _bytes(signature), _placements(placements), SIGNING / "out")
    except ConversionError as exc:
        return {"ok": False, "message": str(exc)}

    return {
        "ok": True,
        "name": result.output.name,
        "data": result.output.read_bytes(),
        "kind": "pdf",
        "direction": result.conversion.name,
        "pages": result.pages,
        "missing": "",
        "missing_count": 0,
        "notes": list(result.notes),
    }


def _placements(placements: object) -> list[Placement]:
    """The page's list of boxes, as the engine wants them."""
    if hasattr(placements, "to_py"):
        placements = placements.to_py()
    return [
        Placement(
            page=int(item["page"]),
            x=float(item["x"]),
            y=float(item["y"]),
            width=float(item["width"]),
            height=float(item["height"]),
        )
        for item in placements
    ]


def _stage(folder: Path, name: str, data: bytes) -> Path:
    """Put one uploaded file where the engines can read it, alone.

    The folder is emptied first: a tab on its tenth file should not still be
    holding the other nine.
    """
    shutil.rmtree(folder, ignore_errors=True)
    (folder / "in").mkdir(parents=True)
    source = folder / "in" / _file_name(name)
    source.write_bytes(_bytes(data))
    return source


def _bytes(data: object) -> bytes:
    # A JavaScript Uint8Array, which is how the page hands a file over.
    return data.to_bytes() if hasattr(data, "to_bytes") else data


def _file_name(name: str) -> str:
    """The upload's own name, made safe to use as a path.

    A browser gives just the file name, never a path, but nothing stops it
    containing a slash or being empty.
    """
    cleaned = name.replace("/", "_").replace("\\", "_").replace("\x00", "").strip()
    return cleaned if cleaned not in ("", ".", "..") else "document"
