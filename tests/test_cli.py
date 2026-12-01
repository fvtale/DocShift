"""Tests for the command line and the entry point.

CI drives the finished DocShift.exe through this command line, so its contract
-- the exit codes, and exactly one DOCX path per line on stdout -- is pinned
here.
"""

from __future__ import annotations

import sys

import pytest

from docshift import __main__ as entry
from docshift import __version__
from docshift.cli import main


class TestConverting:
    def test_prints_the_path_of_the_docx_and_nothing_else(self, make_pdf, tmp_path, capsys):
        pdf = make_pdf(tmp_path / "report.pdf")
        assert main([str(pdf)]) == 0
        assert capsys.readouterr().out == f"{tmp_path / 'report.docx'}\n"

    def test_output_folder(self, make_pdf, tmp_path):
        pdf = make_pdf(tmp_path / "report.pdf")
        assert main([str(pdf), "--output", str(tmp_path / "out")]) == 0
        assert (tmp_path / "out" / "report.docx").exists()

    def test_keeps_going_past_a_bad_file(self, make_pdf, tmp_path, capsys):
        bad = tmp_path / "bad.pdf"
        bad.write_text("not a pdf")
        good = make_pdf(tmp_path / "good.pdf")
        assert main([str(bad), str(good)]) == 1
        captured = capsys.readouterr()
        assert captured.out == f"{tmp_path / 'good.docx'}\n"
        assert "bad.pdf is not a PDF or a Word document." in captured.err

    def test_never_overwrites_unless_told(self, make_pdf, tmp_path, capsys):
        pdf = make_pdf(tmp_path / "report.pdf")
        (tmp_path / "report.docx").write_text("keep me")

        assert main([str(pdf)]) == 0
        assert capsys.readouterr().out == f"{tmp_path / 'report (1).docx'}\n"
        assert (tmp_path / "report.docx").read_text() == "keep me"

        assert main([str(pdf), "--overwrite"]) == 0
        assert capsys.readouterr().out == f"{tmp_path / 'report.docx'}\n"
        assert (tmp_path / "report.docx").read_bytes()[:2] == b"PK"

    def test_warns_about_missing_pages(self, make_pdf, break_pages, tmp_path, capsys):
        pdf = make_pdf(tmp_path / "report.pdf", ["one", "two", "three"])
        break_pages(2)
        assert main([str(pdf)]) == 0
        err = capsys.readouterr().err
        assert "page 2 of" in err
        assert "is missing from report.docx" in err


class TestUsage:
    def test_version(self, capsys):
        with pytest.raises(SystemExit) as exit_:
            main(["--version"])
        assert exit_.value.code == 0
        assert capsys.readouterr().out.strip() == f"docshift {__version__}"

    def test_options_without_a_file_are_a_usage_error(self):
        with pytest.raises(SystemExit) as exit_:
            main(["--overwrite"])
        assert exit_.value.code == 2


class TestEntryPoint:
    """docshift/__main__.py decides between the window and the command line."""

    def test_arguments_mean_the_command_line(self, make_pdf, tmp_path, capsys):
        pdf = make_pdf(tmp_path / "report.pdf")
        assert entry.main([str(pdf)]) == 0
        assert capsys.readouterr().out == f"{tmp_path / 'report.docx'}\n"

    def test_a_file_from_explorer_opens_the_window(self, monkeypatch):
        # DocShift.exe has no console, so Python gives it no stdout.
        monkeypatch.setattr(sys, "stdout", None)
        assert entry.opened_from_explorer([r"C:\Users\me\report.pdf"])

    def test_several_dropped_files_open_the_window_too(self, monkeypatch):
        # Otherwise they would be converted with nothing on screen to say so.
        monkeypatch.setattr(sys, "stdout", None)
        assert entry.opened_from_explorer([r"C:\a.pdf", r"C:\b.pdf"])

    def test_options_still_mean_the_command_line_without_a_console(self, monkeypatch):
        monkeypatch.setattr(sys, "stdout", None)
        assert not entry.opened_from_explorer(["report.pdf", "--output", "out"])
        assert not entry.opened_from_explorer(["--version"])

    def test_in_a_terminal_a_file_is_the_command_line(self):
        assert not entry.opened_from_explorer(["report.pdf"])


class TestSigning:
    def test_it_signs_and_prints_the_path(self, make_pdf, signature_png, tmp_path, capsys):
        pdf = make_pdf(tmp_path / "contract.pdf")
        ink = tmp_path / "signature.png"
        ink.write_bytes(signature_png())

        assert main([str(pdf), "--sign-with", str(ink)]) == 0
        assert capsys.readouterr().out == f"{tmp_path / 'contract (signed).pdf'}\n"
        assert (tmp_path / "contract (signed).pdf").exists()

    def test_without_a_position_it_goes_near_the_bottom_left(
        self, make_pdf, signature_png, read_pdf, tmp_path
    ):
        """The default has to follow the paper, not a fixed guess."""
        import pymupdf

        pdf = make_pdf(tmp_path / "contract.pdf")
        ink = tmp_path / "signature.png"
        ink.write_bytes(signature_png())
        assert main([str(pdf), "--sign-with", str(ink)]) == 0

        with pymupdf.open(str(tmp_path / "contract (signed).pdf")) as document:
            page = document[0]
            height = page.rect.height
            spots = [rect for xref, *_ in page.get_images() for rect in page.get_image_rects(xref)]
        assert spots, "nothing was drawn"
        assert spots[0].x0 < 120, "not near the left edge"
        assert spots[0].y1 > height - 160, "not near the bottom"

    def test_an_explicit_position_is_used(self, make_pdf, signature_png, tmp_path):
        import pymupdf

        pdf = make_pdf(tmp_path / "contract.pdf", ["First page", "Second page"])
        ink = tmp_path / "signature.png"
        ink.write_bytes(signature_png())
        assert main([str(pdf), "--sign-with", str(ink), "--page", "2",
                     "--at", "120,300", "--size", "150x50"]) == 0

        with pymupdf.open(str(tmp_path / "contract (signed).pdf")) as document:
            assert not document[0].get_images(), "page 1 should be untouched"
            spots = [
                rect for xref, *_ in document[1].get_images()
                for rect in document[1].get_image_rects(xref)
            ]
        assert spots and abs(spots[0].x0 - 120) < 3 and abs(spots[0].y0 - 300) < 3

    def test_a_missing_signature_file_is_a_usage_error(self, make_pdf, tmp_path):
        pdf = make_pdf(tmp_path / "contract.pdf")
        with pytest.raises(SystemExit) as exit_:
            main([str(pdf), "--sign-with", str(tmp_path / "nowhere.png")])
        assert exit_.value.code == 2

    def test_a_nonsense_size_is_a_usage_error(self, make_pdf, signature_png, tmp_path):
        pdf = make_pdf(tmp_path / "contract.pdf")
        ink = tmp_path / "signature.png"
        ink.write_bytes(signature_png())
        with pytest.raises(SystemExit) as exit_:
            main([str(pdf), "--sign-with", str(ink), "--size", "huge"])
        assert exit_.value.code == 2

    def test_placement_options_need_a_signature(self, make_pdf, tmp_path):
        pdf = make_pdf(tmp_path / "contract.pdf")
        with pytest.raises(SystemExit) as exit_:
            main([str(pdf), "--at", "10,10"])
        assert exit_.value.code == 2

    def test_a_word_document_is_refused(self, make_docx, signature_png, tmp_path, capsys):
        letter = make_docx(tmp_path / "letter.docx")
        ink = tmp_path / "signature.png"
        ink.write_bytes(signature_png())
        assert main([str(letter), "--sign-with", str(ink)]) == 1
        assert "Only PDFs can be signed." in capsys.readouterr().err


class TestDoctor:
    """What a packaged build runs to prove it has all its pieces."""

    def test_it_finds_everything_in_a_working_install(self, capsys):
        assert main(["--doctor"]) == 0
        printed = capsys.readouterr().out
        for piece in ("PDF to DOCX", "DOCX to PDF", "Signing", "The signing window"):
            assert f"{piece}: present" in printed, piece

    def test_it_reports_a_missing_piece(self, monkeypatch, capsys):
        import importlib

        real = importlib.import_module

        def missing(name, *args, **kwargs):
            if name == "docshift.core.sign":
                raise ImportError("no module named docshift.core.sign")
            return real(name, *args, **kwargs)

        monkeypatch.setattr("docshift.cli.importlib.import_module", missing)
        assert main(["--doctor"]) == 1
        assert "Signing is MISSING" in capsys.readouterr().err
