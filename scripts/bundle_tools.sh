#!/usr/bin/env bash
# Collect Siegfried and Tesseract for bundling into the desktop app.
# Runs on the GitHub build machines (Windows via Git Bash, macOS). Output: build-tools/
#   build-tools/siegfried/   sf + default.sig (PRONOM signatures)
#   build-tools/tesseract/   tesseract + its libraries + tessdata (English)
# Requires: Go (>= the version Siegfried needs), and Homebrew (macOS) or Chocolatey (Windows).
set -euo pipefail
OUT="${1:-build-tools}"
rm -rf "$OUT"; mkdir -p "$OUT/siegfried" "$OUT/tesseract"

case "$(uname -s)" in
  MINGW*|MSYS*|CYGWIN*) OS=windows; EXE=.exe ;;
  Darwin)               OS=mac;     EXE=    ;;
  *)                    OS=linux;   EXE=    ;;
esac
echo "== Bundling helper programs for $OS"

# ---------- Siegfried (Apache-2.0): built from source, native for this machine ----------
go install github.com/richardlehane/siegfried/cmd/sf@latest
GOBIN="$(go env GOPATH)/bin"
cp "$GOBIN/sf$EXE" "$OUT/siegfried/"
if ! "$OUT/siegfried/sf$EXE" -home "$OUT/siegfried" -update; then
  echo "sf -update failed; fetching the signature file from the GitHub release instead"
  VER="$(go list -m -f '{{.Version}}' github.com/richardlehane/siegfried@latest)"   # e.g. v1.11.9
  DATA="data_$(echo "${VER#v}" | tr . -).zip"
  curl -fsSL -o /tmp/sfdata.zip "https://github.com/richardlehane/siegfried/releases/download/$VER/$DATA"
  unzip -o -q /tmp/sfdata.zip -d /tmp/sfdata
  cp /tmp/sfdata/siegfried/default.sig "$OUT/siegfried/"
fi
test -s "$OUT/siegfried/default.sig"
"$OUT/siegfried/sf$EXE" -home "$OUT/siegfried" -version

# ---------- Tesseract (Apache-2.0) ----------
if [ "$OS" = windows ]; then
  choco install -y tesseract --no-progress
  SRC="/c/Program Files/Tesseract-OCR"
  cp -r "$SRC"/. "$OUT/tesseract/"
  rm -rf "$OUT/tesseract/doc" "$OUT/tesseract/"*uninstall* || true
  find "$OUT/tesseract/tessdata" -maxdepth 1 -name '*.traineddata' ! -name 'eng.*' ! -name 'osd.*' -delete || true
elif [ "$OS" = mac ]; then
  brew install tesseract dylibbundler
  PREFIX="$(brew --prefix tesseract)"
  cp "$PREFIX/bin/tesseract" "$OUT/tesseract/"
  chmod u+w "$OUT/tesseract/tesseract"
  # copy the libraries it needs alongside it and point it at them
  dylibbundler -od -b -cd -x "$OUT/tesseract/tesseract" -d "$OUT/tesseract/libs" -p @executable_path/libs/
  mkdir -p "$OUT/tesseract/tessdata"
  cp "$PREFIX/share/tessdata/eng.traineddata" "$PREFIX/share/tessdata/osd.traineddata" "$OUT/tesseract/tessdata/"
  # Apple Silicon refuses to run modified binaries unless they're (ad-hoc) signed
  codesign --force -s - "$OUT/tesseract/libs/"*.dylib "$OUT/tesseract/tesseract" "$OUT/siegfried/sf"
else
  echo "Linux: use the system's tesseract (apt install tesseract-ocr)"
fi

TESSDATA_PREFIX="$OUT/tesseract/tessdata" "$OUT/tesseract/tesseract$EXE" --version 2>&1 | head -1 || true
du -sh "$OUT"/* || true
