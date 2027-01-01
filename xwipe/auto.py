"""Automatic erasing: a scheduled task of the current Windows user, and what it runs.

The task starts `XWipe.exe --auto <rest_id>`, which opens no window. It erases only
the kinds ticked when it was switched on (auto.json) and notes the outcome in
auto_last.json. A refused session removes the task: no retry loop.
"""
from __future__ import annotations

import contextlib
import json
import os
import subprocess
import sys
import time
from xml.sax.saxutils import escape

import wipe_dms

from . import account as acct
from .api import AuthError, XClient, XError
from .engine import Engine, Store
from .i18n import _

NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
HOUR = 3600
SECONDS = {"10min": 600, "hour": HOUR, "day": 24 * HOUR, "week": 7 * 24 * HOUR}
REPEAT = "<TimeTrigger><Repetition><Interval>%s</Interval></Repetition>" \
         "<StartBoundary>{at}</StartBoundary></TimeTrigger>"
CALENDAR = "<CalendarTrigger><StartBoundary>{at}</StartBoundary>%s</CalendarTrigger>"
TRIGGERS = {
    "10min": REPEAT % "PT10M",
    "hour": REPEAT % "PT1H",
    "day": CALENDAR % "<ScheduleByDay><DaysInterval>1</DaysInterval></ScheduleByDay>",
    "week": CALENDAR % ("<ScheduleByWeek><WeeksInterval>1</WeeksInterval>"
                        "<DaysOfWeek><{day}/></DaysOfWeek></ScheduleByWeek>"),
}
DAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")


# ----------------------------------------------------------------- small files

def _path(rest_id: str, name: str) -> str:
    return os.path.join(Store(acct.data_dir(), rest_id).dir, name)


def read(rest_id: str, name: str) -> dict:
    try:
        with open(_path(rest_id, name), encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def _write(rest_id: str, name: str, data: dict) -> None:
    path = _path(rest_id, name)
    with open(path + ".tmp", "w", encoding="utf-8") as f:
        json.dump(data, f)
    os.replace(path + ".tmp", path)


@contextlib.contextmanager
def only_one(rest_id: str):
    """The window and the task never erase the same account at the same time."""
    with open(_path(rest_id, "wipe.lock"), "a+b") as f:
        if sys.platform == "win32":
            import msvcrt
            f.seek(0)
            try:
                msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
            except OSError:
                raise XError(_("XWipe is already erasing this account. "
                               "Try again when it is done.")) from None
        yield  # closing the file frees the lock, even after a crash


# -------------------------------------------------------------- scheduled task

def command(rest_id: str) -> tuple[str, str]:
    if getattr(sys, "frozen", False):
        return sys.executable, "--auto " + rest_id
    run = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "run.py")
    return sys.executable.replace("python.exe", "pythonw.exe"), '"%s" --auto %s' % (run, rest_id)


def task_xml(rest_id: str, every: str, now: float) -> str:
    exe, args = command(rest_id)
    start = time.localtime(now + SECONDS[every])
    trigger = TRIGGERS[every].format(at=time.strftime("%Y-%m-%dT%H:%M:%S", start),
                                     day=DAYS[start.tm_wday])
    user = "%s\\%s" % (os.environ.get("USERDOMAIN", "."), os.environ.get("USERNAME", ""))
    return (
        '<?xml version="1.0" encoding="UTF-16"?>'
        '<Task version="1.2" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">'
        "<Triggers>%s</Triggers>"
        '<Principals><Principal id="Author"><UserId>%s</UserId>'
        "<LogonType>InteractiveToken</LogonType><RunLevel>LeastPrivilege</RunLevel>"
        "</Principal></Principals>"
        "<Settings><MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>"
        "<DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>"
        "<StopIfGoingOnBatteries>false</StopIfGoingOnBatteries>"
        "<StartWhenAvailable>true</StartWhenAvailable>"
        "<ExecutionTimeLimit>PT12H</ExecutionTimeLimit></Settings>"
        '<Actions Context="Author"><Exec><Command>%s</Command><Arguments>%s</Arguments>'
        "</Exec></Actions></Task>") % (trigger, escape(user), escape(exe), escape(args))


def _schtasks(*args: str) -> int:
    return subprocess.run(["schtasks", *args], capture_output=True,
                          creationflags=NO_WINDOW).returncode


def _task(rest_id: str) -> str:
    return "XWipe-" + rest_id


def is_on(rest_id: str) -> bool:
    return _schtasks("/query", "/tn", _task(rest_id)) == 0


def enable(rest_id: str, every: str, kinds: list[str]) -> None:
    path = _path(rest_id, "task.xml")
    with open(path, "w", encoding="utf-16") as f:
        f.write(task_xml(rest_id, every, time.time()))
    _write(rest_id, "auto.json", {"every": every, "kinds": kinds,
                                  "command": list(command(rest_id))})
    try:
        failed = _schtasks("/create", "/tn", _task(rest_id), "/xml", path, "/f")
    finally:
        os.remove(path)
    if failed:
        raise XError(_("Windows refused to schedule the task. Nothing will run by itself."))


def disable(rest_id: str) -> None:
    _schtasks("/delete", "/tn", _task(rest_id), "/f")
    if is_on(rest_id):
        raise XError(_("Windows refused to remove the task. Open Task Scheduler and "
                       "delete %s yourself.") % _task(rest_id))


def refresh(rest_id: str) -> bool:
    """Is it on? Also follows XWipe.exe when the file was moved."""
    if not is_on(rest_id):
        return False
    cfg = read(rest_id, "auto.json")
    if cfg and cfg.get("command") != list(command(rest_id)):
        enable(rest_id, cfg["every"], cfg["kinds"])
    return True


def notify(text: str) -> None:
    """A Windows notification. Text goes through the environment, never into the script."""
    script = (
        "Add-Type -AssemblyName System.Windows.Forms,System.Drawing;"
        "$n=New-Object Windows.Forms.NotifyIcon;$n.Icon=[Drawing.SystemIcons]::Warning;"
        "$n.Visible=$true;$n.ShowBalloonTip(10000,'XWipe',$env:XWIPE_NOTE,'Warning');"
        "Start-Sleep 10;$n.Dispose()")
    with contextlib.suppress(OSError, subprocess.TimeoutExpired):
        subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
                       env=dict(os.environ, XWIPE_NOTE=text), capture_output=True,
                       creationflags=NO_WINDOW, timeout=60)


# --------------------------------------------------------------------- one run

class Client(XClient):
    """XClient that remembers whether X asked to slow down."""
    slowed = False

    def _raw(self, url, **kw):
        if self._should_stop():  # wipe_dms has no stop check of its own
            raise XError("annule")
        return super()._raw(url, **kw)

    def _sleep_for_rate_limit(self, headers, attempt):
        self.slowed = True
        super()._sleep_for_rate_limit(headers, attempt)


class KindStore(Store):
    """Archives only what is about to be erased: a full copy every hour would fill the disk."""

    def __init__(self, root: str, rest_id: str, kinds: list[str]):
        super().__init__(root, rest_id)
        self.kinds = kinds

    def write_archive(self, records):
        mine = [r for r in records if r["kind"] in self.kinds]
        return super().write_archive(mine) if mine else ""


def wipe_messages(client, rest_id: str, inv: dict | None = None) -> dict:
    """Erase the one-to-one conversations X lets this account erase. Groups are never left."""
    out: dict = {}
    if inv is None:
        # Latest events only: a few requests, whatever the size of the histories.
        if wipe_dms.inventory(client, rest_id, histories=False)["reach"]:
            inv = wipe_dms.inventory(client, rest_id)
    if inv and inv["reach"]:
        try:
            wipe_dms.wipe(client, rest_id, Store(acct.data_dir(), rest_id), inv, out)
        except AuthError:
            raise
        except XError as ex:
            out["error"] = str(ex)
    return out


def _posts(client, rest_id: str, kinds: list[str], out: dict) -> None:
    engine = Engine(client, rest_id, KindStore(acct.data_dir(), rest_id, kinds))
    todo = [r for r in engine.scan() if r["kind"] in kinds]
    res = engine.delete_selection(todo)
    out["deleted"] += res.deleted
    out["left"] += res.failed + res.unverified
    missed = client.incomplete - (set() if "like" in kinds else {"like"})
    if missed:
        out["error"] = "incomplete: " + ", ".join(sorted(missed))


def _messages(client, rest_id: str, out: dict) -> None:
    dm = wipe_messages(client, rest_id)
    out["conversations"] += dm.get("deleted", 0)
    out["left"] += dm.get("failed", 0) + dm.get("unverified", 0)
    if dm.get("error"):
        out["error"] = dm["error"]


def run(rest_id: str) -> int:
    """What the scheduled task does. 0 when everything asked for is erased."""
    cfg, last, now = read(rest_id, "auto.json"), read(rest_id, "auto_last.json"), time.time()
    if not cfg:
        disable(rest_id)
        return 1
    if now < last.get("not_before", 0):
        return 0
    posts = [k for k in cfg["kinds"] if k != "dm"]
    # Ten minutes is for messages only: a full read of the posts stays hourly.
    if cfg["every"] == "10min" and now - last.get("posts_at", 0) < HOUR - 60:
        posts = []
    out = {"at": int(now), "ok": False, "deleted": 0, "conversations": 0, "left": 0,
           "posts_at": int(now) if posts else last.get("posts_at", 0)}
    client = None
    try:
        with only_one(rest_id):
            acc = next((a for a in acct.load_accounts() if a["rest_id"] == rest_id), None)
            if acc is None:
                raise AuthError("account removed")
            client = Client(*acct.credentials_of(acc))
            if client.viewer()["rest_id"] != rest_id:
                raise AuthError("the stored session belongs to another account")
            for wanted, step in ((posts, lambda: _posts(client, rest_id, posts, out)),
                                 ("dm" in cfg["kinds"], lambda: _messages(client, rest_id, out))):
                if not wanted:
                    continue
                try:
                    step()
                except AuthError:
                    raise
                except XError as ex:  # one list down does not hold the other back
                    out["error"] = str(ex)
        out["ok"] = not (out["left"] or out.get("error"))
    except AuthError as ex:
        out.update(stopped=True, error=str(ex))
        with contextlib.suppress(XError):
            disable(rest_id)
    except (XError, OSError, ValueError, KeyError) as ex:
        out["error"] = str(ex)
    if client is not None and client.slowed:
        out["not_before"] = int(time.time()) + HOUR  # X said 429: leave it alone for an hour
    _write(rest_id, "auto_last.json", out)
    if out.get("stopped"):
        notify(_("X signed you out, so automatic erasing has stopped. "
                 "Open XWipe and sign in again."))
    return 0 if out["ok"] else 1
