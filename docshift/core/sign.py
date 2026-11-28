"""Putting a signature on a PDF.

This does what people mean by signing a document: your signature, drawn or
typed, placed where it belongs, and drawn into the page itself rather than
clipped on as a note a reader can drag off. The file never leaves the machine
it is signed on, which is the part the subscription services charge for.

What it is NOT is a certificate-based digital signature -- the cryptographic
kind that proves who signed and that nothing has changed since. That needs a
certificate issued to you, which almost nobody has, and this module does not
pretend to it: a drawn signature is a picture of your intent, like ink on
paper, and DocShift says so rather than implying more.

If the PDF already carries a certificate signature, signing it here breaks
that signature -- any change to the bytes does. The result says so instead of
invalidating it quietly.
"""

from __future__ import annotations

import logging
import os
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from docshift.core.convert import (
    PDF_TO_DOCX,
    Conversion,
    ConversionError,
    Result,
    check_input,
    write_output,
)

if TYPE_CHECKING:
    from collections.abc import Sequence

# Signing names itself in a Result the way a conversion does, but it is not
# one: the format does not change, and it has to be told where the signature
# goes, so convert() cannot dispatch it and it carries no engine module.
SIGNING = Conversion("Signing a PDF", ".pdf")

_PNG_MAGIC = b"\x89PNG\r\n\x1a\n"

# Smaller than this on the page and a signature is a smudge. It is almost
# always a placement bug rather than anything anyone meant.
_MIN_SIZE = 4.0


@dataclass(frozen=True)
class Placement:
    """Where one copy of the signature goes.

    In PDF points from the top-left corner of the page as a reader sees it:
    72 to the inch, so a US Letter page is 612 by 792 and A4 is 595 by 842.
    """

    page: int  # counted from zero, as every page index in this codebase is
    x: float
    y: float
    width: float
    height: float

    @property
    def right(self) -> float:
        return self.x + self.width

    @property
    def bottom(self) -> float:
        return self.y + self.height


def sign(
    source: str | os.PathLike[str],
    signature: bytes,
    placements: Sequence[Placement],
    output_dir: str | os.PathLike[str] | None = None,
    *,
    overwrite: bool = False,
) -> Result:
    """Draw `signature` onto `source` at each placement, into a new PDF.

    `signature` is PNG bytes, transparent wherever the page should show
    through. The signed PDF is written beside the original as
    "report (signed).pdf", or into `output_dir` when one is given. The
    original file is never touched.
    """
    pymupdf = _load_engine()
    path = _check_pdf(source)
    transparent = _check_signature(pymupdf, signature)
    if not placements:
        raise ConversionError("No signature was placed on the page.")

    state: dict[str, object] = {}

    def draw(partial: Path) -> None:
        with pymupdf.open(str(path)) as document:
            if document.needs_pass:
                raise ConversionError(
                    f"{path.name} is password-protected. Remove the password and try again."
                )
            notes = []
            # -1 means no signature fields at all. Anything else means this PDF
            # was signed with a certificate, and re-saving it breaks that
            # signature -- which is the whole point of one, so say it plainly.
            if getattr(document, "get_sigflags", lambda: -1)() != -1:
                notes.append(
                    "This PDF carried a digital certificate signature. Any change "
                    "breaks it, so the signed copy no longer passes that check."
                )
            if not transparent:
                notes.append(
                    "The signature image has no transparent background, so it "
                    "covers whatever it was placed over."
                )

            for placement in placements:
                _place(pymupdf, document, placement, signature, path)

            try:
                # garbage=3 so the same signature placed five times stores one
                # copy of the image; deflate so the file does not balloon.
                document.save(str(partial), garbage=3, deflate=True)
            except Exception as exc:
                raise ConversionError(f"{path.name} could not be signed. ({exc})") from exc

            state["pages"] = document.page_count
            state["notes"] = tuple(notes)

    target, _ = write_output(
        path,
        Path(output_dir) if output_dir else path.parent,
        ".pdf",
        draw,
        overwrite=overwrite,
        tag="signed",
    )
    return Result(
        output=target,
        pages=int(state["pages"]),
        conversion=SIGNING,
        notes=tuple(state["notes"]),
    )


def page_sizes(source: str | os.PathLike[str]) -> tuple[tuple[float, float], ...]:
    """Every page's size in points, as a reader sees it.

    Rotation included, so a page turned on its side reports its landscape size
    -- the same one the preview shows and the placements are measured against.
    """
    pymupdf = _load_engine()
    path = _check_pdf(source)
    with pymupdf.open(str(path)) as document:
        if document.needs_pass:
            raise ConversionError(
                f"{path.name} is password-protected. Remove the password and try again."
            )
        return tuple((page.rect.width, page.rect.height) for page in document)


def render_page(source: str | os.PathLike[str], page: int = 0, dpi: int = 96) -> bytes:
    """One page as a PNG, for showing someone where their signature will go."""
    pymupdf = _load_engine()
    path = _check_pdf(source)
    with pymupdf.open(str(path)) as document:
        if document.needs_pass:
            raise ConversionError(
                f"{path.name} is password-protected. Remove the password and try again."
            )
        if not 0 <= page < document.page_count:
            raise ConversionError(f"{path.name} has no page {page + 1}.")
        return document[page].get_pixmap(dpi=dpi).tobytes("png")


def _place(pymupdf, document, placement: Placement, signature: bytes, path: Path) -> None:
    if not 0 <= placement.page < document.page_count:
        pages = document.page_count
        raise ConversionError(
            f"{path.name} has {pages} page{'' if pages == 1 else 's'}, so there is "
            f"no page {placement.page + 1} to sign."
        )
    if placement.width < _MIN_SIZE or placement.height < _MIN_SIZE:
        raise ConversionError("The signature is too small to be worth placing.")

    page = document[placement.page]
    # page.rect is the page as a reader sees it, rotation included, which is
    # also how the preview that produced these coordinates saw it.
    visible = page.rect
    rect = pymupdf.Rect(placement.x, placement.y, placement.right, placement.bottom)
    if not rect.intersects(visible):
        raise ConversionError(
            f"The signature was placed off page {placement.page + 1}, which is "
            f"{visible.width:.0f} by {visible.height:.0f} points."
        )

    # insert_image ignores page rotation: it draws into the page as stored, not
    # as displayed. On a page someone has turned, the signature would land in a
    # different corner -- the opposite one at 180 degrees, off the page
    # entirely at 90 -- and lie on its side. So the rect is mapped back into
    # stored space, and the image is turned to match the page's own rotation so
    # it comes out upright for the reader.
    try:
        page.insert_image(
            rect * page.derotation_matrix,
            stream=signature,
            keep_proportion=True,
            overlay=True,
            rotate=page.rotation % 360,
        )
    except Exception as exc:
        raise ConversionError(
            f"The signature could not be drawn on page {placement.page + 1}. ({exc})"
        ) from exc


def _check_pdf(source: str | os.PathLike[str]) -> Path:
    """The file to sign, or a refusal saying why it cannot be."""
    path, kind = check_input(source)
    if kind is not PDF_TO_DOCX:
        raise ConversionError(
            f"Only PDFs can be signed. Convert {path.name} to PDF first, which "
            f"DocShift will also do."
        )
    return path


def _check_signature(pymupdf, signature: bytes) -> bool:
    """Check the signature image, and report whether it has a see-through background."""
    if not signature:
        raise ConversionError("There is no signature to place. Draw or type one first.")
    if not signature.startswith(_PNG_MAGIC):
        raise ConversionError("The signature has to be a PNG image.")
    try:
        pixmap = pymupdf.Pixmap(signature)
    except Exception as exc:
        raise ConversionError(f"The signature image could not be read. ({exc})") from exc
    if not pixmap.width or not pixmap.height:
        raise ConversionError("The signature image is empty.")
    if not pixmap.alpha:
        return False
    # Having an alpha channel is not the same as using it: an image saved with
    # every pixel fully opaque hides the page underneath exactly as a scan with
    # no alpha channel would. The question worth answering is whether any of it
    # actually lets the page through, so look at the alpha plane itself --
    # sliced out as bytes, which keeps a photographed signature cheap to check.
    alpha = bytes(pixmap.samples_mv[pixmap.n - 1 :: pixmap.n])
    return min(alpha) < 250


def _load_engine():
    """Import MuPDF, with its messages routed to logging rather than stdout.

    The command line prints the path of each file it writes, and a MuPDF
    warning landing in the middle of that would be read as one of them.
    """
    try:
        import pymupdf
    except ImportError as exc:
        raise ConversionError(
            f"The signing engine is not installed ({exc.name} is missing). "
            f"Run: pip install -r requirements.txt"
        ) from exc
    pymupdf.set_messages(pylogging_name="pymupdf", pylogging_level=logging.INFO)
    return pymupdf
