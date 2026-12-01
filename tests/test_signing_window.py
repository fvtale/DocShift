"""Tests for the signing window, driven headless on Qt's offscreen platform.

The window is where a signature gets its position, so these drive it the way a
person would -- open a PDF, make a signature, click the page -- and then check
the file that comes out, because that is the only thing anyone keeps.
"""

from __future__ import annotations

import time

import pytest
from PySide6.QtCore import QPoint, Qt
from PySide6.QtGui import QMouseEvent

from docshift.gui import signing as signing_module
from docshift.gui.signing import SigningWindow


def settle(qapp, window, timeout=120.0):
    deadline = time.monotonic() + timeout
    while window._thread is not None:
        assert time.monotonic() < deadline, "the signing never finished"
        qapp.processEvents()
        time.sleep(0.01)
    qapp.processEvents()


def click(widget, point: QPoint, kind=QMouseEvent.Type.MouseButtonPress):
    """One real mouse event, as Qt would deliver it."""
    event = QMouseEvent(
        kind,
        point.toPointF(),
        widget.mapToGlobal(point).toPointF(),
        Qt.LeftButton,
        Qt.LeftButton,
        Qt.NoModifier,
    )
    widget.mousePressEvent(event) if kind == QMouseEvent.Type.MouseButtonPress else None
    return event


def scribble(window, points=((20, 20), (80, 60), (140, 30))):
    """Draw something on the pad, as a mouse would."""
    pad = window.pad
    pad._strokes = [[QPoint(x, y) for x, y in points]]
    pad.changed.emit()


@pytest.fixture
def dialogs(monkeypatch):
    shown = []

    class Recorder:
        @staticmethod
        def information(parent, title, text):
            shown.append(("information", title, text))

        @staticmethod
        def warning(parent, title, text):
            shown.append(("warning", title, text))

        @staticmethod
        def critical(parent, title, text):
            shown.append(("critical", title, text))

    monkeypatch.setattr(signing_module, "QMessageBox", Recorder)
    return shown


@pytest.fixture
def window(qapp, dialogs):
    win = SigningWindow()
    win.resize(900, 600)
    win.show()
    qapp.processEvents()
    yield win
    settle(qapp, win)
    win.close()
    win.deleteLater()
    qapp.processEvents()


class TestOpening:
    def test_it_starts_with_nothing_to_sign(self, window):
        assert window.sign_btn.isEnabled() is False
        assert window.file_label.text() == "No PDF open"

    def test_opening_a_pdf_shows_its_first_page(self, qapp, window, blank_pdf, tmp_path):
        window.open_pdf(str(blank_pdf(tmp_path / "contract.pdf", pages=3)))
        qapp.processEvents()
        assert window.file_label.text() == "contract.pdf"
        assert window.page_label.text() == "Page 1 of 3"
        assert window.previous_btn.isEnabled() is False
        assert window.next_btn.isEnabled() is True

    def test_leafing_through(self, qapp, window, blank_pdf, tmp_path):
        window.open_pdf(str(blank_pdf(tmp_path / "contract.pdf", pages=3)))
        window.next_btn.click()
        qapp.processEvents()
        assert window.page_label.text() == "Page 2 of 3"
        assert window.previous_btn.isEnabled() is True

    def test_a_word_document_is_refused(self, window, dialogs, make_docx, tmp_path):
        window.open_pdf(str(make_docx(tmp_path / "letter.docx")))
        assert window.file_label.text() == "No PDF open"
        kind, _title, text = dialogs[0]
        assert kind == "critical"
        assert text.startswith("Only PDFs can be signed.")


class TestPlacing:
    def test_clicking_the_page_without_a_signature_asks_for_one(
        self, qapp, window, blank_pdf, tmp_path
    ):
        window.open_pdf(str(blank_pdf(tmp_path / "contract.pdf")))
        qapp.processEvents()
        click(window.sheet, QPoint(200, 200))
        assert window.sheet.spots == []
        assert window.status.text() == "Draw or type your signature first."

    def test_clicking_the_page_places_the_signature(self, qapp, window, blank_pdf, tmp_path):
        window.open_pdf(str(blank_pdf(tmp_path / "contract.pdf")))
        qapp.processEvents()
        scribble(window)
        click(window.sheet, QPoint(200, 200))

        assert len(window.sheet.spots) == 1
        assert window.placed_label.text() == "1 signature placed"
        assert window.sign_btn.isEnabled() is True

    def test_a_placed_signature_stays_on_its_own_page(self, qapp, window, blank_pdf, tmp_path):
        window.open_pdf(str(blank_pdf(tmp_path / "contract.pdf", pages=2)))
        qapp.processEvents()
        scribble(window)
        click(window.sheet, QPoint(200, 200))
        window.next_btn.click()
        qapp.processEvents()
        click(window.sheet, QPoint(220, 240))

        assert [spot.page for spot in window.sheet.spots] == [0, 1]
        assert window.placed_label.text() == "2 signatures placed"

    def test_a_signature_lands_inside_the_page(self, qapp, window, blank_pdf, tmp_path):
        """Clicked near the edge, it should still be on the paper."""
        window.open_pdf(str(blank_pdf(tmp_path / "contract.pdf")))
        qapp.processEvents()
        scribble(window)
        paper = window.sheet._paper()
        click(window.sheet, QPoint(int(paper.right()) - 2, int(paper.bottom()) - 2))

        spot = window.sheet.spots[0]
        width, height = window.sheet._page_size
        assert 0 <= spot.x <= width - spot.width
        assert 0 <= spot.y <= height - spot.height

    def test_double_clicking_takes_it_off(self, qapp, window, blank_pdf, tmp_path):
        window.open_pdf(str(blank_pdf(tmp_path / "contract.pdf")))
        qapp.processEvents()
        scribble(window)
        click(window.sheet, QPoint(200, 200))
        spot = window.sheet.spots[0]
        box = window.sheet._box(spot)

        event = QMouseEvent(
            QMouseEvent.Type.MouseButtonDblClick,
            box.center(),
            window.sheet.mapToGlobal(box.center().toPoint()).toPointF(),
            Qt.LeftButton,
            Qt.LeftButton,
            Qt.NoModifier,
        )
        window.sheet.mouseDoubleClickEvent(event)

        assert window.sheet.spots == []
        assert window.sign_btn.isEnabled() is False


class TestSigning:
    def test_the_window_writes_a_signed_pdf(self, qapp, window, dialogs, blank_pdf, tmp_path):
        source = blank_pdf(tmp_path / "contract.pdf")
        window.open_pdf(str(source))
        qapp.processEvents()
        scribble(window)
        click(window.sheet, QPoint(200, 200))
        window.sign_btn.click()
        settle(qapp, window)

        signed = tmp_path / "contract (signed).pdf"
        assert signed.exists()
        assert signed.read_bytes().startswith(b"%PDF-")
        assert dialogs[-1][:2] == ("information", "Signed")
        assert window.status.text() == "Saved: contract (signed).pdf"

    def test_the_ink_is_where_it_was_clicked(self, qapp, window, blank_pdf, tmp_path):
        """The whole feature in one check: clicked there, signed there."""
        import pymupdf

        source = blank_pdf(tmp_path / "contract.pdf")
        window.open_pdf(str(source))
        qapp.processEvents()
        scribble(window)
        click(window.sheet, QPoint(240, 260))
        spot = window.sheet.spots[0]
        window.sign_btn.click()
        settle(qapp, window)

        with pymupdf.open(str(tmp_path / "contract (signed).pdf")) as document:
            page = document[0]
            rects = [
                rect
                for xref, *_ in page.get_images()
                for rect in page.get_image_rects(xref)
            ]
        assert rects, "nothing was drawn on the page"
        assert abs(rects[0].x0 - spot.x) < 3, f"ink at x={rects[0].x0:.0f}, placed at {spot.x:.0f}"
        assert abs(rects[0].y0 - spot.y) < 3, f"ink at y={rects[0].y0:.0f}, placed at {spot.y:.0f}"

    def test_the_original_is_never_written_to(self, qapp, window, blank_pdf, tmp_path):
        source = blank_pdf(tmp_path / "contract.pdf")
        before = source.read_bytes()
        window.open_pdf(str(source))
        qapp.processEvents()
        scribble(window)
        click(window.sheet, QPoint(200, 200))
        window.sign_btn.click()
        settle(qapp, window)
        assert source.read_bytes() == before


class TestTheSignatureItself:
    def test_a_drawn_signature_becomes_a_transparent_png(self, window):
        scribble(window)
        png = window.pad.png()
        assert png.startswith(b"\x89PNG\r\n\x1a\n")

        import pymupdf

        pixmap = pymupdf.Pixmap(png)
        assert pixmap.alpha, "the signature would cover the page behind it"

    def test_a_typed_signature_works_too(self, window):
        window._set_pen("type")
        window.typed.setText("Lynette")
        assert window.pad.has_ink()
        assert window.pad.png().startswith(b"\x89PNG\r\n\x1a\n")

    def test_an_empty_pad_has_nothing_to_give(self, window):
        assert window.pad.has_ink() is False
        assert window.pad.png() == b""

    def test_clearing_it(self, window):
        scribble(window)
        assert window.pad.has_ink()
        window._clear_pad()
        assert window.pad.has_ink() is False
