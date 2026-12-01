"""The signing window: make a signature, put it on the page, save a copy.

Laid out the way the job goes. On the left you draw or type a signature; on the
right you see the page and click where it belongs. Nothing is saved until
"Sign and save", and what it saves is a new file -- the original is never
written to.

Coordinates live in PDF points everywhere in this module, and are turned into
pixels only to draw. The preview can be any size on any screen; the signature
still lands where it looked like it would.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from PySide6.QtCore import (
    QBuffer,
    QByteArray,
    QIODevice,
    QPoint,
    QRectF,
    Qt,
    QThread,
    Signal,
    Slot,
)
from PySide6.QtGui import QColor, QFont, QFontMetricsF, QImage, QPainter, QPen, QPixmap
from PySide6.QtWidgets import (
    QComboBox,
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMessageBox,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from docshift.core.convert import ConversionError
from docshift.core.sign import Placement, page_sizes, render_page, sign
from docshift.gui.style import APP_STYLE

# A signature's default footprint in points: about 2.5 by 0.8 inches.
DEFAULT_WIDTH = 180.0
MIN_WIDTH = 24.0

# Enough to look sharp without making a 300-page document slow to leaf through.
PREVIEW_DPI = 110

# Hand-like first, because a signature usually is. All three are Windows
# stock, and Qt falls back to something sane anywhere they are missing.
TYPEFACES = (
    ("Flowing", "Segoe Script"),
    ("Upright", "Palatino Linotype"),
    ("Plain", "Segoe UI"),
)


@dataclass
class Spot:
    """One copy of the signature, in PDF points from the page's top-left."""

    page: int
    x: float
    y: float
    width: float
    height: float


class SigningThread(QThread):
    """Signs on a worker thread: rewriting a long PDF is not instant."""

    succeeded = Signal(object)
    failed = Signal(str)

    def __init__(self, source, signature, spots, output_dir, parent=None) -> None:
        super().__init__(parent)
        self.source = source
        self.signature = signature
        self.spots = spots
        self.output_dir = output_dir

    def run(self) -> None:
        try:
            result = sign(
                self.source,
                self.signature,
                [Placement(s.page, s.x, s.y, s.width, s.height) for s in self.spots],
                self.output_dir,
            )
        except ConversionError as exc:
            self.failed.emit(str(exc))
        except Exception as exc:
            self.failed.emit(f"Something went wrong inside DocShift: {exc!r}")
        else:
            self.succeeded.emit(result)


class SignaturePad(QWidget):
    """Somewhere to sign: drawn with the mouse, or typed.

    Strokes are kept as points rather than pixels, so the signature can be
    redrawn at whatever size the page needs without going soft.
    """

    changed = Signal()

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setMinimumHeight(150)
        self.setObjectName("Pad")
        self.setCursor(Qt.CrossCursor)
        self._strokes: list[list[QPoint]] = []
        self._typed = ""
        self._typeface = TYPEFACES[0][1]
        self._drawing = False

    # -- what is on it --------------------------------------------------------

    def has_ink(self) -> bool:
        return bool(self._typed.strip()) or any(len(s) > 1 for s in self._strokes)

    def clear(self) -> None:
        self._strokes = []
        self._typed = ""
        self.update()
        self.changed.emit()

    def set_typed(self, text: str, typeface: str | None = None) -> None:
        self._typed = text
        if typeface:
            self._typeface = typeface
        self._strokes = []
        self.update()
        self.changed.emit()

    # -- drawing --------------------------------------------------------------

    def mousePressEvent(self, event) -> None:
        if event.button() != Qt.LeftButton or self._typed:
            return
        self._drawing = True
        self._strokes.append([event.position().toPoint()])
        self.update()

    def mouseMoveEvent(self, event) -> None:
        if not self._drawing:
            return
        self._strokes[-1].append(event.position().toPoint())
        self.update()

    def mouseReleaseEvent(self, event) -> None:
        if self._drawing:
            self._drawing = False
            self.changed.emit()

    def paintEvent(self, event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        painter.fillRect(self.rect(), QColor("#09090d"))
        pen = QPen(QColor("#2f1418"), 1, Qt.DashLine)
        painter.setPen(pen)
        painter.drawRoundedRect(self.rect().adjusted(1, 1, -2, -2), 10, 10)

        if not self.has_ink():
            painter.setPen(QColor("#80808c"))
            painter.drawText(self.rect(), Qt.AlignCenter, "Sign here with the mouse")
            return
        self._paint_ink(painter, self.rect(), QColor("#f2f2f2"))

    def _paint_ink(self, painter: QPainter, area, colour: QColor) -> None:
        """The signature itself, drawn to fill `area`."""
        if self._typed.strip():
            font = QFont(self._typeface)
            font.setPixelSize(max(12, int(area.height() * 0.55)))
            painter.setFont(font)
            painter.setPen(colour)
            painter.drawText(area, Qt.AlignCenter, self._typed)
            return

        painter.setPen(QPen(colour, 2.4, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
        for stroke in self._strokes:
            if len(stroke) > 1:
                painter.drawPolyline(stroke)

    # -- handing it over ------------------------------------------------------

    def image(self, scale: int = 3) -> QImage | None:
        """The ink alone, cropped to itself, on a transparent background.

        The pad is mostly empty space; a signature box holding all that padding
        would show a tiny signature adrift in the middle of it.
        """
        if not self.has_ink():
            return None

        bounds = self._ink_bounds()
        if bounds is None or bounds.width() < 1 or bounds.height() < 1:
            return None

        image = QImage(
            int(bounds.width() * scale), int(bounds.height() * scale), QImage.Format_ARGB32
        )
        image.fill(Qt.transparent)
        painter = QPainter(image)
        painter.setRenderHint(QPainter.Antialiasing)
        painter.scale(scale, scale)
        painter.translate(-bounds.x(), -bounds.y())
        if self._typed.strip():
            # Typed ink is laid out inside its own box, so draw it there and
            # let the translate above crop to it.
            self._paint_ink(painter, bounds.toRect(), QColor("#101014"))
        else:
            painter.setPen(QPen(QColor("#101014"), 2.4, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
            for stroke in self._strokes:
                if len(stroke) > 1:
                    painter.drawPolyline(stroke)
        painter.end()
        return image

    def png(self) -> bytes:
        image = self.image()
        if image is None:
            return b""
        # The array is held in a name of its own on purpose. Handing QBuffer a
        # temporary QByteArray leaves it pointing at freed memory the moment
        # Python collects it, and Qt takes the whole process down with it.
        data = QByteArray()
        buffer = QBuffer(data)
        buffer.open(QIODevice.OpenModeFlag.WriteOnly)
        image.save(buffer, "PNG")
        buffer.close()
        return bytes(data)

    def ratio(self) -> float:
        bounds = self._ink_bounds()
        if bounds is None or bounds.height() < 1:
            return 3.0
        return bounds.width() / bounds.height()

    def _ink_bounds(self) -> QRectF | None:
        if self._typed.strip():
            font = QFont(self._typeface)
            font.setPixelSize(max(12, int(self.height() * 0.55)))
            measured = QFontMetricsF(font).boundingRect(self._typed)
            pad = measured.height() * 0.15
            return QRectF(0, 0, measured.width() + pad * 2, measured.height() + pad * 2)

        points = [point for stroke in self._strokes if len(stroke) > 1 for point in stroke]
        if not points:
            return None
        margin = 6
        xs = [p.x() for p in points]
        ys = [p.y() for p in points]
        return QRectF(
            min(xs) - margin,
            min(ys) - margin,
            max(1, max(xs) - min(xs) + margin * 2),
            max(1, max(ys) - min(ys) + margin * 2),
        )


class PageSheet(QWidget):
    """The page, with the signatures someone has put on it.

    Click to place, drag to move, drag the corner to resize. Everything is
    stored in points; this widget only ever converts for drawing.
    """

    placed = Signal()
    wants_ink = Signal()

    HANDLE = 12  # pixels, the corner you can grab

    def __init__(self, pad: SignaturePad, parent=None) -> None:
        super().__init__(parent)
        self.setMinimumSize(360, 460)
        self.setObjectName("Sheet")
        self._pad = pad
        self._pixmap: QPixmap | None = None
        self._page = 0
        self._page_size = (612.0, 792.0)
        self.spots: list[Spot] = []
        self._dragging: tuple[Spot, str, QPoint, Spot] | None = None

    def show_page(self, index: int, pixmap: QPixmap, size: tuple[float, float]) -> None:
        self._page = index
        self._pixmap = pixmap
        self._page_size = size
        self.update()

    # -- where the page is on screen -----------------------------------------

    def _paper(self) -> QRectF:
        """The page's rectangle inside this widget, in pixels."""
        width, height = self._page_size
        if not width or not height:
            return QRectF(self.rect())
        scale = min(self.width() / width, self.height() / height)
        drawn_width = width * scale
        drawn_height = height * scale
        return QRectF(
            (self.width() - drawn_width) / 2, (self.height() - drawn_height) / 2,
            drawn_width, drawn_height,
        )

    def _scale(self) -> float:
        paper = self._paper()
        return paper.width() / self._page_size[0] if self._page_size[0] else 1.0

    def _box(self, spot: Spot) -> QRectF:
        paper = self._paper()
        scale = self._scale()
        return QRectF(
            paper.x() + spot.x * scale,
            paper.y() + spot.y * scale,
            spot.width * scale,
            spot.height * scale,
        )

    # -- interaction ----------------------------------------------------------

    def mousePressEvent(self, event) -> None:
        if event.button() != Qt.LeftButton or self._pixmap is None:
            return
        point = event.position().toPoint()

        for spot in reversed([s for s in self.spots if s.page == self._page]):
            box = self._box(spot)
            corner = QRectF(
                box.right() - self.HANDLE, box.bottom() - self.HANDLE, self.HANDLE * 2, self.HANDLE * 2
            )
            if corner.contains(point):
                self._dragging = (spot, "resize", point, Spot(**vars(spot)))
                return
            if box.contains(point):
                self._dragging = (spot, "move", point, Spot(**vars(spot)))
                self.setCursor(Qt.ClosedHandCursor)
                return

        if not self._pad.has_ink():
            self.wants_ink.emit()
            return

        paper = self._paper()
        if not paper.contains(point):
            return
        scale = self._scale()
        page_width, page_height = self._page_size
        width = min(DEFAULT_WIDTH, page_width * 0.6)
        height = width / max(self._pad.ratio(), 0.05)
        self.spots.append(
            Spot(
                page=self._page,
                x=_clamp((point.x() - paper.x()) / scale - width / 2, 0, page_width - width),
                y=_clamp((point.y() - paper.y()) / scale - height / 2, 0, page_height - height),
                width=width,
                height=height,
            )
        )
        self.placed.emit()
        self.update()

    def mouseMoveEvent(self, event) -> None:
        if self._dragging is None:
            return
        spot, mode, start, original = self._dragging
        scale = self._scale()
        page_width, page_height = self._page_size
        dx = (event.position().toPoint().x() - start.x()) / scale
        dy = (event.position().toPoint().y() - start.y()) / scale

        if mode == "move":
            spot.x = _clamp(original.x + dx, 0, page_width - spot.width)
            spot.y = _clamp(original.y + dy, 0, page_height - spot.height)
        else:
            # Resizing keeps the ink's proportions: a stretched signature reads
            # as a forgery even when it is not one.
            width = _clamp(original.width + dx, MIN_WIDTH, page_width - spot.x)
            spot.width = width
            spot.height = width / max(self._pad.ratio(), 0.05)
            if spot.y + spot.height > page_height:
                spot.height = page_height - spot.y
                spot.width = spot.height * self._pad.ratio()
        self.update()

    def mouseReleaseEvent(self, event) -> None:
        self._dragging = None
        self.setCursor(Qt.ArrowCursor)

    def mouseDoubleClickEvent(self, event) -> None:
        """Double-click a signature to take it off again."""
        point = event.position().toPoint()
        for spot in reversed([s for s in self.spots if s.page == self._page]):
            if self._box(spot).contains(point):
                self.spots.remove(spot)
                self.placed.emit()
                self.update()
                return

    # -- drawing --------------------------------------------------------------

    def paintEvent(self, event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        painter.setRenderHint(QPainter.SmoothPixmapTransform)
        painter.fillRect(self.rect(), QColor("#09090d"))

        if self._pixmap is None:
            painter.setPen(QColor("#80808c"))
            painter.drawText(self.rect(), Qt.AlignCenter, "The page will appear here")
            return

        paper = self._paper()
        painter.drawPixmap(paper.toRect(), self._pixmap)

        ink = self._pad.image()
        for spot in (s for s in self.spots if s.page == self._page):
            box = self._box(spot)
            if ink is not None:
                painter.drawImage(box, ink)
            painter.setPen(QPen(QColor("#ff4d5a"), 1, Qt.DashLine))
            painter.drawRect(box)
            painter.fillRect(
                QRectF(box.right() - 6, box.bottom() - 6, 12, 12), QColor("#ff4d5a")
            )


class SigningWindow(QMainWindow):
    """One PDF, one signature, as many places as it needs to go."""

    def __init__(self, source: str | None = None, parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle("DocShift · Sign a PDF")
        self.setMinimumSize(980, 620)
        self.setStyleSheet(APP_STYLE)
        self._source: Path | None = None
        self._sizes: tuple[tuple[float, float], ...] = ()
        self._page = 0
        self._thread: SigningThread | None = None
        self._result = None
        self._build_ui()
        if source:
            self.open_pdf(source)

    def _build_ui(self) -> None:
        root = QWidget()
        self.setCentralWidget(root)
        columns = QHBoxLayout(root)
        columns.setContentsMargins(20, 20, 20, 20)
        columns.setSpacing(18)

        # -- left: the signature ------------------------------------------
        left = QVBoxLayout()
        left.setSpacing(10)
        title = QLabel("Your signature")
        title.setObjectName("Title")
        left.addWidget(title)

        pens = QHBoxLayout()
        self.draw_btn = QPushButton("Draw")
        self.type_btn = QPushButton("Type")
        self.draw_btn.setCheckable(True)
        self.type_btn.setCheckable(True)
        self.draw_btn.setChecked(True)
        self.draw_btn.clicked.connect(lambda: self._set_pen("draw"))
        self.type_btn.clicked.connect(lambda: self._set_pen("type"))
        clear = QPushButton("Clear")
        clear.clicked.connect(self._clear_pad)
        pens.addWidget(self.draw_btn)
        pens.addWidget(self.type_btn)
        pens.addStretch(1)
        pens.addWidget(clear)
        left.addLayout(pens)

        self.pad = SignaturePad()
        self.pad.changed.connect(self._ink_changed)
        left.addWidget(self.pad)

        typed_row = QWidget()
        typed = QHBoxLayout(typed_row)
        typed.setContentsMargins(0, 0, 0, 0)
        self.typed = QLineEdit()
        self.typed.setPlaceholderText("Your name")
        self.typed.textChanged.connect(self._typed_changed)
        self.typeface = QComboBox()
        for label, _family in TYPEFACES:
            self.typeface.addItem(label)
        self.typeface.currentIndexChanged.connect(self._typed_changed)
        typed.addWidget(self.typed, 1)
        typed.addWidget(self.typeface)
        self.typed_row = typed_row
        typed_row.hide()
        left.addWidget(typed_row)

        hint = QLabel(
            "Click the page to put your signature there. Drag it about, drag the "
            "corner to resize, double-click to take it off."
        )
        hint.setObjectName("Subtitle")
        hint.setWordWrap(True)
        left.addWidget(hint)
        left.addStretch(1)

        note = QLabel(
            "This draws your signature into the page, the same as signing a "
            "printout and scanning it. It is not a certificate-based digital "
            "signature."
        )
        note.setObjectName("Status")
        note.setWordWrap(True)
        left.addWidget(note)
        columns.addLayout(left, 2)

        # -- right: the page ----------------------------------------------
        right = QVBoxLayout()
        right.setSpacing(10)

        picker = QHBoxLayout()
        self.file_label = QLabel("No PDF open")
        self.file_label.setObjectName("Subtitle")
        open_btn = QPushButton("Open a PDF")
        open_btn.clicked.connect(self.pick_pdf)
        picker.addWidget(self.file_label, 1)
        picker.addWidget(open_btn)
        right.addLayout(picker)

        self.sheet = PageSheet(self.pad)
        self.sheet.placed.connect(self._placed_changed)
        self.sheet.wants_ink.connect(
            lambda: self.status.setText("Draw or type your signature first.")
        )
        right.addWidget(self.sheet, 1)

        pager = QHBoxLayout()
        self.previous_btn = QPushButton("Previous")
        self.next_btn = QPushButton("Next")
        self.previous_btn.clicked.connect(lambda: self.show_page(self._page - 1))
        self.next_btn.clicked.connect(lambda: self.show_page(self._page + 1))
        self.page_label = QLabel("")
        self.page_label.setObjectName("Status")
        self.placed_label = QLabel("Nothing placed yet")
        self.placed_label.setObjectName("Status")
        pager.addWidget(self.previous_btn)
        pager.addWidget(self.page_label)
        pager.addWidget(self.next_btn)
        pager.addStretch(1)
        pager.addWidget(self.placed_label)
        right.addLayout(pager)

        bottom = QHBoxLayout()
        self.status = QLabel("Open a PDF to sign.")
        self.status.setObjectName("Status")
        self.sign_btn = QPushButton("Sign and save")
        self.sign_btn.setObjectName("ConvertButton")
        self.sign_btn.setEnabled(False)
        self.sign_btn.clicked.connect(self.sign_now)
        bottom.addWidget(self.status, 1)
        bottom.addWidget(self.sign_btn)
        right.addLayout(bottom)
        columns.addLayout(right, 3)

        self._update_pager()

    # -- the PDF --------------------------------------------------------------

    def pick_pdf(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "Select a PDF", "", "PDF files (*.pdf)")
        if path:
            self.open_pdf(path)

    def open_pdf(self, path: str) -> None:
        try:
            sizes = page_sizes(path)
        except ConversionError as exc:
            QMessageBox.critical(self, "Error", str(exc))
            return
        self._source = Path(path)
        self._sizes = sizes
        self.sheet.spots = []
        self.file_label.setText(self._source.name)
        self.status.setText("Draw or type your signature, then click the page.")
        self.show_page(0)
        self._placed_changed()

    def show_page(self, index: int) -> None:
        if self._source is None or not self._sizes:
            return
        self._page = max(0, min(index, len(self._sizes) - 1))
        try:
            png = render_page(self._source, self._page, PREVIEW_DPI)
        except ConversionError as exc:
            QMessageBox.critical(self, "Error", str(exc))
            return
        pixmap = QPixmap()
        pixmap.loadFromData(png, "PNG")
        self.sheet.show_page(self._page, pixmap, self._sizes[self._page])
        self._update_pager()

    def _update_pager(self) -> None:
        total = len(self._sizes)
        self.page_label.setText(f"Page {self._page + 1} of {total}" if total else "")
        self.previous_btn.setEnabled(total > 1 and self._page > 0)
        self.next_btn.setEnabled(total > 1 and self._page < total - 1)

    # -- the signature --------------------------------------------------------

    def _set_pen(self, which: str) -> None:
        self.draw_btn.setChecked(which == "draw")
        self.type_btn.setChecked(which == "type")
        self.typed_row.setVisible(which == "type")
        self.pad.clear()
        if which == "type":
            self._typed_changed()
            self.typed.setFocus()

    def _clear_pad(self) -> None:
        self.typed.clear()
        self.pad.clear()

    def _typed_changed(self) -> None:
        if not self.typed_row.isVisible():
            return
        _label, family = TYPEFACES[max(0, self.typeface.currentIndex())]
        self.pad.set_typed(self.typed.text(), family)

    def _ink_changed(self) -> None:
        self.sheet.update()

    def _placed_changed(self) -> None:
        count = len(self.sheet.spots)
        self.placed_label.setText(
            f"{count} signature{'' if count == 1 else 's'} placed" if count else "Nothing placed yet"
        )
        self.sign_btn.setEnabled(bool(count) and self._thread is None)

    # -- signing --------------------------------------------------------------

    def sign_now(self) -> None:
        if self._thread is not None or self._source is None or not self.sheet.spots:
            return
        signature = self.pad.png()
        if not signature:
            self.status.setText("Draw or type your signature first.")
            return

        self.sign_btn.setEnabled(False)
        self.status.setText("Signing...")
        thread = SigningThread(self._source, signature, list(self.sheet.spots), None, self)
        thread.succeeded.connect(self._keep)
        thread.failed.connect(self._keep)
        thread.finished.connect(self._finished)
        self._thread = thread
        thread.start()

    @Slot(object)
    def _keep(self, outcome) -> None:
        self._result = outcome

    @Slot()
    def _finished(self) -> None:
        thread, self._thread = self._thread, None
        if thread is not None:
            thread.wait()
            thread.deleteLater()
        outcome, self._result = self._result, None
        self._placed_changed()

        if isinstance(outcome, str):
            self.status.setText("Signing failed.")
            QMessageBox.critical(self, "Error", outcome)
            return
        if outcome is None:
            self.status.setText("The signing stopped without saying why.")
            return

        self.status.setText(f"Saved: {outcome.output.name}")
        told = [f"Saved:\n{outcome.output}", *outcome.notes]
        if outcome.notes:
            QMessageBox.warning(self, "Signed, with a caveat", "\n\n".join(told))
        else:
            QMessageBox.information(self, "Signed", told[0])

    def closeEvent(self, event) -> None:
        if self._thread is not None:
            # Quitting under a running thread aborts the process mid-write.
            self.status.setText("Finishing the signing, then closing...")
            self._thread.wait()
        super().closeEvent(event)


def _clamp(value: float, low: float, high: float) -> float:
    return max(low, min(value, max(low, high)))
