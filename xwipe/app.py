"""Interface XWipe (tkinter, zero dependance).

Le reseau tourne sur un thread de fond ; l'interface ne parle qu'a une file de
messages relue par `after`, donc elle ne gele jamais et rien ne touche a un
widget depuis un autre thread.

Deux ecrans dans une fenetre : l'ecran simple (simple.py) et l'ecran detaille, ou
l'on coche ligne par ligne. Les deux partagent comptes, lecture et suppression.

Design : palette verifiee AA (contrast.py du kit UX), un seul accent, un seul
danger, une echelle d'espacement. Surfaces par profondeur (page < table/journal),
separations a la hairline plutot qu'au trait colore.
"""
from __future__ import annotations

import queue
import sys
import threading
import time

import tkinter as tk
from tkinter import ttk, messagebox, scrolledtext

from . import account as acct
from . import auto, login
from .api import AuthError, XClient, XError
from .engine import CATEGORIES, Engine, Store
from .i18n import _, count, num, say
from .simple import Simple

APP_TITLE = "XWipe"
CHECK_ON = "☑"   # case cochee (symbole geometrique, pas un emoji)
CHECK_OFF = "☐"  # case vide
LABELS = {"tweet": "Tweets", "reply": "Replies", "retweet": "Retweets", "like": "Likes"}
UNITS = (("tweet", "tweet", "tweets"), ("reply", "reply", "replies"),
         ("retweet", "retweet", "retweets"), ("like", "like", "likes"))


def _by_kind(records, sep):
    """"3 tweets, 1 reply" : les types absents sont tus."""
    by = {k: 0 for k, _one, _many in UNITS}
    for r in records:
        by[r["kind"]] = by.get(r["kind"], 0) + 1
    return sep.join(count(by[k], _(one), _(many)) for k, one, many in UNITS if by[k])

# --- systeme de design -------------------------------------------------------
# Contrastes verifies avec le contrast.py du kit UX : texte 16/9.3/5.2:1,
# blanc sur accent 5.85:1, blanc sur danger 4.61:1. Un accent, un danger.
C = {
    "page":    "#0e1116",  # fond, off-black legerement froid
    "raised":  "#161b22",  # entetes de zone
    "sunken":  "#0a0d11",  # table, champs, journal
    "line":    "#232a33",  # hairline
    "line2":   "#2c3742",  # hairline plus marquee (bordures de champ)
    "text":    "#e6edf3",  # 16:1
    "text2":   "#adb7c2",  # 9.3:1
    "muted":   "#7d8792",  # 5.2:1 (AA)
    "accent":  "#1a5fd0",  # bouton primaire (blanc dessus = 5.85:1)
    "accentH": "#2f6fe0",  # accent survol
    "accentT": "#4c9aff",  # accent en texte / selection (6.6:1)
    "danger":  "#da3633",  # blanc dessus = 4.61:1
    "dangerH": "#c42f2c",
    "ok":      "#3fb950",
    "warn":    "#d29922",
    "on":      "#ffffff",
    "sel":     "#132133",  # fond d'une ligne cochee (teinte accent, discrete)
    "cursor":  "#1b2b40",  # fond de la ligne au clavier (curseur browse)
    "ghost":   "#1c232c",  # bouton neutre
    "ghostH":  "#252e39",
    "off":     "#2a323c",  # etat desactive
    "offtext": "#5b636d",
}
SP = {"xs": 4, "sm": 8, "md": 12, "lg": 16, "xl": 22, "xxl": 30}
FF = "Segoe UI"
FF_SEMI = "Segoe UI Semibold"
FF_MONO = "Consolas"


class Worker(threading.Thread):
    """Execute un travail reseau hors du thread interface, avec annulation."""

    def __init__(self, fn, q: queue.Queue):
        super().__init__(daemon=True)
        self._fn = fn
        self._q = q
        self._cancel = threading.Event()

    def cancel(self):
        self._cancel.set()

    def cancelled(self) -> bool:
        return self._cancel.is_set()

    def run(self):
        try:
            self._fn(self)
        except AuthError as ex:
            self._q.put(("auth", str(ex)))
        except XError as ex:
            self._q.put(("error", str(ex)))
        except Exception as ex:  # dernier filet, l'interface ne doit jamais mourir
            self._q.put(("error", _("Unexpected error: %s") % ex))
        finally:
            self._q.put(("done", None))


def _hr(parent, color=C["line"]):
    """Separateur hairline horizontal, plus discret qu'un trait colore."""
    f = tk.Frame(parent, height=1, bg=color)
    f.pack(fill="x")
    return f


def _box_image(fill: str, border: str, mark: str | None) -> tk.PhotoImage:
    """Une case de 18 px, avec une vraie coche : celle du theme clam est une croix, qu'on
    lit "non". Bord transparent a droite pour decoller le texte."""
    def mix(a, b, t):
        pairs = zip((a[1:3], a[3:5], a[5:7]), (b[1:3], b[3:5], b[5:7]))
        return "#" + "".join("%02x" % round(int(x, 16) * (1 - t) + int(y, 16) * t)
                             for x, y in pairs)

    def distance(x, y, x1, y1, x2, y2):
        t = max(0, min(1, ((x - x1) * (x2 - x1) + (y - y1) * (y2 - y1))
                       / ((x2 - x1) ** 2 + (y2 - y1) ** 2)))
        return ((x - x1 - t * (x2 - x1)) ** 2 + (y - y1 - t * (y2 - y1)) ** 2) ** 0.5

    img = tk.PhotoImage(width=26, height=18)
    for y in range(18):
        for x in range(18):
            color = border if min(x, y, 17 - x, 17 - y) < 1 else fill
            if mark:
                d = min(distance(x, y, 4, 9, 7, 12), distance(x, y, 7, 12, 13, 5))
                color = mix(color, mark, max(0, min(1, 1.6 - d)))
            img.put(color, (x, y))
    return img


class App(tk.Tk):
    LINE, PAGE = C["line"], C["page"]

    def __init__(self):
        super().__init__()
        self.title(APP_TITLE)

        self.q: queue.Queue = queue.Queue()
        self.worker: Worker | None = None
        self.records: list[dict] = []
        self.checked: set[str] = set()
        self.row_by_iid: dict[str, dict] = {}
        self.current: dict | None = None
        self.scanned = False         # `records` vient d'une lecture de ce compte
        self.dm: dict | None = None  # inventaire des messages prives, None = pas lu
        self.auto_on = False
        self.expired = False         # X a refuse la session de ce compte
        self._erasing = False
        self._then = None            # suite a lancer quand le travail en cours finit
        self.status_var = tk.StringVar(value=_("Ready."))
        self.account_var = tk.StringVar()
        self._gen = 0                # generation, pour annuler un remplissage en cours
        self._pending: list[dict] = []  # lignes filtrees a inserer par lots

        self._build_style()
        self.detail = ttk.Frame(self)
        self._build_layout(self.detail)
        self.simple = Simple(self)
        # Entree actionne le bouton au clavier, comme Espace (Tk ne lie qu'Espace).
        self.bind_class("TButton", "<Return>", lambda e: e.widget.invoke())
        self.show_simple()
        self._refresh_accounts()
        self.after(80, self._pump)
        self.protocol("WM_DELETE_WINDOW", self._on_close)

    # ------------------------------------------------------------------ style

    def _build_style(self):
        self.configure(bg=C["page"])
        s = ttk.Style(self)
        try:
            s.theme_use("clam")
        except tk.TclError:
            pass

        s.configure(".", background=C["page"], foreground=C["text"],
                    fieldbackground=C["sunken"], bordercolor=C["line"],
                    lightcolor=C["line2"], darkcolor=C["line2"],
                    focuscolor=C["accentT"], font=(FF, 10))
        s.configure("TFrame", background=C["page"])
        s.configure("TLabel", background=C["page"], foreground=C["text"])
        s.configure("Sub.TLabel", foreground=C["text2"])
        s.configure("Muted.TLabel", foreground=C["muted"])
        s.configure("Title.TLabel", foreground=C["text"], font=(FF_SEMI, 19))
        s.configure("Eyebrow.TLabel", foreground=C["muted"], font=(FF, 9))
        s.configure("Count.TLabel", foreground=C["text2"], font=(FF_MONO, 9))
        s.configure("H1.TLabel", foreground=C["text"], font=(FF_SEMI, 15))

        # Boutons : trois roles seulement.
        for name, bg, bgh, fg in (
                ("Accent", C["accent"], C["accentH"], C["on"]),
                ("Danger", C["danger"], C["dangerH"], C["on"]),
                ("Ghost",  C["ghost"],  C["ghostH"],  C["text2"])):
            s.configure("%s.TButton" % name, background=bg, foreground=fg,
                        borderwidth=0, relief="flat", padding=(14, 8),
                        font=(FF, 10))
            s.map("%s.TButton" % name,
                  background=[("disabled", C["off"]), ("pressed", bg),
                              ("active", bgh)],
                  foreground=[("disabled", C["offtext"])])
        s.configure("Ghost.TButton", bordercolor=C["line2"], borderwidth=1)
        # Bouton primaire un cran plus grand pour asseoir la hierarchie.
        s.configure("Accent.TButton", padding=(18, 9), font=(FF_SEMI, 10))
        s.configure("Danger.TButton", padding=(16, 9), font=(FF_SEMI, 10))

        s.configure("Big.TCheckbutton", font=(FF, 11), foreground=C["text"], padding=(0, 3))
        s.configure("Status.TLabel", foreground=C["text"], font=(FF_SEMI, 11))
        s.configure("Number.TLabel", foreground=C["text"], font=(FF_SEMI, 11))

        s.configure("TCombobox", fieldbackground=C["sunken"], background=C["ghost"],
                    foreground=C["text"], arrowcolor=C["text2"],
                    bordercolor=C["line2"], borderwidth=1, padding=(10, 7))
        s.map("TCombobox", fieldbackground=[("readonly", C["sunken"])],
              foreground=[("disabled", C["offtext"])],
              arrowcolor=[("disabled", C["off"])])

        s.configure("TCheckbutton", background=C["page"], foreground=C["text2"],
                    focuscolor=C["accentT"])
        s.map("TCheckbutton", background=[("disabled", C["page"]), ("active", C["page"])],
              foreground=[("disabled", C["muted"]), ("active", C["text"])])
        self._boxes = [_box_image(C["sunken"], C["muted"], None),
                       _box_image(C["accentT"], C["accentT"], C["page"]),
                       _box_image(C["off"], C["off"], C["muted"]),
                       _box_image(C["page"], C["off"], None)]
        s.element_create("Box.indicator", "image", self._boxes[0],
                         ("disabled", "selected", self._boxes[2]), ("disabled", self._boxes[3]),
                         ("selected", self._boxes[1]))
        s.layout("TCheckbutton", [("Checkbutton.padding", {"sticky": "nswe", "children": [
            ("Box.indicator", {"side": "left", "sticky": ""}),
            ("Checkbutton.focus", {"side": "left", "sticky": "w", "children": [
                ("Checkbutton.label", {"sticky": "nswe"})]})]})])

        s.configure("Treeview", background=C["sunken"], fieldbackground=C["sunken"],
                    foreground=C["text2"], rowheight=30, borderwidth=0,
                    font=(FF, 10))
        s.configure("Treeview.Heading", background=C["raised"], foreground=C["muted"],
                    relief="flat", font=(FF, 9), padding=(8, 6))
        s.map("Treeview.Heading", background=[("active", C["raised"])])
        s.map("Treeview", background=[("selected", C["cursor"])],
              foreground=[("selected", C["text"])])

        s.configure("TProgressbar", troughcolor=C["sunken"], background=C["accentT"],
                    borderwidth=0, thickness=4)
        s.configure("Vertical.TScrollbar", background=C["ghost"],
                    troughcolor=C["page"], bordercolor=C["page"],
                    arrowcolor=C["muted"])

    # ----------------------------------------------------------------- layout

    def show_simple(self):
        self.detail.pack_forget()
        self.simple.pack(fill="both", expand=True)
        self.minsize(640, 640)
        self.geometry("640x700")
        self.simple.sync()

    def show_detail(self):
        self.simple.pack_forget()
        self.detail.pack(fill="both", expand=True)
        self.minsize(920, 600)
        self.geometry("1080x720")
        self._repopulate()

    def _build_layout(self, root):
        # -- Entete : identite du produit, une phrase concrete ----------------
        head = ttk.Frame(root, padding=(SP["xl"], SP["lg"], SP["xl"], SP["md"]))
        head.pack(fill="x")
        ttk.Label(head, text="XWipe", style="Title.TLabel").pack(side="left")
        ttk.Label(head, text=_("  tick exactly what to erase"),
                  style="Muted.TLabel").pack(side="left", pady=(6, 0))
        ttk.Button(head, text=_("← Back"), style="Ghost.TButton",
                   command=self.show_simple).pack(side="right")

        # -- Barre compte : la 1re etape, action primaire a droite ------------
        acct_bar = ttk.Frame(root, padding=(SP["xl"], 0, SP["xl"], SP["md"]))
        acct_bar.pack(fill="x")
        ttk.Label(acct_bar, text=_("ACCOUNT"), style="Eyebrow.TLabel").pack(
            side="left", padx=(0, SP["sm"]), pady=(4, 0))
        self.account_menu = ttk.Combobox(acct_bar, textvariable=self.account_var,
                                         state="readonly", width=30)
        self.account_menu.pack(side="left")
        self.account_menu.bind("<<ComboboxSelected>>", lambda _e: self._on_pick_account(
            self.account_menu.current()))
        self.btn_import = ttk.Button(acct_bar, text=_("+  Import"), style="Ghost.TButton",
                                     command=self._open_import)
        self.btn_import.pack(side="left", padx=(SP["sm"], SP["xs"]))
        self.btn_remove = ttk.Button(acct_bar, text=_("Remove"), style="Ghost.TButton",
                                     command=self._remove_account)
        self.btn_remove.pack(side="left", padx=SP["xs"])
        self.btn_purge = ttk.Button(acct_bar, text=_("Erase backups"),
                                    style="Ghost.TButton", command=self._purge_local)
        self.btn_purge.pack(side="left", padx=SP["xs"])
        self.btn_scan = ttk.Button(acct_bar, text=_("⟳  Read the account"),
                                   style="Accent.TButton", command=self._scan)
        self.btn_scan.pack(side="right")

        _hr(root)

        # -- Barre de tri/selection : filtres + tout cocher + compteur --------
        filt = ttk.Frame(root, padding=(SP["xl"], SP["md"], SP["xl"], SP["md"]))
        filt.pack(fill="x")
        ttk.Label(filt, text=_("SHOW"), style="Eyebrow.TLabel").pack(
            side="left", padx=(0, SP["sm"]))
        self.cat_vars: dict[str, tk.BooleanVar] = {}
        for kind, _label in CATEGORIES:
            v = tk.BooleanVar(value=True)
            self.cat_vars[kind] = v
            ttk.Checkbutton(filt, text=_(LABELS[kind]), variable=v,
                            command=self._repopulate).pack(side="left", padx=(0, SP["md"]))
        self.count_lbl = ttk.Label(filt, text="", style="Count.TLabel")
        self.count_lbl.pack(side="right")
        ttk.Button(filt, text=_("Untick all"), style="Ghost.TButton",
                   command=self._check_none).pack(side="right", padx=(SP["sm"], SP["lg"]))
        ttk.Button(filt, text=_("Tick all (view)"), style="Ghost.TButton",
                   command=self._check_all).pack(side="right", padx=SP["xs"])

        # -- Recap par categorie : reconnaissance d'un coup d'oeil ------------
        brk = ttk.Frame(root, padding=(SP["xl"], 0, SP["xl"], SP["sm"]))
        brk.pack(fill="x")
        self.breakdown = ttk.Label(brk, text="", style="Muted.TLabel")
        self.breakdown.pack(side="left")

        # -- Table : surface enfoncee, bordure hairline, etat vide ------------
        mid = ttk.Frame(root, padding=(SP["xl"], 0, SP["xl"], 0))
        mid.pack(fill="both", expand=True)
        border = tk.Frame(mid, bg=C["line"])            # fausse bordure 1px
        border.pack(fill="both", expand=True)
        holder = tk.Frame(border, bg=C["sunken"])
        holder.pack(fill="both", expand=True, padx=1, pady=1)

        cols = ("check", "kind", "date", "text", "likes")
        self.tree = ttk.Treeview(holder, columns=cols, show="headings",
                                 selectmode="browse", height=7)
        for c, txt, w, anchor, stretch in (
                ("check", "", 40, "center", False), ("kind", _("TYPE"), 96, "w", False),
                ("date", _("DATE"), 150, "w", False), ("text", _("CONTENT"), 560, "w", True),
                ("likes", "♥", 58, "e", False)):  # metrique, distinct du type "Like"
            self.tree.heading(c, text=txt)
            self.tree.column(c, width=w, anchor=anchor, stretch=stretch)
        self.tree.tag_configure("on", background=C["sel"], foreground=C["text"])
        self.tree.tag_configure("off", background=C["sunken"])
        vs = ttk.Scrollbar(holder, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=vs.set)
        self.tree.pack(side="left", fill="both", expand=True)
        vs.pack(side="right", fill="y")
        self.tree.bind("<Button-1>", self._on_tree_click)
        self.tree.bind("<space>", self._toggle_focus_row)
        self.tree.bind("<Return>", self._toggle_focus_row)

        # Etat vide, pose par-dessus la table quand il n'y a rien a montrer.
        self.empty = tk.Frame(holder, bg=C["sunken"])
        self.empty_glyph = tk.Label(self.empty, text=CHECK_OFF, bg=C["sunken"],
                                    fg=C["line2"], font=(FF, 40))
        self.empty_glyph.pack()
        self.empty_title = tk.Label(self.empty, bg=C["sunken"], fg=C["text2"],
                                    font=(FF_SEMI, 13))
        self.empty_title.pack(pady=(SP["md"], SP["xs"]))
        self.empty_sub = tk.Label(self.empty, bg=C["sunken"], fg=C["muted"],
                                  font=(FF, 10), justify="center")
        self.empty_sub.pack()

        # -- Pied : progression + statut a gauche, actions a droite -----------
        _hr(root)
        foot = ttk.Frame(root, padding=(SP["xl"], SP["md"], SP["xl"], SP["md"]))
        foot.pack(fill="x")
        self.progress = ttk.Progressbar(foot, mode="determinate")
        self.progress.pack(fill="x", side="top", pady=(0, SP["md"]))
        row = ttk.Frame(foot)
        row.pack(fill="x")
        self.status = ttk.Label(row, textvariable=self.status_var, style="Sub.TLabel")
        self.status.pack(side="left")
        self.btn_delete = ttk.Button(row, text=_("Erase the selection"),
                                     style="Danger.TButton", command=self._delete,
                                     state="disabled")
        self.btn_delete.pack(side="right")
        self.btn_cancel = ttk.Button(row, text=_("Stop"), style="Ghost.TButton",
                                     command=self._cancel, state="disabled")
        self.btn_cancel.pack(side="right", padx=(0, SP["sm"]))

        # -- Journal d'activite : panneau discret, pas un terminal brut -------
        logwrap = ttk.Frame(root, padding=(SP["xl"], 0, SP["xl"], SP["lg"]))
        logwrap.pack(fill="x")
        ttk.Label(logwrap, text=_("ACTIVITY"), style="Eyebrow.TLabel").pack(
            anchor="w", pady=(0, SP["xs"]))
        self.logbox = scrolledtext.ScrolledText(
            logwrap, height=6, bg=C["sunken"], fg=C["text2"],
            insertbackground=C["text2"], relief="flat", highlightthickness=1,
            highlightbackground=C["line"], highlightcolor=C["line"],
            font=(FF_MONO, 9), padx=SP["md"], pady=SP["sm"], wrap="word")
        self.logbox.pack(fill="x")
        self.logbox.configure(state="disabled")
        self.logbox.tag_config("ts", foreground=C["muted"])
        for tag, col in (("ok", C["ok"]), ("warn", C["warn"]),
                         ("error", C["danger"]), ("info", C["text2"])):
            self.logbox.tag_config(tag, foreground=col)

        self._show_empty(True)

    # -------------------------------------------------------------- log / busy

    def log(self, msg: str, level: str = "info"):
        self.logbox.configure(state="normal")
        self.logbox.insert("end", time.strftime("%H:%M:%S "), "ts")
        self.logbox.insert("end", msg + "\n", level)
        self.logbox.see("end")
        self.logbox.configure(state="disabled")

    def _busy(self, on: bool):
        state = "disabled" if on else "normal"
        for b in (self.btn_import, self.btn_scan, self.btn_delete, self.btn_remove, self.btn_purge):
            b.configure(state=state)
        self.account_menu.configure(state="disabled" if on else "readonly")
        self.btn_cancel.configure(state="normal" if on else "disabled")
        if not on:
            self._sync_delete_button()
        self.simple.sync()

    def _bars(self, **kw):
        for bar in (self.progress, self.simple.progress):
            bar.configure(**kw)

    # ------------------------------------------------------------ comptes

    def _refresh_accounts(self):
        self.accounts = acct.load_accounts()
        labels = ["@%s" % (a.get("screen_name") or a["rest_id"]) for a in self.accounts]
        for menu in (self.account_menu, self.simple.account_menu):
            menu.configure(values=labels)
        if self.accounts and not self.current:
            self._on_pick_account(0)
        elif not self.accounts:
            self.account_var.set("")
            self.current, self.records, self.dm, self.auto_on = None, [], None, False
            self._repopulate()
            self.simple.sync()

    def _on_pick_account(self, i: int):
        if i < 0 or i >= len(self.accounts):
            return
        self.current = self.accounts[i]
        for menu in (self.account_menu, self.simple.account_menu):
            menu.current(i)
        self.expired = False
        self._forget()
        self.simple.reset()
        try:
            self.auto_on = auto.refresh(self.current["rest_id"])
        except XError as ex:
            self.auto_on = False
            self.log(say(str(ex)), "error")
        self.simple.every = (auto.read(self.current["rest_id"], "auto.json").get("every", "hour")
                             if self.auto_on else "hour")
        self.status_var.set(_("Account @%s ready.") % (self.current.get("screen_name") or "?"))
        self._scan()

    def _forget(self):
        """Ce qui a ete lu ne vaut plus : rien n'est propose tant qu'on n'a pas relu."""
        self.records, self.dm, self.scanned = [], None, False
        self.checked.clear()
        self._repopulate()
        self.simple.sync()

    def _remove_account(self):
        if not self.current or self.worker:
            return
        if messagebox.askyesno(
                _("Remove the account"),
                _("Remove @%s from XWipe?\n\nThis erases its session from this PC and turns "
                  "off automatic erasing. Your X account is not touched.")
                % (self.current.get("screen_name") or "?"), default="no", parent=self):
            try:
                auto.disable(self.current["rest_id"])
            except XError as ex:  # sans sa session, la tache s'arretera d'elle-meme
                messagebox.showerror(APP_TITLE, say(str(ex)), parent=self)
            acct.remove_account(self.current["rest_id"])
            self.current = None
            self._refresh_accounts()
            self.status_var.set(_("Account removed from XWipe."))

    def _purge_local(self):
        """Efface du disque les sauvegardes locales : l'archive garde le texte
        de ce qui a ete lu, "supprime" doit valoir aussi en local."""
        if not self.current or self.worker:
            return
        if not messagebox.askyesno(
                _("Erase local backups"),
                _("Erase the local backups of @%s?\n\nXWipe overwrites, then deletes the "
                  "copies it kept on this PC (they hold the text of what was read). Your X "
                  "account is not touched.\n\nOn an SSD, this is not guaranteed at hardware "
                  "level.") % (self.current.get("screen_name") or "?"),
                icon="warning", default="no"):
            return
        rest_id = self.current["rest_id"]
        self.status_var.set(_("Erasing local backups..."))

        def job(_w):
            n = Store(acct.data_dir(), rest_id).shred_archives()
            text = _("Local backups erased: %d.") % n
            self.q.put(("log", (text, "ok" if n else "info")))
            self.q.put(("status", text))

        self.worker = Worker(job, self.q)
        self._busy(True)
        self.worker.start()

    # ------------------------------------------------------------ import

    def sign_in(self):
        """Connexion dans une fenetre de navigateur a part, sans cookie a copier."""
        if self.worker:
            return
        self.status_var.set(_("Sign in to X in the window that just opened. Waiting..."))
        self._bars(mode="indeterminate")
        self.simple.progress.start(12)

        def job(w):
            auth, ct0 = login.sign_in(w.cancelled)
            self.q.put(("status", _("Checking the session with X...")))
            who = XClient(auth, ct0).viewer()
            if w.cancelled():
                return
            entry = acct.upsert_account(who["rest_id"], who["screen_name"], who["name"],
                                        auth, ct0)
            self.q.put(("signed_in", entry))

        self.worker = Worker(job, self.q)
        self._busy(True)
        self.worker.start()

    def _open_import(self):
        ImportDialog(self, on_done=self._after_import)

    def _after_import(self, entry: dict):
        self.current = entry
        self._refresh_accounts()
        self.log(_("Account @%s added.") % (entry.get("screen_name") or "?"), "ok")
        self._on_pick_account([a["rest_id"] for a in self.accounts].index(entry["rest_id"]))

    # ------------------------------------------------------------ tableau

    def _show_empty(self, show: bool, filtered: bool = False):
        if show:
            if filtered:
                self.empty_glyph.configure(text="☷")
                self.empty_title.configure(text=_("Nothing for this filter"))
                self.empty_sub.configure(
                    text=_("Tick a type next to SHOW to see more."))
            elif self.current:
                self.empty_glyph.configure(text="⟳")
                self.empty_title.configure(text=_("Account ready to be read"))
                self.empty_sub.configure(
                    text=_("Click Read the account to load tweets, replies, retweets and "
                           "likes."))
            else:
                self.empty_glyph.configure(text=CHECK_OFF)
                self.empty_title.configure(text=_("No account"))
                self.empty_sub.configure(
                    text=_("Go back and sign in to X to start."))
            self.empty.place(relx=0.5, rely=0.5, anchor="center")
        else:
            self.empty.place_forget()

    KINDS = {"tweet": "Tweet", "reply": "Reply", "retweet": "Retweet",
             "like": "Like"}

    def _update_breakdown(self):
        self.breakdown.configure(text=_by_kind(self.records, "   ·   "))

    def _repopulate(self):
        # Insertion par lots : un compte peut avoir des milliers de likes, tout
        # inserer d'un coup gelerait l'interface. Une generation annule un
        # remplissage encore en cours si un filtre change entre-temps.
        self._gen += 1
        gen = self._gen
        self.tree.delete(*self.tree.get_children())
        self.row_by_iid.clear()
        default_on = tk.BooleanVar(value=True)
        self._pending = [r for r in self.records
                         if self.cat_vars.get(r["kind"], default_on).get()]
        self._update_breakdown()
        if not self._pending:
            self._update_counts(0)
            return
        self._insert_batch(gen, 0)

    def _insert_batch(self, gen: int, start: int):
        if gen != self._gen:
            return
        for rec in self._pending[start:start + 400]:
            on = rec["id"] in self.checked
            text = (rec.get("text") or "").replace("\n", " ")
            if len(text) > 120:
                text = text[:117] + "..."
            iid = self.tree.insert(
                "", "end", tags=("on" if on else "off",),
                values=(CHECK_ON if on else CHECK_OFF,
                        _(self.KINDS[rec["kind"]]),
                        (rec.get("created_at") or "")[:16], text,
                        rec.get("likes") or 0))
            self.row_by_iid[iid] = rec
        done = min(start + 400, len(self._pending))
        if done < len(self._pending):
            self._update_counts(done, partial=True)
            self.after(1, lambda: self._insert_batch(gen, done))
        else:
            self._update_counts(done)

    def _update_counts(self, shown: int, partial: bool = False):
        total = len(self.records)
        self.count_lbl.configure(
            text=_("%s shown / %s  |  %s selected")
            % (num(shown), num(total), num(len(self.checked))) + ("  ..." if partial else ""))
        if not partial:
            self._show_empty(shown == 0, filtered=(total > 0 and shown == 0))
        self._sync_delete_button()

    def _sync_delete_button(self):
        n = len(self.checked)
        self.btn_delete.configure(
            text=_("Erase the selection (%s)") % num(n) if n else _("Erase the selection"),
            state="normal" if (n and self.worker is None) else "disabled")

    def _set_row(self, iid: str, rec: dict, on: bool):
        if on:
            self.checked.add(rec["id"])
        else:
            self.checked.discard(rec["id"])
        self.tree.set(iid, "check", CHECK_ON if on else CHECK_OFF)
        self.tree.item(iid, tags=("on" if on else "off",))

    def _on_tree_click(self, event):
        if self.worker or self.tree.identify_region(event.x, event.y) != "cell":
            return
        iid = self.tree.identify_row(event.y)
        rec = self.row_by_iid.get(iid)
        if not rec:
            return
        self._set_row(iid, rec, rec["id"] not in self.checked)
        self._update_counts(len(self.tree.get_children()))

    def _toggle_focus_row(self, _event=None):
        iid = self.tree.focus()
        rec = self.row_by_iid.get(iid)
        if not rec or self.worker:
            return "break"
        self._set_row(iid, rec, rec["id"] not in self.checked)
        self._update_counts(len(self.tree.get_children()))
        return "break"

    def _bulk_check(self, on: bool):
        # Agit sur toute la vue filtree (_pending), pas seulement les lignes deja
        # inserees : les lignes restantes liront `checked` a leur insertion.
        if self.worker:
            return
        for rec in self._pending:
            if on:
                self.checked.add(rec["id"])
            else:
                self.checked.discard(rec["id"])
        for iid in self.tree.get_children():
            self.tree.set(iid, "check", CHECK_ON if on else CHECK_OFF)
            self.tree.item(iid, tags=("on" if on else "off",))
        self._update_counts(len(self._pending))

    def _check_all(self):
        self._bulk_check(True)

    def _check_none(self):
        # Les lignes masquees par un filtre aussi : ce qu'on ne voit plus ne part pas.
        if not self.worker:
            self.checked.clear()
        self._bulk_check(False)

    # ------------------------------------------------------------ actions

    def _make_engine(self) -> tuple[Engine, XClient]:
        auth, ct0 = acct.credentials_of(self.current)
        client = XClient(auth, ct0, log=lambda m, l="info": self.q.put(("log", (m, l))))
        store = Store(acct.data_dir(), self.current["rest_id"])
        engine = Engine(
            client, self.current["rest_id"], store,
            log=lambda m, l="info": self.q.put(("log", (m, l))),
            progress=lambda phase, cur, tot, extra="":
                self.q.put(("progress", (phase, cur, tot, extra))),
            should_stop=lambda: self.worker is not None and self.worker.cancelled())
        return engine, client

    def _messages_client(self) -> auto.Client:
        client = auto.Client(*acct.credentials_of(self.current),
                             log=lambda m, l="info": self.q.put(("log", (m, l))))
        client.set_stop_check(self.worker.cancelled)
        return client

    def _scan(self, only_messages: bool = False):
        if not self.current or self.worker:
            return
        messages, rest_id = self.simple.vars["dm"].get(), self.current["rest_id"]
        self._bars(mode="indeterminate")
        self.simple.progress.start(12)
        self.progress.start(12)
        self.status_var.set(_("Reading the account..."))

        def job(w):
            if not only_messages:
                engine, client = self._make_engine()
                records = engine.scan()
                self.q.put(("records", (records, not client.incomplete and not w.cancelled())))
            if messages:
                self.q.put(("status", _("Reading private messages...")))
                try:
                    inv = auto.wipe_dms.inventory(self._messages_client(), rest_id)
                except AuthError:
                    raise
                except XError as ex:
                    raise XError(_("Private messages could not be read: %s") % say(str(ex))) from ex
                self.q.put(("messages", inv))

        self.worker = Worker(job, self.q)
        self._busy(True)
        self.worker.start()

    def _delete(self):
        self._erase([r for r in self.records if r["id"] in self.checked])

    def _erase(self, sel: list[dict], dm: dict | None = None):
        """Supprime exactement ce qui a ete montre et compte, apres confirmation."""
        talks = len(dm["reach"]) if dm else 0
        if not self.current or self.worker or not (sel or talks):
            return
        what = _by_kind(sel, "\n") if sel else ""
        if talks:
            what += "%s%s\n%s" % ("\n" if what else "", count(
                talks, _("private conversation"), _("private conversations")),
                _("Erased for you only: the other person keeps their copy."))
        if not messagebox.askyesno(
                _("Erase for good?"),
                _("Erase %s from @%s?\n\n%s\n\nThis is permanent on X: nobody can bring them "
                  "back. A copy of what is erased stays on this PC.") % (
                    count(len(sel) + talks, _("item"), _("items")),
                    self.current.get("screen_name") or "?", what),
                icon="warning", default="no", parent=self):
            return
        rest_id = self.current["rest_id"]
        self.checked = {r["id"] for r in sel}
        self._erasing = True
        self._bars(mode="determinate", value=0)
        self.status_var.set(_("Erasing..."))

        def job(_w):
            with auto.only_one(rest_id):
                engine, _client = self._make_engine()
                res, out = engine.delete_selection(sel), None
                if talks and not self.worker.cancelled():
                    self.q.put(("status", _("Erasing private messages...")))
                    try:
                        out = auto.wipe_messages(self._messages_client(), rest_id, dm)
                    except XError as ex:  # ne pas perdre le resultat des publications
                        out = {"error": str(ex), "unverified": talks}
            self.q.put(("result", (res, out)))

        self.worker = Worker(job, self.q)
        self._busy(True)
        self.worker.start()

    def _cancel(self):
        if self.worker:
            self.worker.cancel()
            self.status_var.set(_("Stopping..."))

    # ------------------------------------------------------------ pump

    def _pump(self):
        try:
            while True:
                kind, payload = self.q.get_nowait()
                if kind == "log":
                    self.log(say(payload[0]), *payload[1:])
                elif kind == "status":
                    self.status_var.set(payload)
                elif kind == "progress":
                    self._on_progress(*payload)
                elif kind == "records":
                    self.records, complete = payload
                    self.scanned = True
                    self.checked.clear()
                    self._repopulate()
                    self.status_var.set(
                        _("%s found.") % count(len(self.records), _("item"), _("items"))
                        if complete else _("Count may be too low: X did not answer to the end. "
                                           "Count again."))
                elif kind == "messages":
                    self.dm = payload
                    self.status_var.set(_("%s found.") % count(
                        len(payload["reach"]), _("private conversation"),
                        _("private conversations")))
                elif kind == "signed_in":
                    self._then = lambda entry=payload: self._after_import(entry)
                elif kind == "result":
                    self._on_result(*payload)
                elif kind == "auth":
                    self.log(say(payload), "error")
                    self._on_error(_("X ended your session. Sign in again to go on."))
                    self.expired = True
                    self._forget()
                    self.show_simple()
                elif kind == "error":
                    self.log(say(payload), "error")
                    self._on_error(say(payload))
                elif kind == "done":
                    self._on_worker_done()
        except queue.Empty:
            pass
        self.after(80, self._pump)

    def _on_error(self, text: str):
        if self._erasing:  # une partie a pu partir : ce qui etait compte ne vaut plus
            self._forget()
        self.status_var.set(text)

    def _on_progress(self, phase, cur, tot, extra):
        if phase == "scan":
            self.status_var.set(_("Reading... %s found") % num(cur))
        elif tot:
            self._bars(maximum=tot, value=cur)
            self.status_var.set((_("Erasing %s of %s") if phase == "delete" else
                                 _("Checking on X %s of %s")) % (num(cur), num(tot)))

    def _on_result(self, res, dm=None):
        dm = dm or {}
        pending = max(len(self.checked - res.removed), res.failed + res.unverified)
        left = pending + dm.get("failed", 0) + dm.get("unverified", 0)
        word = _("Incomplete") if left or dm.get("error") else _("Done")
        self.records = [r for r in self.records if r["id"] not in res.removed]
        self.checked.clear()
        if dm:
            self.dm = None  # a relire : X a deux vues des messages
        self._repopulate()
        msg = ", ".join(text % num(n) for n, text in (
            (res.deleted, _("%s erased")), (res.skipped, _("%s already gone")),
            (res.failed, _("%s failed")), (res.unverified, _("%s not confirmed by X")),
            (pending - res.failed - res.unverified, _("%s not processed")),
            (dm.get("failed", 0), _("%s private conversations still there")),
            (dm.get("unverified", 0), _("%s private conversations not confirmed by X")))
            if n > 0)
        if dm.get("deleted"):
            msg += (", " if msg else "") + _("%s erased on your side") % count(
                dm["deleted"], _("private conversation"), _("private conversations"))
        text = _("%s: %s") % (word, msg or _("%s erased") % 0)
        self.log(text, "warn" if left or dm.get("error") else "ok")
        self.status_var.set(text)
        errors = [": ".join(say(part) for part in e.split(" : ", 1)) for e in res.errors[:6]]
        if dm.get("error"):
            errors.append(say(dm["error"]))
        if errors:
            messagebox.showwarning(_("Some items are left"),
                                   _("%s\n\nFirst problems:\n%s") % (msg, "\n".join(errors)),
                                   parent=self)

    def _on_worker_done(self):
        self.worker, self._erasing = None, False
        self.progress.stop()
        self.simple.progress.stop()
        self._bars(mode="determinate", value=0)
        self._busy(False)
        then, self._then = self._then, None
        if then:
            then()

    def _on_close(self):
        if self.worker:
            self.worker.cancel()
            self.withdraw()
            self.worker.join(15)  # le temps de refermer la fenetre de connexion
        self.destroy()


class ImportDialog(tk.Toplevel):
    """Fenetre d'import : coller des cookies, l'identite est verifiee cote X."""

    def __init__(self, master: App, on_done):
        super().__init__(master)
        self.master_app = master
        self.on_done = on_done
        self.title(_("Import an account"))
        self.configure(bg=C["page"])
        self.geometry("580x560")
        self.minsize(520, 500)
        self.transient(master)
        self.grab_set()
        self.q: queue.Queue = queue.Queue()
        self.worker: Worker | None = None
        self._build()
        self.after(80, self._pump)

    def _build(self):
        pad = {"padx": SP["xl"]}
        ttk.Label(self, text=_("Import an account"), style="Title.TLabel").pack(
            anchor="w", pady=(SP["xl"], SP["xs"]), **pad)
        ttk.Label(self, text=_("The backup way, with the EditThisCookie extension"),
                  style="Sub.TLabel").pack(anchor="w", **pad)
        steps = tk.Frame(self, bg=C["page"])
        steps.pack(anchor="w", fill="x", pady=(SP["sm"], SP["md"]), **pad)
        for n, t in enumerate((
                _("go to x.com, signed in to your account,"),
                _("click the EditThisCookie icon, then Export,"),
                _("paste everything here. XWipe finds auth_token and ct0.")), 1):
            line = tk.Frame(steps, bg=C["page"])
            line.pack(anchor="w", fill="x", pady=1)
            tk.Label(line, text=str(n), bg=C["accent"], fg=C["on"], width=2,
                     font=(FF_SEMI, 9)).pack(side="left", padx=(0, SP["sm"]))
            tk.Label(line, text=t, bg=C["page"], fg=C["text2"],
                     font=(FF, 10), anchor="w").pack(side="left")
        ttk.Label(self, style="Muted.TLabel", justify="left", wraplength=520, text=_(
            "Also accepted: the Cookie header copied from the F12 tools, or the two values "
            "auth_token and ct0 one under the other. Nothing is sent elsewhere: XWipe talks to "
            "x.com directly and keeps the cookies encrypted on this PC.")).pack(anchor="w", **pad)

        wrap = tk.Frame(self, bg=C["line"])
        wrap.pack(fill="both", expand=True, pady=SP["md"], **pad)
        self.text = tk.Text(wrap, height=8, bg=C["sunken"], fg=C["text"],
                            insertbackground=C["text"], relief="flat",
                            font=(FF_MONO, 9), padx=SP["md"], pady=SP["sm"], wrap="none")
        self.text.pack(fill="both", expand=True, padx=1, pady=1)

        self.msg = ttk.Label(self, text="", style="Muted.TLabel", wraplength=520,
                             justify="left")
        self.msg.pack(anchor="w", **pad)

        row = ttk.Frame(self)
        row.pack(fill="x", pady=SP["lg"], **pad)
        self.btn_ok = ttk.Button(row, text=_("Check and import"),
                                 style="Accent.TButton", command=self._import)
        self.btn_ok.pack(side="right")
        ttk.Button(row, text=_("Cancel"), style="Ghost.TButton",
                   command=self.destroy).pack(side="right", padx=(0, SP["sm"]))

    def destroy(self):
        if self.worker:
            self.worker.cancel()
        super().destroy()

    def _import(self):
        raw = self.text.get("1.0", "end")
        try:
            auth, ct0 = acct.parse_credentials(raw)
        except acct.ImportError_ as ex:
            self.msg.configure(text=say(str(ex)), foreground=C["danger"])
            return
        self.msg.configure(text=_("Checking the session with X..."),
                           foreground=C["muted"])
        self.btn_ok.configure(state="disabled")

        def job(w):
            client = XClient(auth, ct0)
            who = client.viewer()
            if w.cancelled():
                return
            entry = acct.upsert_account(who["rest_id"], who["screen_name"],
                                        who["name"], auth, ct0)
            self.q.put(("ok", (entry, who)))

        self.worker = Worker(job, self.q)
        self.worker.start()

    def _pump(self):
        try:
            while True:
                kind, payload = self.q.get_nowait()
                if kind == "ok":
                    entry, who = payload
                    self.on_done(entry)
                    self.destroy()
                    return
                elif kind in ("auth", "error"):
                    self.msg.configure(text=say(payload), foreground=C["danger"])
                    self.btn_ok.configure(state="normal")
                elif kind == "done":
                    self.worker = None
        except queue.Empty:
            pass
        if self.winfo_exists():
            self.after(80, self._pump)


def main():
    if len(sys.argv) == 3 and sys.argv[1] == "--auto":  # la tache planifiee, sans fenetre
        sys.exit(auto.run(sys.argv[2]))
    App().mainloop()


if __name__ == "__main__":
    main()
