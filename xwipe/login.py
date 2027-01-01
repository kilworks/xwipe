"""Sign in to X in a browser window of our own, then read that session's cookies.

The window runs on a throwaway profile inside XWipe's data folder, never on the
person's usual profile. The password is typed on x.com and is never read here:
only the cookies of x.com are. The debugging port is random, listens on 127.0.0.1
and closes with the window; the profile is deleted right after.

Launch flags, port choice and shutdown order adapted from gemini-notebook-mcp-cli
(Jacob Ben-David, MIT): https://github.com/jacob-bd/gemini-notebook-mcp-cli
"""
from __future__ import annotations

import json
import os
import shutil
import socket
import subprocess
import time
import urllib.request

from . import account as acct
from .api import XError
from .i18n import _

START_URL = "https://x.com/login"
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def find_browser() -> str | None:
    """Chrome, else Edge, as Windows itself registers them."""
    import winreg
    for name in ("chrome.exe", "msedge.exe"):
        for root in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
            try:
                path = winreg.QueryValue(
                    root, r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths" + "\\" + name)
            except OSError:
                continue
            path = path.strip('"')
            if os.path.isfile(path):
                return path
    return None


def session_from(cookies: list[dict]) -> tuple[str, str] | None:
    """(auth_token, ct0) of x.com, or None while nobody is signed in."""
    mine = [c for c in cookies if str(c.get("domain", "")).lstrip(".") == "x.com"]
    try:
        return acct.parse_credentials(json.dumps(mine))
    except acct.ImportError_:
        return None


def _free_port() -> int:
    # Not --remote-debugging-port=0: Chromium then tells the page it is automated.
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _connect(port: int, should_stop):
    import websocket
    local = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    deadline = time.time() + 30
    while time.time() < deadline and not should_stop():
        try:
            with local.open("http://127.0.0.1:%d/json/version" % port, timeout=2) as r:
                url = json.load(r)["webSocketDebuggerUrl"]
            # No Origin header: the browser refuses any page that would try the same.
            return websocket.create_connection(url, timeout=10, suppress_origin=True)
        except (OSError, ValueError, KeyError, websocket.WebSocketException):
            time.sleep(0.3)
    raise XError(_("The browser did not start. Try again, or paste your cookies instead."))


def _call(ws, number: int, method: str) -> dict:
    ws.send(json.dumps({"id": number, "method": method}))
    while True:
        answer = json.loads(ws.recv())
        if answer.get("id") == number:
            return answer.get("result") or {}


def _wait_for_session(ws, should_stop, timeout: float) -> tuple[str, str]:
    import websocket
    deadline, number, before = time.time() + timeout, 0, None
    while time.time() < deadline:
        if should_stop():
            raise XError(_("Sign-in cancelled."))
        number += 2
        try:
            pages = _call(ws, number, "Target.getTargets").get("targetInfos") or []
            if not any(p.get("type") == "page" for p in pages):
                raise ConnectionError
            found = session_from(_call(ws, number + 1, "Storage.getCookies").get("cookies") or [])
        except (OSError, ValueError, websocket.WebSocketException):
            raise XError(_("The sign-in window was closed before you were signed in.")) from None
        # X replaces ct0 just after the sign-in: keep a pair seen twice in a row.
        if found and found == before:
            return found
        before = found
        time.sleep(1)
    raise XError(_("No sign-in after 10 minutes. Try again."))


def _close(ws, proc) -> None:
    try:
        if ws:
            _call(ws, 1, "Browser.close")
    except Exception:
        pass  # already closed, or about to be killed below
    try:
        proc.wait(10)
    except subprocess.TimeoutExpired:
        subprocess.run(["taskkill", "/T", "/F", "/PID", str(proc.pid)],
                       capture_output=True, creationflags=NO_WINDOW)


def _remove(folder: str) -> None:
    for _attempt in range(20):  # the browser frees its files a moment after it exits
        shutil.rmtree(folder, ignore_errors=True)
        if not os.path.exists(folder):
            return
        time.sleep(0.25)


def sign_in(should_stop=lambda: False, *, timeout: float = 600) -> tuple[str, str]:
    """Open the window, wait for the person to sign in, return (auth_token, ct0)."""
    browser = find_browser()
    if not browser:
        raise XError(_("Neither Chrome nor Edge was found. Paste your cookies instead."))
    profile = os.path.join(acct.data_dir(), "browser")
    _remove(profile)
    port = _free_port()
    proc = subprocess.Popen([
        browser, "--remote-debugging-port=%d" % port, "--user-data-dir=" + profile,
        "--no-first-run", "--no-default-browser-check", "--disable-extensions",
        "--disable-sync", "--disable-background-mode",
        "--disable-features=msEdgeStartupBoost", "--new-window", START_URL])
    ws = None
    try:
        ws = _connect(port, should_stop)
        return _wait_for_session(ws, should_stop, timeout)
    finally:
        _close(ws, proc)
        _remove(profile)
