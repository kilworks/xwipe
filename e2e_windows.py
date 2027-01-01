"""End-to-end check of the built XWipe.exe against a fake x.com. CI only.

    python e2e_windows.py <XWipe.exe> <folder for the captures>

It points x.com at this machine (hosts file, throwaway root certificate), so the exe runs
unmodified and no request can reach the real X. It refuses to run outside GitHub Actions:
it changes Windows settings and types on the keyboard.
"""
import ctypes
import http.server
import json
import os
import ssl
import subprocess
import sys
import threading
import time

if os.environ.get("GITHUB_ACTIONS") != "true":
    sys.exit("CI only: this script edits the hosts file and the certificate store.")

from PIL import ImageGrab  # noqa: E402

import tests as fake  # noqa: E402
from xwipe import auto  # noqa: E402

EXE, SHOTS = os.path.abspath(sys.argv[1]), os.path.abspath(sys.argv[2])
HOSTS = ("x.com", "abs.twimg.com", "api.x.com")
DATA = os.path.join(os.environ["APPDATA"], "XWipe")
user32 = ctypes.windll.user32
user32.SetProcessDPIAware()
failures = []


def check(label, ok):
    print(("  PASS  " if ok else "  FAIL  ") + label, flush=True)
    if not ok:
        failures.append(label)


def until(what, test, seconds=60):
    end = time.time() + seconds
    while time.time() < end:
        if test():
            return True
        time.sleep(0.3)
    print("  timeout: " + what, flush=True)
    return False


# ------------------------------------------------------------------- fake x.com

mine = {"user_id_str": fake.ME}
posts = fake.FakeTimelines(
    {"1": dict(mine, full_text="First sample post"), "2": dict(mine, full_text="Second sample post"),
     "3": dict(mine, full_text="A sample reply", in_reply_to_status_id_str="9"),
     "4": dict(mine, full_text="RT @sample: hello",
               retweeted_status_result={"result": {"rest_id": "8"}}),
     "5": {"user_id_str": "777", "full_text": "Someone else's post"}},
    {"UserTweets": [["1", "2", "3", "4"]], "Likes": [["5"]]})
messages = fake.FakeX()
expired, seen = [False], {"hosts": set(), "webdriver": None, "session": 0}
LOGIN = """<title>Sign in</title><h1>Fake X</h1><form method=post action=/login>
<input name=user value=sample><input name=password type=password value=not-a-real-one></form>
<script>fetch('/webdriver?'+navigator.webdriver);setTimeout(()=>document.forms[0].submit(),2500)
</script>"""


class Handler(http.server.BaseHTTPRequestHandler):
    def log_message(self, *_a):
        pass

    def answer(self, status, body="", headers=()):
        self.send_response(status)
        for k, v in headers:
            self.send_header(k, v)
        self.send_header("content-length", str(len(body.encode())))
        self.end_headers()
        self.wfile.write(body.encode())

    def handle_any(self):
        data = self.rfile.read(int(self.headers.get("content-length") or 0))
        host, url = self.headers.get("host", ""), "https://x.com" + self.path
        seen["hosts"].add(host)
        cookie = lambda n, v, more="": ("set-cookie", "%s=%s; Domain=.x.com; Path=/; Secure%s"
                                        % (n, v, more))
        if self.path.startswith("/login") and self.command == "GET":
            return self.answer(200, LOGIN, [("content-type", "text/html"), cookie("ct0", "7" * 32)])
        if self.path.startswith("/login"):
            return self.answer(302, "", [("location", "/home"), cookie("ct0", fake.CT0),
                                         cookie("auth_token", fake.AUTH, "; HttpOnly")])
        if self.path.startswith("/webdriver"):
            seen["webdriver"] = self.path.split("?")[1]
            return self.answer(200)
        if self.path == "/home":
            return self.answer(200, "<h1>Home</h1>", [("content-type", "text/html")])
        if self.path.endswith(".js"):
            return self.answer(200, fake._bundle() + 'queryId:"q",operationName:"Viewer"')
        if "/graphql/" not in self.path and "/1.1/dm/" not in self.path:
            return self.answer(404)
        if expired[0] or "auth_token=" + fake.AUTH not in (self.headers.get("cookie") or ""):
            return self.answer(401)
        seen["session"] += 1
        if "/Viewer?" in self.path:
            user = {"rest_id": fake.ME, "core": {"screen_name": "sample", "name": "Sample"}}
            return self.answer(200, json.dumps(
                {"data": {"viewer": {"user_results": {"result": user}}}}))
        if host == "api.x.com" or "/1.1/dm/" in self.path:
            status, _h, body = messages.raw(None, url, data=data, method=self.command)
        else:
            status, _h, body = posts.raw(url, data=data)
        self.answer(status, body)

    do_GET = do_POST = handle_any


def serve(folder):
    key, cert = os.path.join(folder, "key.pem"), os.path.join(folder, "cert.pem")
    subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "2",
                    "-subj", "/CN=XWipe fake X", "-keyout", key, "-out", cert, "-addext",
                    "subjectAltName=" + ",".join("DNS:" + h for h in HOSTS)],
                   check=True, capture_output=True)
    subprocess.run(["certutil", "-addstore", "Root", cert], check=True, capture_output=True)
    with open(r"C:\Windows\System32\drivers\etc\hosts", "a") as f:
        f.write("\n" + "\n".join("127.0.0.1 " + h for h in HOSTS) + "\n")
    subprocess.run(["ipconfig", "/flushdns"], capture_output=True)
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(cert, key)
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 443), Handler)
    server.socket = context.wrap_socket(server.socket, server_side=True)
    threading.Thread(target=server.serve_forever, daemon=True).start()


# ------------------------------------------------------------- window, keyboard

KEYS = {"tab": 9, "enter": 13, "space": 32, "esc": 27, "y": 0x59, "down": 40}


def windows():
    """Titles of every visible top-level window."""
    found = {}
    proto = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)

    def each(hwnd, _l):
        text = ctypes.create_unicode_buffer(200)
        user32.GetWindowTextW(ctypes.c_void_p(hwnd), text, 200)
        if user32.IsWindowVisible(ctypes.c_void_p(hwnd)) and text.value:
            found[hwnd] = text.value
        return True
    user32.EnumWindows(proto(each), 0)
    return found


def window(title):
    return next((h for h, t in windows().items() if t == title), None)


def press(*names):
    for name in names:
        user32.keybd_event(KEYS[name], 0, 0, 0)
        user32.keybd_event(KEYS[name], 0, 2, 0)
        time.sleep(0.25)


def front(title):
    hwnd = window(title)
    user32.keybd_event(0xE8, 0, 0, 0)  # unassigned key: only active processes may change focus
    user32.keybd_event(0xE8, 0, 2, 0)
    user32.SetForegroundWindow(ctypes.c_void_p(hwnd))
    time.sleep(0.5)


def shot(name, title="XWipe"):
    time.sleep(0.6)
    rect = (ctypes.c_long * 4)()
    user32.GetWindowRect(ctypes.c_void_p(window(title)), rect)
    ImageGrab.grab(tuple(rect)).save(os.path.join(SHOTS, name + ".png"))


def start(**env):
    proc = subprocess.Popen([EXE], env=dict(os.environ, **env))
    until("window", lambda: window("XWipe"), 60)
    time.sleep(1)
    front("XWipe")
    return proc


def stop(proc):
    user32.PostMessageW(ctypes.c_void_p(window("XWipe")), 0x10, 0, 0)  # WM_CLOSE
    until("exit", lambda: not window("XWipe"), 30)


def idle(before):
    """The fake server has been quiet for three seconds after at least one request."""
    last = [seen["session"], time.time()]

    def quiet():
        if seen["session"] != last[0]:
            last[:] = [seen["session"], time.time()]
        return last[0] > before and time.time() - last[1] > 3
    return until("quiet server", quiet, 120)


def last_run():
    try:
        with open(os.path.join(DATA, "accounts", fake.ME, "auto_last.json")) as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def run_task():
    before, known, extra = last_run(), set(windows()), set()
    subprocess.run(["schtasks", "/run", "/tn", "XWipe-" + fake.ME], capture_output=True)

    def finished():
        extra.update(t for h, t in windows().items() if h not in known)
        return last_run() not in ({}, before)
    done = until("scheduled run", finished, 90)
    return done, extra


# ------------------------------------------------------------------ the scenario

def main():
    os.makedirs(SHOTS, exist_ok=True)
    serve(os.environ["RUNNER_TEMP"])

    print("sign-in")
    app = start()
    shot("1-signed-out")
    press("enter")
    until("sign-in window", lambda: any("Sign in" in t or "Fake" in t for t in windows().values()), 40)
    ImageGrab.grab().save(os.path.join(SHOTS, "2-sign-in-window.png"))
    accounts = os.path.join(DATA, "accounts.json")
    check("signed in without any cookie to copy", until("account", lambda: os.path.exists(accounts)))
    if failures:
        ImageGrab.grab().save(os.path.join(SHOTS, "failed.png"))
        return 1
    idle(0)
    check("the page is not told it is automated", seen["webdriver"] == "false")
    check("sign-in profile deleted", until("profile", lambda: not os.path.exists(
        os.path.join(DATA, "browser")), 20))
    check("sign-in window closed", not any("Fake" in t or "Home" in t for t in windows().values()))
    with open(accounts) as f:
        text = f.read()
    check("session encrypted on disk", fake.AUTH not in text and '"dpapi"' in text)
    front("XWipe")
    shot("3-counted")

    print("erase, keyboard only")
    n = seen["session"]
    press("tab", "tab", "tab", "tab", "space")
    time.sleep(0.3)
    shot("4-working")
    idle(n)
    shot("4-messages-counted")
    press("tab", "enter")
    check("confirmation shown", until("dialog", lambda: window("Erase for good?"), 10))
    shot("5-confirmation", "Erase for good?")
    check("nothing erased before the answer", posts.sent == [] and messages.posts == [])
    press("enter")  # the default answer is No
    time.sleep(1)
    check("Enter alone means No", posts.sent == [] and not window("Erase for good?"))
    press("enter")
    until("dialog", lambda: window("Erase for good?"), 10)
    press("y")
    until("erased", lambda: len(messages.posts) == 3, 90)
    idle(seen["session"] - 1)
    check("tweets and replies erased, nothing else", sorted(posts.sent) == ["1", "2", "3"]
          and posts.online == {"4", "5"})
    check("three conversations erased, group kept", sorted(messages.posts) == [
        "42-101", "42-102", "42-103"] and "900" in messages.old)
    time.sleep(3)
    shot("6-result")

    print("repeat automatically")
    front("XWipe")
    press("tab", "tab", "space")
    check("warning shown first", until("dialog", lambda: window("Repeat automatically?"), 10)
          and not auto.is_on(fake.ME))
    shot("7-warning", "Repeat automatically?")
    press("y")
    check("task created", until("task", lambda: auto.is_on(fake.ME), 20))
    shot("8-automatic")
    posts.feeds["UserTweets"] = [["4", "6"]]
    posts.posts["6"] = dict(mine, full_text="New post")
    posts.online.add("6")
    done, extra = run_task()
    check("the task erased the new tweet by itself", done and "6" not in posts.online
          and last_run().get("ok") is True)
    check("no window opened", not extra)
    check("retweet and like still there", {"4", "5"} <= posts.online)
    front("XWipe")
    press("space")
    check("unticked -> task removed", until("removal", lambda: not auto.is_on(fake.ME), 20))

    print("without administrator rights")
    xml = os.path.join(os.environ["RUNNER_TEMP"], "probe.xml")
    with open(xml, "w", encoding="utf-16") as f:
        f.write(auto.task_xml("probe", "day", time.time()))
    subprocess.run('runas /trustlevel:0x20000 "schtasks /create /tn XWipe-probe /xml %s /f"' % xml,
                   capture_output=True)
    check("task created with a standard user's rights",
          until("probe", lambda: auto.is_on("probe"), 15))
    auto._schtasks("/delete", "/tn", "XWipe-probe", "/f")

    print("session expired")
    press("space")
    until("dialog", lambda: window("Repeat automatically?"), 10)
    press("y")
    until("task", lambda: auto.is_on(fake.ME), 20)
    stop(app)
    expired[0] = True
    done, extra = run_task()
    time.sleep(8)
    ImageGrab.grab().save(os.path.join(SHOTS, "9-expired-notification.png"))
    check("expired session -> stopped, task removed",
          done and last_run().get("stopped") is True and not auto.is_on(fake.ME))
    app = start()
    time.sleep(3)
    shot("10-expired")
    expired[0] = False
    with open(accounts) as f:
        before = f.read()
    n = seen["session"]
    press(*["tab"] * 5, "enter")  # "Sign in to X" stands where "Count again" was

    def renewed():
        with open(accounts) as f:
            return f.read() != before
    check("signing in again from there works", until("new session", renewed, 60))
    idle(n)
    stop(app)

    print("French, detailed screen, help")
    n = seen["session"]
    app = start(XWIPE_LANG="fr")
    idle(n)
    shot("11-french")
    press(*["tab"] * 9, "enter")
    time.sleep(1)
    shot("12-french-detail")
    stop(app)
    n = seen["session"]
    app = start()
    idle(n)
    press(*["tab"] * 10, "enter")
    check("help opens", until("help", lambda: window("Disappearing messages"), 10))
    shot("13-disappearing-help", "Disappearing messages")
    press("esc")
    stop(app)
    n = seen["session"]
    app = start()
    idle(n)
    press(*["tab"] * 9, "enter")
    time.sleep(1)
    shot("14-detail")
    stop(app)

    check("the exe only ever called X", seen["hosts"] <= set(HOSTS))
    print("\n%d failure(s)" % len(failures))
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
