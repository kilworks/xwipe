"""The first screen: sign in, tick, erase, and maybe let it repeat by itself.

It holds no data of its own: accounts, records and the running job belong to App.
"""
from __future__ import annotations

import time
import tkinter as tk
import webbrowser
from tkinter import messagebox, ttk

from . import auto
from .api import XError
from .i18n import _, count, num, say

KINDS = (("tweet", "Tweets", True), ("reply", "Replies", True),
         ("retweet", "Retweets", False), ("like", "Likes", False),
         ("dm", "Private messages", False))
EVERY = (("10min", "Every 10 minutes (private messages)"), ("hour", "Every hour"),
         ("day", "Every day"), ("week", "Every week"))
CHAT_URL = "https://x.com/messages"
CHAT_HELP_URL = "https://help.x.com/en/using-x/about-chat"
WRAP = 560


class Simple(ttk.Frame):
    def __init__(self, app):
        super().__init__(app, padding=(32, 20, 32, 18))
        self.app = app
        ttk.Label(self, text="XWipe", style="Title.TLabel").pack(anchor="w")
        ttk.Label(self, text=_("Erase your own posts from X, for good."),
                  style="Muted.TLabel").pack(anchor="w", pady=(0, 14))
        # Built top to bottom: Tk moves the keyboard focus in the order of creation.
        self._build_signed_out()
        self._build_signed_in()
        self._build_foot()

    # ----------------------------------------------------------------- layout

    def _build_signed_out(self):
        f = self.signed_out = ttk.Frame(self)
        ttk.Label(f, text=_("Sign in to X to start"), style="H1.TLabel").pack(
            anchor="w", pady=(24, 8))
        ttk.Label(f, style="Sub.TLabel", wraplength=WRAP, justify="left", text=_(
            "A separate browser window opens on x.com. Sign in there as usual: it closes by "
            "itself once you are in.\n\nXWipe never sees your password, does not touch your "
            "usual browser, and talks to x.com only.")).pack(anchor="w")
        self.btn_sign_in = ttk.Button(f, text=_("Sign in to X"), style="Accent.TButton",
                                      command=self.app.sign_in)
        self.btn_sign_in.pack(anchor="w", pady=(22, 10))
        self.btn_paste = ttk.Button(f, text=_("Paste cookies instead"), style="Ghost.TButton",
                                    command=self.app._open_import)
        self.btn_paste.pack(anchor="w")

    def _build_signed_in(self):
        f = self.signed_in = ttk.Frame(self)
        row = ttk.Frame(f)
        row.pack(fill="x")
        self.account_menu = ttk.Combobox(row, textvariable=self.app.account_var,
                                         state="readonly", width=26)
        self.account_menu.pack(side="left")
        self.account_menu.bind("<<ComboboxSelected>>", lambda _e: self.app._on_pick_account(
            self.account_menu.current()))
        self.btn_add = ttk.Button(row, text=_("Add account"), style="Ghost.TButton",
                                  command=self.app.sign_in)
        self.btn_sign_out = ttk.Button(row, text=_("Sign out"), style="Ghost.TButton",
                                       command=self.app._remove_account)
        self.btn_sign_out.pack(side="right")
        self.btn_add.pack(side="right", padx=8)

        ttk.Label(f, text=_("What to erase"), style="H1.TLabel").pack(anchor="w", pady=(18, 4))
        self.vars, self.boxes, self.counts = {}, [], {}
        for kind, label, on in KINDS:
            row = ttk.Frame(f)
            row.pack(fill="x", pady=1)
            self.vars[kind] = tk.BooleanVar(value=on)
            box = ttk.Checkbutton(row, text=_(label), variable=self.vars[kind],
                                  style="Big.TCheckbutton", command=self._on_tick)
            box.pack(side="left")
            self.boxes.append(box)
            self.counts[kind] = ttk.Label(row, style="Number.TLabel")
            self.counts[kind].pack(side="right")
        self.dm_note = ttk.Label(f, style="Muted.TLabel", wraplength=WRAP - 30, justify="left")
        self.dm_note.pack(anchor="w", padx=(30, 0))

        row = ttk.Frame(f)
        row.pack(fill="x", pady=(14, 14))
        self.btn_erase = ttk.Button(row, style="Danger.TButton", command=self._erase)
        self.btn_erase.pack(side="left")
        self.btn_count = ttk.Button(row)
        self.btn_count.pack(side="left", padx=8)

        tk.Frame(f, height=1, bg=self.app.LINE).pack(fill="x")
        row = ttk.Frame(f)
        row.pack(fill="x", pady=(12, 2))
        self.auto_var = tk.BooleanVar()
        self.auto_box = ttk.Checkbutton(row, text=_("Repeat automatically"),
                                        variable=self.auto_var, style="Big.TCheckbutton",
                                        command=self._toggle_auto)
        self.auto_box.pack(side="left")
        self.every_menu = ttk.Combobox(row, state="readonly", width=34)
        self.every_menu.pack(side="right")
        self.every_menu.bind("<<ComboboxSelected>>", lambda _e: self._change_every())
        self.every = "hour"
        self.auto_note = ttk.Label(f, style="Muted.TLabel", wraplength=WRAP - 30, justify="left")
        self.auto_note.pack(anchor="w", padx=(30, 0))

        row = ttk.Frame(f)
        row.pack(fill="x", pady=(16, 0))
        self.btn_detail = ttk.Button(row, text=_("Choose one by one"), style="Ghost.TButton",
                                     command=self.app.show_detail)
        self.btn_detail.pack(side="left")
        ttk.Button(row, text=_("Disappearing messages"), style="Ghost.TButton",
                   command=lambda: DisappearingHelp(self.app)).pack(side="left", padx=8)

    def _build_foot(self):
        foot = ttk.Frame(self)
        foot.pack(side="bottom", fill="x")
        self.progress = ttk.Progressbar(foot, mode="determinate")
        self.btn_stop = ttk.Button(foot, text=_("Stop"), style="Ghost.TButton",
                                   command=self.app._cancel)
        self.status = ttk.Label(foot, textvariable=self.app.status_var, style="Status.TLabel",
                                wraplength=WRAP - 90, justify="left")
        self.status.pack(side="left", fill="x")

    # ------------------------------------------------------------------ state

    def reset(self):
        """Another account: back to the safe defaults."""
        for kind, _label, on in KINDS:
            self.vars[kind].set(on)

    def ticked(self) -> list[str]:
        return [k for k, v in self.vars.items() if v.get()]

    def selection(self) -> tuple[list[dict], dict | None]:
        kinds = self.ticked()
        return ([r for r in self.app.records if r["kind"] in kinds],
                self.app.dm if "dm" in kinds else None)

    def sync(self):
        """Redraw everything from the state of App."""
        app, busy = self.app, self.app.worker is not None
        shown, hidden = ((self.signed_in, self.signed_out) if app.current
                         else (self.signed_out, self.signed_in))
        if not shown.winfo_manager():
            hidden.pack_forget()
            shown.pack(fill="both", expand=True)
            (self.boxes[0] if app.current else self.btn_sign_in).focus_set()
        free = "disabled" if busy else "normal"
        for w in (self.btn_sign_in, self.btn_paste, self.btn_sign_out, self.btn_add,
                  self.btn_count, self.btn_detail, self.auto_box, *self.boxes):
            w.configure(state=free)
        if busy:
            self.progress.pack(fill="x", pady=(0, 8), before=self.status)
            self.btn_stop.pack(side="right", anchor="n", before=self.status)
        else:
            self.progress.pack_forget()
            self.btn_stop.pack_forget()
        self.account_menu.configure(state="disabled" if busy else "readonly")
        if not app.current:
            return

        by = {k: 0 for k, _label, _on in KINDS}
        for r in app.records:
            by[r["kind"]] += 1
        if app.dm:
            by["dm"] = len(app.dm["reach"])
        for kind, label in self.counts.items():
            known = app.dm is not None if kind == "dm" else app.scanned
            label.configure(text=num(by[kind]) if known else
                            "..." if kind != "dm" and busy else _("not read yet"))
        self.dm_note.configure(text=self._dm_text())

        self.btn_count.configure(**(
            {"text": _("Sign in to X"), "style": "Accent.TButton", "command": app.sign_in}
            if app.expired else
            {"text": _("Count again"), "style": "Ghost.TButton", "command": app._scan}))
        sel, dm = self.selection()
        n = len(sel) + len(dm["reach"] if dm else ())
        self.btn_erase.configure(
            text=_("Erase %s") % count(n, _("item"), _("items")) if n else _("Nothing to erase"),
            state="normal" if n and not busy else "disabled")

        options = [(k, t) for k, t in EVERY if k != "10min" or self.vars["dm"].get()
                   or (app.auto_on and self.every == "10min")]
        if self.every not in dict(options):
            self.every = "hour"
        self.options = [k for k, _t in options]
        self.every_menu.configure(values=[_(t) for _k, t in options],
                                  state="disabled" if busy else "readonly")
        self.every_menu.current(self.options.index(self.every))
        self.auto_var.set(app.auto_on)
        self.auto_note.configure(text=self._auto_text())

    def _dm_text(self) -> str:
        text = _("Erased for you only: the other person keeps their copy.")
        inv = self.app.dm
        if inv:
            left = [count(n, one, many) for n, one, many in (
                (len(inv["encrypted"]), _("encrypted conversation"), _("encrypted conversations")),
                (len(inv["empty"]), _("empty conversation"), _("empty conversations")),
                (inv["groups"], _("group (XWipe never leaves one)"),
                 _("groups (XWipe never leaves one)"))) if n or one == _("encrypted conversation")]
            text += "\n" + _("Out of reach, so left alone: %s.") % ", ".join(left)
        return text

    def _names(self, kinds) -> str:
        return ", ".join(_(label) for k, label, _on in KINDS if k in kinds)

    def _auto_text(self) -> str:
        rest_id = self.app.current["rest_id"]
        last = auto.read(rest_id, "auto_last.json")
        if not self.app.auto_on:
            if last.get("stopped"):
                return _("Automatic erasing has stopped because X signed you out. "
                         "Sign in again, then turn it back on.")
            return _("Erases new items by itself while this PC is on and you are logged in.")
        cfg = auto.read(rest_id, "auto.json")
        text = [_("On for: %s. To change that, untick, then tick again.")
                % self._names(cfg.get("kinds", ()))]
        if cfg.get("every") == "10min" and cfg["kinds"] != ["dm"]:
            text.append(_("Posts are still checked once an hour."))
        if last:
            at = time.strftime("%Y-%m-%d %H:%M", time.localtime(last["at"]))
            text.append(_("Last run %s: %s erased.") % (
                at, num(last["deleted"] + last["conversations"])) if last["ok"] else
                _("Last run %s: not finished, it will try again at the next turn.") % at)
        return " ".join(text)

    # ---------------------------------------------------------------- actions

    def _on_tick(self):
        self.sync()
        if self.vars["dm"].get() and self.app.dm is None and not self.app.expired:
            self.app._scan(only_messages=True)  # private messages are read only once asked for

    def _erase(self):
        self.app._erase(*self.selection())

    def _every_name(self) -> str:
        return _(dict(EVERY)[self.every])

    def _toggle_auto(self):
        app, rest_id, kinds = self.app, self.app.current["rest_id"], self.ticked()
        try:
            if app.auto_on:
                auto.disable(rest_id)
                app.status_var.set(_("Automatic erasing is off."))
            elif kinds and messagebox.askyesno(
                    _("Repeat automatically?"),
                    (_("Every new tweet you post will be erased, without asking you again.\n\n"
                       "What is erased: %s.\nHow often: %s.\n\n"
                       "It runs in the background, without a window, until you untick the box."
                       "\n\nTurn it on?") if "tweet" in kinds else
                     _("Every new item of these kinds will be erased, without asking you again."
                       "\n\nWhat is erased: %s.\nHow often: %s.\n\n"
                       "It runs in the background, without a window, until you untick the box."
                       "\n\nTurn it on?")) % (self._names(kinds), self._every_name()),
                    icon="warning", default="no", parent=app):
                auto.enable(rest_id, self.every, kinds)
                app.status_var.set(_("Automatic erasing is on."))
        except XError as ex:
            app.status_var.set(say(str(ex)))
        app.auto_on = auto.is_on(rest_id)
        self.sync()

    def _change_every(self):
        self.every = self.options[self.every_menu.current()]
        if self.app.auto_on:
            rest_id = self.app.current["rest_id"]
            try:
                auto.enable(rest_id, self.every, auto.read(rest_id, "auto.json")["kinds"])
            except XError as ex:
                self.app.status_var.set(say(str(ex)))
                self.app.auto_on = auto.is_on(rest_id)
        self.sync()


class DisappearingHelp(tk.Toplevel):
    """Where X keeps its own two-sided timer. Labels and behaviour read on 2027-01-01 in
    help.x.com/en/using-x/about-chat and docs.x.com (turn on disappearing messages)."""

    def __init__(self, app):
        super().__init__(app, bg=app.PAGE)
        self.title(_("Disappearing messages"))
        self.transient(app)
        self.resizable(False, False)
        box = ttk.Frame(self, padding=28)
        box.pack()
        ttk.Label(box, text=_("Disappearing messages"), style="H1.TLabel").pack(anchor="w")
        ttk.Label(box, style="Sub.TLabel", wraplength=460, justify="left", text=_(
            "X Chat can erase messages on both sides by itself. XWipe cannot turn this on for "
            "you: it is set in X, one conversation at a time.")).pack(anchor="w", pady=(8, 12))
        for n, text in enumerate((
                _("Open the conversation in X Chat."),
                _("Open the conversation info screen (the name at the top)."),
                _("Tap \"Disappearing messages\" and pick one of the durations X offers.")), 1):
            ttk.Label(box, text="%d.  %s" % (n, text), wraplength=460, justify="left").pack(
                anchor="w", pady=2)
        ttk.Label(box, style="Muted.TLabel", wraplength=460, justify="left", text=_(
            "It applies to new messages, for everyone in the conversation. Messages already "
            "sent stay. XWipe never asks for your X Chat passcode: do not type it anywhere but "
            "in X.")).pack(anchor="w", pady=(12, 18))
        row = ttk.Frame(box)
        row.pack(fill="x")
        first = ttk.Button(row, text=_("Open X Chat"), style="Accent.TButton",
                           command=lambda: webbrowser.open(CHAT_URL))
        first.pack(side="left")
        ttk.Button(row, text=_("X's help page"), style="Ghost.TButton",
                   command=lambda: webbrowser.open(CHAT_HELP_URL)).pack(side="left", padx=8)
        ttk.Button(row, text=_("Close"), style="Ghost.TButton",
                   command=self.destroy).pack(side="right")
        self.bind("<Escape>", lambda _e: self.destroy())
        self.grab_set()
        first.focus_set()
