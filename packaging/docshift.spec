# -*- mode: python ; coding: utf-8 -*-
#
# PyInstaller recipe for DocShift.exe: one file, no console window.
#
# Run from the repository root:
#
#     pyinstaller --noconfirm --clean packaging/docshift.spec
#
# CI does exactly this on every push -- see the DocShift.exe job in
# .github/workflows/ci.yml -- and that is where the downloadable .exe comes from.
#
# PyInstaller's own hooks decide what to bundle. The first version of this file
# called collect_all() on PySide6, which carries every Qt module -- WebEngine,
# QML, 3D -- into an app that uses three of them.

from pathlib import Path

ROOT = Path(SPECPATH).parent
ICON = ROOT / "docshift" / "gui" / "docshift.ico"

a = Analysis(
    [str(ROOT / "docshift" / "__main__.py")],
    pathex=[str(ROOT)],
    # docshift/gui/app.py loads the icon from beside itself, so it goes in
    # the same place inside the .exe.
    datas=[(str(ICON), "docshift/gui")],
    # Everything DocShift reaches for at run time rather than on the way in.
    # PyInstaller reads the code without running it, so none of these are
    # visible to it, and leaving one out builds a perfectly happy .exe that
    # cannot do the thing:
    #
    #   core/pdf_to_docx, core/docx_to_pdf  convert.py imports the engines by
    #     name through importlib, so converting one way never loads the other
    #     way's libraries.
    #   core/sign  reached the same way from the signing window and the CLI.
    #   gui/signing  window.py imports it only when someone asks to sign, so
    #     opening the app does not pay for a window most runs never show.
    hiddenimports=[
        "docshift.core.pdf_to_docx",
        "docshift.core.docx_to_pdf",
        "docshift.core.sign",
        "docshift.gui.signing",
    ],
    # pdf2docx ships a Tk interface of its own that DocShift never opens.
    # Without this, Tcl/Tk rides along in every download.
    #
    # pymupdf.layout is PyMuPDF 2's document-layout analyser. DocShift never
    # calls it -- pdf2docx does its own layout analysis with OpenCV, and
    # neither the signing nor the Word drawing has any use for it -- and
    # `import pymupdf` does not pull it in, so it can go.
    excludes=["tkinter", "pdf2docx.gui", "pymupdf.layout"],
)

# Two large libraries DocShift never loads. OpenCV's FFmpeg plugin reads and
# writes video; pdf2docx only runs OpenCV on still images of a page. Qt's
# opengl32sw.dll is a software OpenGL fallback, and a widgets app never draws
# with OpenGL. Together they were 51 MB of a 295 MB bundle -- unpacked again on
# every launch, since a one-file .exe extracts itself each time it starts.
# packaging/smoke_test.py drives the .exe through pdf2docx's OpenCV code to
# prove nothing needed went with them.
UNUSED = ("opencv_videoio_ffmpeg", "opengl32sw")
a.binaries = [entry for entry in a.binaries if not Path(entry[0]).name.startswith(UNUSED)]

# The layout analyser's weight is not its code but the machine learning models
# beside it: ONNX files and their resources, 51 MB, collected as data by
# PyMuPDF's own PyInstaller hook and so untouched by the exclude above.
# Leaving them in made the download 145.2 MB instead of 98.4, for a feature
# nothing here calls. The smoke test converts and signs real files with what
# remains, which is how we know the models were not load-bearing.
a.datas = [
    entry for entry in a.datas if not Path(entry[0]).as_posix().startswith("pymupdf/layout/")
]

pyz = PYZ(a.pure)
exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name="DocShift",
    console=False,
    icon=str(ICON),
    # UPX-packed Qt DLLs are a known source of crashes and of antivirus false
    # positives. The download is a little larger, and it opens.
    upx=False,
)
