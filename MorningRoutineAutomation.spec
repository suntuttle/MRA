import json
import os
from pathlib import Path

from PyInstaller.utils.hooks import collect_data_files, collect_submodules
import playwright

project = Path(SPECPATH)
browser_metadata = Path(playwright.__file__).parent / "driver" / "package" / "browsers.json"
installed = Path(os.environ["USERPROFILE"]) / "AppData" / "Local" / "ms-playwright"
data = [
    (str(project / "config.example.yaml"), "."),
    (str(project / "scheduler_setup.ps1"), "."),
    (str(project / "assets" / "mra.ico"), "assets"),
]
if os.environ.get("MRA_MANAGED") == "1":
    if os.environ.get("MRA_TRANSFER_BUNDLE"):
        raise RuntimeError("Public managed builds must never embed account transfer bundles")
    data.append((str(project / "assets" / "updater-enabled.flag"), "."))
if os.environ.get("MRA_TRANSFER_BUNDLE"):
    transfer_bundle = Path(os.environ["MRA_TRANSFER_BUNDLE"])
    if not transfer_bundle.is_file():
        raise RuntimeError("Encrypted transfer bundle missing")
    data.append((str(transfer_bundle), "."))
if os.environ.get("MRA_CHROME_ONLY") == "1":
    data.append((str(project / "assets" / "chrome-only.flag"), "."))
for browser in ([] if os.environ.get("MRA_CHROME_ONLY") == "1" else json.loads(browser_metadata.read_text(encoding="utf-8"))["browsers"]):
    if browser["name"] in {"chromium", "chromium-headless-shell", "ffmpeg", "winldd"}:
        name = browser["name"].replace("-", "_") + "-" + browser["revision"]
        if browser["name"] == "winldd":
            name = "winldd-" + browser["revision"]
        if browser["name"] == "chromium":
            name = "chromium-" + browser["revision"]
        folder = installed / name
        if not folder.is_dir():
            raise RuntimeError("Bundled browser directory missing " + str(folder))
        data.append((str(folder), "browsers/" + name))
data += collect_data_files("playwright")
data += collect_data_files("googleapiclient", includes=["discovery_cache/documents/sheets.v4.json"])

analysis = Analysis(
    [str(project / "launcher.py")],
    pathex=[str(project)],
    binaries=[],
    datas=data,
    hiddenimports=collect_submodules("google.auth") + collect_submodules("google.oauth2"),
    hookspath=[],
    runtime_hooks=[],
    excludes=["PySide6.QtWebEngineCore", "PySide6.QtWebEngineWidgets", "PySide6.QtPdf",
              "PySide6.QtQml", "PySide6.QtQuick", "pandas", "numpy", "pytest"],
    noarchive=False,
)
archive = PYZ(analysis.pure)
if os.environ.get("MRA_ONEFILE") == "1":
    exe = EXE(
        archive, analysis.scripts, analysis.binaries, analysis.datas, [],
        name="MRA", console=False, debug=False, strip=False, upx=False,
        icon=str(project / "assets" / "mra.ico"),
    )
else:
    exe = EXE(
        archive, analysis.scripts, [], exclude_binaries=True,
        name="MorningRoutineAutomation", console=False, debug=False, strip=False, upx=False,
        icon=str(project / "assets" / "mra.ico"),
    )
    bundle = COLLECT(
        exe, analysis.binaries, analysis.datas, strip=False, upx=False,
        name="MorningRoutineAutomation",
    )
