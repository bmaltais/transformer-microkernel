"""Open the local web UI in Chromium app mode when a graphical browser is available."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import webbrowser
from pathlib import Path


_BROWSERS = {
    "linux": ("chromium", "chromium-browser", "google-chrome", "google-chrome-stable", "microsoft-edge", "microsoft-edge-stable",
              "brave-browser"),
    "darwin": ("chromium", "google-chrome", "microsoft-edge", "brave-browser"),
    "win32": ("chrome.exe", "msedge.exe", "brave.exe", "chromium.exe"),
}
_MAC_APPS = (
    ("Chromium.app", "Contents/MacOS/Chromium"),
    ("Google Chrome.app", "Contents/MacOS/Google Chrome"),
    ("Microsoft Edge.app", "Contents/MacOS/Microsoft Edge"),
    ("Brave Browser.app", "Contents/MacOS/Brave Browser"),
)
_WINDOW_APPS = (
    ("Google", "Chrome", "Application", "chrome.exe"),
    ("Microsoft", "Edge", "Application", "msedge.exe"),
    ("BraveSoftware", "Brave-Browser", "Application", "brave.exe"),
    ("Chromium", "Application", "chrome.exe"),
)


def find_browser(system=None, which=None, environ=None):
    """Find a Chromium-family executable on PATH or in its usual application folders."""
    system = sys.platform if system is None else system
    which = shutil.which if which is None else which
    environ = os.environ if environ is None else environ
    family = "win32" if system.startswith("win") else system
    for name in _BROWSERS.get(family, _BROWSERS["linux"]):
        if found := which(name):
            return found

    if family == "darwin":
        home = Path(environ.get("HOME", str(Path.home())))
        for root in (Path("/Applications"), home / "Applications"):
            for app, binary in _MAC_APPS:
                path = root / app / binary
                if path.is_file():
                    return str(path)
    elif family == "win32":
        roots = [Path(environ[k]) for k in ("PROGRAMFILES", "PROGRAMFILES(X86)", "LOCALAPPDATA") if environ.get(k)]
        for root in roots:
            for parts in _WINDOW_APPS:
                path = root.joinpath(*parts)
                if path.is_file():
                    return str(path)
    return None


def app_argv(browser, url, profile):
    """The isolated Chromium app window, with a useful default size."""
    return [browser, f"--app={url}", f"--user-data-dir={profile}", "--window-size=1280,900"]


def _has_display(system, environ):
    return not system.startswith("linux") or bool(environ.get("DISPLAY") or environ.get("WAYLAND_DISPLAY"))


def open_window(url, state_dir, fallback=True, system=None, environ=None):
    """Open in app mode, falling back to the default browser tab; return (mode, reason)."""
    system = sys.platform if system is None else system
    environ = os.environ if environ is None else environ
    if not _has_display(system, environ):
        return "none", "no graphical display is available"

    browser = find_browser(system=system, environ=environ)
    reason = "no Chromium-family browser was found"
    if browser:
        try:
            profile = Path(state_dir) / "browser-app"
            profile.mkdir(mode=0o700, parents=True, exist_ok=True)
            subprocess.Popen(app_argv(browser, url, profile), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            return "app", ""
        except OSError as e:
            reason = f"could not start {Path(browser).name}: {e.strerror or e}"

    if fallback:
        try:
            if webbrowser.open(url):
                return "tab", reason
        except (OSError, webbrowser.Error) as e:
            reason = f"{reason}; could not open the default browser: {e}"
    return "none", reason
