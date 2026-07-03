"""py2app build script for beam (BEAM).

Usage (inside the project virtualenv that holds pywebview):

    .venv/bin/python -m pip install py2app
    .venv/bin/python packaging/setup.py py2app # full build -> dist/BEAM.app

For quick iteration use alias mode, which symlinks the source instead of copying
(builds in seconds, but only runs on this machine and isn't distributable):

    .venv/bin/python packaging/setup.py py2app -A

Then launch the result:

    open dist/BEAM.app
"""

from pathlib import Path
import sys

from setuptools import setup

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

APP = [str(ROOT / "packaging" / "beam_app.py")]

# Bundled into Contents/Resources; gui.html_path() reads it via $RESOURCEPATH.
RESOURCES = [str(ROOT / "beam" / "resources" / "beam.html")]

OPTIONS = {
    # Carbon argv emulation breaks pywebview's run loop — keep it off and read
    # sys.argv directly (gui.main filters the Finder "-psn" arg itself).
    "argv_emulation": False,
    # pywebview imports its platform backend (webview.platforms.cocoa) dynamically,
    # so ship the whole package; ditto beam so every submodule is present.
    "packages": ["webview", "beam"],
    # pyobjc frameworks + pywebview's pure-Python deps that modulegraph can miss.
    "includes": [
        "objc",
        "Foundation",
        "AppKit",
        "WebKit",
        "Quartz",
        "Security",
        "UniformTypeIdentifiers",
        "PyObjCTools",
        "bottle",
        "proxy_tools",
    ],
    "resources": RESOURCES,
    "plist": {
        # Finder/LaunchServices starts the bundle with a "C" (ASCII) locale, so any
        # locale-default file read/write of Chinese session data would crash. Force
        # the embedded interpreter into UTF-8 mode for every launch via LaunchServices.
        "LSEnvironment": {"PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8"},
        "CFBundleName": "BEAM",
        "CFBundleDisplayName": "BEAM",
        "CFBundleIdentifier": "com.beam.app",
        "CFBundleVersion": "0.1.1",
        "CFBundleShortVersionString": "0.1.1",
        "NSHighResolutionCapable": True,
        # focus_on_launch's fallback drives System Events via osascript to pull the
        # window forward; macOS shows this string on the one-time automation prompt.
        "NSAppleEventsUsageDescription": "beam brings its panel to the front when launched.",
    },
    "iconfile": str(ROOT / "assets" / "BEAM.icns"),
}

setup(
    app=APP,
    name="BEAM",
    options={"py2app": OPTIONS},
    setup_requires=["py2app"],
)
