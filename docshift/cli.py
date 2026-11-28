"""The command line: `python -m docshift report.pdf`.

It converts and signs exactly as the window does -- same engines, same refusal
to overwrite -- and it is how CI proves a real file becomes a real conversion,
both from source and from the finished DocShift.exe.

stdout carries one line per file written: its path, and nothing else, so a
script can use it. Everything meant for a person goes to stderr.

Exit codes: 0 when every file was done, 1 when any failed, 2 for a usage error.
"""

from __future__ import annotations

import argparse
import importlib
import logging
import sys

from docshift import __version__
from docshift.core.convert import ConversionError, convert, describe_pages
from docshift.core.sign import Placement, page_sizes, sign

# What a signature takes up when nobody says otherwise: about 2.5 by 0.8
# inches, a little above the bottom-left of the page, where a signature line
# usually is.
DEFAULT_SIZE = (180.0, 58.0)
DEFAULT_MARGIN = 72.0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="docshift",
        description=(
            "Convert PDF files to Word, and Word files to PDF. Each file's own "
            "contents decide which way it goes. With --sign-with, signs PDFs "
            "instead. With no arguments, opens the DocShift window."
        ),
    )
    parser.add_argument("files", nargs="*", metavar="FILE", help="PDF or Word files")
    parser.add_argument(
        "-o",
        "--output",
        metavar="FOLDER",
        help="folder for the finished files (default: beside each original)",
    )
    parser.add_argument(
        "--overwrite",
        action="store_true",
        help='replace an existing file instead of saving as "name (1).docx"',
    )
    parser.add_argument(
        "-v",
        "--verbose",
        action="store_true",
        help="show the conversion engine's progress",
    )

    signing = parser.add_argument_group(
        "signing",
        "Draw a signature onto a PDF instead of converting it. Positions are in "
        "points from the top-left corner of the page, 72 to the inch.",
    )
    signing.add_argument(
        "--sign-with",
        metavar="PNG",
        help="a PNG of your signature, transparent where the page should show through",
    )
    signing.add_argument(
        "--page", type=int, default=1, metavar="N", help="which page to sign (default: 1)"
    )
    signing.add_argument(
        "--at",
        metavar="X,Y",
        help="where to put it (default: above the bottom-left corner)",
    )
    signing.add_argument(
        "--size",
        metavar="WxH",
        help=f"how big, in points (default: {DEFAULT_SIZE[0]:.0f}x{DEFAULT_SIZE[1]:.0f})",
    )
    parser.add_argument(
        "--doctor",
        action="store_true",
        help="check this build has everything it needs, and stop",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    return parser


def doctor() -> int:
    """Load everything this build is supposed to carry, and say so.

    A packaged .exe can be missing a piece and look perfectly healthy until
    someone presses the button that needs it: DocShift reaches for its engines
    and its signing window by name at run time, which PyInstaller cannot see.
    This is how a build proves it has them, and it is why CI runs it against
    the finished .exe rather than against the source.
    """
    pieces = {
        "PDF to DOCX": "docshift.core.pdf_to_docx",
        "DOCX to PDF": "docshift.core.docx_to_pdf",
        "Signing": "docshift.core.sign",
        "The window": "docshift.gui.window",
        "The signing window": "docshift.gui.signing",
    }
    missing = 0
    for what, module in pieces.items():
        try:
            importlib.import_module(module)
        except Exception as exc:  # noqa: BLE001 -- the report is the point
            missing += 1
            print(f"docshift: {what} is MISSING from this build ({exc})", file=sys.stderr)
        else:
            print(f"{what}: present")
    if missing:
        print(f"docshift: {missing} piece(s) missing", file=sys.stderr)
    return 1 if missing else 0


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    logging.basicConfig(
        level=logging.INFO if args.verbose else logging.WARNING,
        format="%(message)s",
    )

    if args.doctor:
        return doctor()
    if not args.files:
        parser.error("no files given")
    if args.sign_with is None and (args.at or args.size):
        parser.error("--at and --size only mean something with --sign-with")

    signature = None
    if args.sign_with is not None:
        try:
            with open(args.sign_with, "rb") as handle:
                signature = handle.read()
        except OSError as exc:
            parser.error(f"cannot read {args.sign_with}: {exc.strerror or exc}")
        if args.page < 1:
            parser.error("--page counts from 1")

    failures = 0
    for source in args.files:
        try:
            if signature is None:
                result = convert(source, args.output, overwrite=args.overwrite)
            else:
                result = sign(
                    source,
                    signature,
                    [_placement(parser, source, args)],
                    args.output,
                    overwrite=args.overwrite,
                )
        except ConversionError as exc:
            failures += 1
            print(f"docshift: {exc}", file=sys.stderr)
            continue

        print(result.output)
        if not result.complete:
            print(
                f"docshift: {describe_pages(result.skipped)} of {source} could not be "
                f"converted and {'is' if len(result.skipped) == 1 else 'are'} missing "
                f"from {result.output.name}",
                file=sys.stderr,
            )
        for note in result.notes:
            print(f"docshift: {note}", file=sys.stderr)
    return 1 if failures else 0


def _placement(parser: argparse.ArgumentParser, source: str, args: argparse.Namespace) -> Placement:
    """Where the signature goes on this particular file."""
    width, height = _pair(parser, "--size", args.size) if args.size else DEFAULT_SIZE
    if args.at:
        x, y = _pair(parser, "--at", args.at)
    else:
        # Above the bottom-left corner, where a signature line usually sits.
        # The page's own height decides, so A4 and Letter both land right.
        sizes = page_sizes(source)
        page_height = sizes[args.page - 1][1] if args.page <= len(sizes) else 792.0
        x, y = DEFAULT_MARGIN, page_height - DEFAULT_MARGIN - height
    return Placement(page=args.page - 1, x=x, y=y, width=width, height=height)


def _pair(parser: argparse.ArgumentParser, flag: str, text: str) -> tuple[float, float]:
    """"180x60" or "72,620" as two numbers."""
    parts = text.replace("x", ",").replace("X", ",").split(",")
    try:
        first, second = (float(part) for part in parts)
    except ValueError:
        parser.error(f"{flag} wants two numbers, as in 180x60 or 72,620 -- not {text!r}")
    if first <= 0 or second <= 0:
        parser.error(f"{flag} wants two numbers greater than zero, not {text!r}")
    return first, second
