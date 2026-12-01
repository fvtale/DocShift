"""DocShift: free document conversion and signing, on your own machine.

PDF to Word, Word to PDF, and your signature onto a PDF. Nothing is uploaded
anywhere: the file is read and the new one written locally.

  core/     the engines -- no Qt, so they run without a display
  gui/      the windows, the only package that imports Qt
  cli.py    the same jobs from a terminal, and what CI drives

`python -m docshift` opens the window; `python -m docshift report.pdf` converts
from the terminal, and `--sign-with` signs there too.
"""

__version__ = "0.3.0"
