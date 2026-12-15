from tmk import window


def test_finds_chromium_on_path_and_in_platform_application_folders(tmp_path):
    assert window.find_browser(system="linux", which=lambda name: "/usr/bin/chromium" if name == "chromium" else None) == "/usr/bin/chromium"

    mac_home = tmp_path / "mac"
    mac = mac_home / "Applications" / "Google Chrome.app" / "Contents" / "MacOS" / "Google Chrome"
    mac.parent.mkdir(parents=True)
    mac.touch()
    assert window.find_browser(system="darwin", which=lambda _: None, environ={"HOME": str(mac_home)}) == str(mac)

    windows_root = tmp_path / "Program Files"
    edge = windows_root / "Microsoft" / "Edge" / "Application" / "msedge.exe"
    edge.parent.mkdir(parents=True)
    edge.touch()
    assert window.find_browser(system="win32", which=lambda _: None, environ={"PROGRAMFILES": str(windows_root)}) == str(edge)


def test_app_mode_argv_uses_a_dedicated_profile_and_window_size(tmp_path):
    assert window.app_argv("/usr/bin/chromium", "http://127.0.0.1:8765/desk/#token=x", tmp_path / "browser-app") == [
        "/usr/bin/chromium", "--app=http://127.0.0.1:8765/desk/#token=x", f"--user-data-dir={tmp_path / 'browser-app'}", "--window-size=1280,900"
    ]


def test_launch_uses_app_mode_or_falls_back_to_a_tab(tmp_path, monkeypatch):
    monkeypatch.setattr(window, "find_browser", lambda **_: "/usr/bin/chromium")
    launched = []
    monkeypatch.setattr(window.subprocess, "Popen", lambda argv, **kw: launched.append((argv, kw)))
    assert window.open_window("http://127.0.0.1/app", tmp_path, system="linux", environ={"DISPLAY": ":1"}) == ("app", "")
    assert launched[0][0][1] == "--app=http://127.0.0.1/app"
    assert launched[0][1]["stdin"] == window.subprocess.DEVNULL
    assert (tmp_path / "browser-app").is_dir()

    monkeypatch.setattr(window, "find_browser", lambda **_: None)
    monkeypatch.setattr(window.webbrowser, "open", lambda url: url.endswith("/app"))
    assert window.open_window("http://127.0.0.1/app", tmp_path, system="linux", environ={"DISPLAY": ":1"}) == (
        "tab", "no Chromium-family browser was found")


def test_launch_reports_no_display_without_trying_a_browser(tmp_path, monkeypatch):
    opened = []
    monkeypatch.setattr(window.webbrowser, "open", lambda url: opened.append(url) or True)
    assert window.open_window("http://127.0.0.1/app", tmp_path, system="linux", environ={}) == (
        "none", "no graphical display is available")
    assert opened == []
