# Third-party software in The Ex-Files

The Ex-Files is licensed under the Apache License 2.0. The desktop builds include the
following separate programs and libraries, each under its own licence.

| Component | Used for | Licence | Source |
|---|---|---|---|
| Siegfried (`sf`) and its PRONOM signature file | File format identification | Apache-2.0 | https://github.com/richardlehane/siegfried |
| Tesseract OCR and its English language data | Reading text from scanned documents | Apache-2.0 | https://github.com/tesseract-ocr/tesseract |
| Tesseract's supporting libraries (Leptonica, image codecs) | Used by Tesseract | BSD-style / permissive (see their notices) | https://github.com/DanBloomberg/leptonica |
| FFmpeg, supplied by the imageio-ffmpeg package | Audio waveforms and video frames | FFmpeg is LGPL/GPL depending on build; shipped as a separate, unmodified program and run as a separate process | https://ffmpeg.org, https://github.com/imageio/imageio-ffmpeg |
| PDFium, via pypdfium2 | Rendering PDF pages | BSD-3-Clause / Apache-2.0 | https://github.com/pypdfium2-team/pypdfium2 |
| Special Elite typeface (Astigmatic) | App title | Apache-2.0 | https://fonts.google.com/specimen/Special+Elite |
| Python, FastAPI, Starlette, Uvicorn, SQLAlchemy, Jinja2, Pillow, pypdf and their dependencies | The app itself | PSF / MIT / BSD / HPND | https://pypi.org |

FFmpeg's source code is available from https://ffmpeg.org/download.html; the exact builds
used are described at https://github.com/imageio/imageio-binaries.

LibreOffice is not included. If it is installed on the computer, The Ex-Files will use it
for previews of Word, Excel and PowerPoint files.
