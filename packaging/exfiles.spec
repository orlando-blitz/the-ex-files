# PyInstaller spec for The Ex-Files desktop app.
# Build:  pyinstaller packaging/exfiles.spec   (from the repository root)
# Output: dist/The-Ex-Files/ (Windows/Linux, a portable folder; runs without admin rights)
#         dist/The Ex-Files.app (macOS)
# Tesseract and Siegfried are added afterwards by scripts/bundle_tools.sh (see the build workflow).
import sys
from pathlib import Path
from PyInstaller.utils.hooks import collect_all, collect_data_files, collect_submodules

root = Path(SPECPATH).parent
datas = [(str(root / "exfiles" / "templates"), "exfiles/templates"),
         (str(root / "exfiles" / "static"), "exfiles/static"),
         (str(root / "exfiles" / "default_config.toml"), "exfiles"),
         (str(root / "THIRD-PARTY-NOTICES.md"), ".")]
binaries, hidden = [], collect_submodules("uvicorn") + ["exfiles.app"]
datas += collect_data_files("imageio_ffmpeg", include_py_files=False)  # ships its own ffmpeg
for pkg in ("pypdfium2", "pypdfium2_raw"):                               # built-in PDF renderer
    d, b, h = collect_all(pkg)
    datas += d; binaries += b; hidden += h

a = Analysis([str(root / "packaging" / "launcher.py")], pathex=[str(root)],
             datas=datas, binaries=binaries, hiddenimports=hidden)
pyz = PYZ(a.pure)
exe = EXE(pyz, a.scripts, [], exclude_binaries=True, name="The-Ex-Files", console=True)
coll = COLLECT(exe, a.binaries, a.datas, name="The-Ex-Files")
if sys.platform == "darwin":
    app = BUNDLE(coll, name="The Ex-Files.app", bundle_identifier="org.exfiles.app",
                 info_plist={"CFBundleShortVersionString": "0.4.0", "LSMinimumSystemVersion": "11.0"})
