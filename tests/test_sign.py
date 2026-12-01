"""Tests for signing a PDF.

A signature that lands in the wrong place, the wrong way up, or on top of the
text it was meant to sit beside is worse than no feature at all, so these check
where the ink actually ends up on the rendered page rather than trusting that
the call was made.
"""

from __future__ import annotations

import pytest

from docshift.core.convert import ConversionError
from docshift.core.sign import Placement, sign


def ink_box(path, page=0, dpi=60):
    """Where the non-white marks are on a rendered page, in points from the
    top-left corner as a reader sees it: (x0, y0, x1, y1), or None if blank."""
    import pymupdf

    with pymupdf.open(str(path)) as document:
        rendered = document[page]
        pixmap = rendered.get_pixmap(dpi=dpi)
        width, height = pixmap.width, pixmap.height
        marks = [
            (x, y)
            for y in range(height)
            for x in range(width)
            if pixmap.pixel(x, y)[:3] != (255, 255, 255)
        ]
        if not marks:
            return None
        scale_x = rendered.rect.width / width
        scale_y = rendered.rect.height / height
    xs = [x for x, _ in marks]
    ys = [y for _, y in marks]
    return (min(xs) * scale_x, min(ys) * scale_y, max(xs) * scale_x, max(ys) * scale_y)


class TestSigning:
    def test_the_signature_lands_where_it_was_put(self, blank_pdf, signature_png, tmp_path):
        source = blank_pdf(tmp_path / "contract.pdf")
        result = sign(source, signature_png(), [Placement(0, 100, 600, 180, 60)])

        assert result.output == tmp_path / "contract (signed).pdf"
        assert result.pages == 1
        box = ink_box(result.output)
        assert box is not None, "nothing was drawn on the page"
        x0, y0, x1, y1 = box
        assert 95 < x0 < 115 and 595 < y0 < 615, f"ink starts at {x0:.0f},{y0:.0f}"
        assert 270 < x1 < 290 and 650 < y1 < 670, f"ink ends at {x1:.0f},{y1:.0f}"

    def test_the_original_is_left_alone(self, blank_pdf, signature_png, tmp_path):
        source = blank_pdf(tmp_path / "contract.pdf")
        before = source.read_bytes()
        sign(source, signature_png(), [Placement(0, 100, 600, 180, 60)])
        assert source.read_bytes() == before
        assert ink_box(source) is None, "the original was written on"

    def test_it_is_drawn_in_rather_than_pinned_on(self, blank_pdf, signature_png, tmp_path):
        """A signature a reader can select and delete has not signed anything.

        An annotation is movable; this has to be page content.
        """
        import pymupdf

        source = blank_pdf(tmp_path / "contract.pdf")
        result = sign(source, signature_png(), [Placement(0, 100, 600, 180, 60)])
        with pymupdf.open(str(result.output)) as document:
            page = document[0]
            assert page.get_images(), "the signature is not in the page's own content"
            assert not list(page.annots()), "the signature was pinned on as an annotation"

    def test_several_pages_in_one_go(self, blank_pdf, signature_png, tmp_path):
        source = blank_pdf(tmp_path / "contract.pdf", pages=3)
        result = sign(
            source,
            signature_png(),
            [Placement(0, 100, 600, 180, 60), Placement(2, 100, 600, 180, 60)],
        )
        assert ink_box(result.output, page=0) is not None
        assert ink_box(result.output, page=1) is None, "page 2 was not signed"
        assert ink_box(result.output, page=2) is not None

    def test_into_a_chosen_folder(self, blank_pdf, signature_png, tmp_path):
        source = blank_pdf(tmp_path / "contract.pdf")
        result = sign(source, signature_png(), [Placement(0, 100, 600, 180, 60)], tmp_path / "out")
        assert result.output == tmp_path / "out" / "contract (signed).pdf"

    def test_signing_twice_keeps_both(self, blank_pdf, signature_png, tmp_path):
        source = blank_pdf(tmp_path / "contract.pdf")
        first = sign(source, signature_png(), [Placement(0, 100, 600, 180, 60)])
        second = sign(source, signature_png(), [Placement(0, 100, 600, 180, 60)])
        assert first.output == tmp_path / "contract (signed).pdf"
        assert second.output == tmp_path / "contract (signed) (1).pdf"

    def test_a_turned_page_is_signed_where_the_reader_sees_it(
        self, blank_pdf, signature_png, tmp_path
    ):
        """The coordinates come from a preview of the page as displayed.

        MuPDF draws into the page as stored, so without correcting for rotation
        a signature lands in the wrong corner -- the opposite one at 180
        degrees -- or off the page entirely at 90.
        """
        for rotation in (0, 90, 180, 270):
            source = blank_pdf(tmp_path / f"turned{rotation}.pdf", rotation=rotation)
            result = sign(source, signature_png(), [Placement(0, 60, 60, 180, 90)])
            box = ink_box(result.output)
            assert box is not None, f"nothing drawn at {rotation} degrees"
            x0, y0, _, _ = box
            assert x0 < 90, f"at {rotation} degrees the ink starts at x={x0:.0f}, not near 60"
            assert y0 < 90, f"at {rotation} degrees the ink starts at y={y0:.0f}, not near 60"

    def test_a_turned_page_keeps_the_signature_upright(self, blank_pdf, tmp_path):
        """Not just in the right place: the right way up.

        The test signature carries a mark in its own top-left corner, so where
        that mark ends up says which way the image was drawn.
        """
        import pymupdf

        for rotation in (0, 90, 180, 270):
            source = blank_pdf(tmp_path / f"upright{rotation}.pdf", rotation=rotation)
            result = sign(source, _marked_png(), [Placement(0, 60, 60, 180, 90)])
            with pymupdf.open(str(result.output)) as document:
                page = document[0]
                pixmap = page.get_pixmap(dpi=60)
                marks = [
                    (x, y)
                    for y in range(pixmap.height)
                    for x in range(pixmap.width)
                    if _is_marker(pixmap.pixel(x, y))
                ]
                assert marks, f"the corner mark vanished at {rotation} degrees"
                mark_x = sum(x for x, _ in marks) / len(marks) * page.rect.width / pixmap.width
                mark_y = sum(y for _, y in marks) / len(marks) * page.rect.height / pixmap.height
            # The mark belongs in the upper-left of the 180x90 box at (60, 60).
            assert 60 <= mark_x < 150, f"at {rotation} degrees the mark is at x={mark_x:.0f}"
            assert 60 <= mark_y < 105, f"at {rotation} degrees the mark is at y={mark_y:.0f}"


class TestWhatItSaysAfterwards:
    def test_a_plain_signing_has_nothing_to_add(self, blank_pdf, signature_png, tmp_path):
        source = blank_pdf(tmp_path / "contract.pdf")
        assert sign(source, signature_png(), [Placement(0, 100, 600, 180, 60)]).notes == ()

    def test_an_opaque_signature_is_called_out(self, blank_pdf, signature_png, tmp_path):
        source = blank_pdf(tmp_path / "contract.pdf")
        result = sign(source, signature_png(transparent=False), [Placement(0, 100, 600, 180, 60)])
        assert any("no transparent background" in note for note in result.notes)


class TestRefusals:
    """Every refusal says what is wrong, in a sentence, and writes nothing."""

    def refuse(self, *args, **kwargs) -> str:
        with pytest.raises(ConversionError) as caught:
            sign(*args, **kwargs)
        return str(caught.value)

    def test_a_word_document_cannot_be_signed(self, make_docx, signature_png, tmp_path):
        source = make_docx(tmp_path / "letter.docx")
        message = self.refuse(source, signature_png(), [Placement(0, 10, 10, 100, 40)])
        assert message.startswith("Only PDFs can be signed.")
        assert sorted(p.name for p in tmp_path.iterdir()) == ["letter.docx"]

    def test_a_missing_file(self, signature_png, tmp_path):
        message = self.refuse(tmp_path / "nowhere.pdf", signature_png(), [Placement(0, 1, 1, 50, 50)])
        assert "Cannot find" in message

    def test_a_password_protected_pdf(self, make_pdf, signature_png, tmp_path):
        source = make_pdf(tmp_path / "locked.pdf", password="secret")
        message = self.refuse(source, signature_png(), [Placement(0, 10, 10, 100, 40)])
        assert "password-protected" in message
        assert sorted(p.name for p in tmp_path.iterdir()) == ["locked.pdf"]

    def test_a_signature_that_is_not_a_png(self, blank_pdf, tmp_path):
        source = blank_pdf(tmp_path / "contract.pdf")
        message = self.refuse(source, b"\xff\xd8\xff\xe0 a JPEG", [Placement(0, 10, 10, 100, 40)])
        assert message == "The signature has to be a PNG image."
        assert sorted(p.name for p in tmp_path.iterdir()) == ["contract.pdf"]

    def test_no_signature_at_all(self, blank_pdf, tmp_path):
        source = blank_pdf(tmp_path / "contract.pdf")
        assert "no signature to place" in self.refuse(source, b"", [Placement(0, 10, 10, 100, 40)])

    def test_nowhere_to_put_it(self, blank_pdf, signature_png, tmp_path):
        source = blank_pdf(tmp_path / "contract.pdf")
        assert self.refuse(source, signature_png(), []) == "No signature was placed on the page."

    def test_a_page_that_does_not_exist(self, blank_pdf, signature_png, tmp_path):
        source = blank_pdf(tmp_path / "contract.pdf", pages=2)
        message = self.refuse(source, signature_png(), [Placement(5, 10, 10, 100, 40)])
        assert message == "contract.pdf has 2 pages, so there is no page 6 to sign."
        assert sorted(p.name for p in tmp_path.iterdir()) == ["contract.pdf"]

    def test_placed_off_the_page(self, blank_pdf, signature_png, tmp_path):
        source = blank_pdf(tmp_path / "contract.pdf")
        message = self.refuse(source, signature_png(), [Placement(0, 900, 900, 180, 60)])
        assert "placed off page 1" in message
        assert "612 by 792" in message

    def test_too_small_to_mean_anything(self, blank_pdf, signature_png, tmp_path):
        source = blank_pdf(tmp_path / "contract.pdf")
        message = self.refuse(source, signature_png(), [Placement(0, 100, 100, 2, 1)])
        assert "too small" in message


def _marked_png() -> bytes:
    """A signature image with a marker in its own top-left corner."""
    from tests.conftest import png_rgba

    def pixel(x, y):
        if x < 30 and y < 20:
            return (0, 170, 0, 255)  # the corner marker
        if y < 30:
            return (220, 30, 60, 255)
        return (0, 0, 0, 0)

    return png_rgba(120, 60, pixel)


def _is_marker(colour) -> bool:
    red, green, blue = colour[:3]
    return green > 120 and red < 120 and blue < 120
