"""Offline tests of userscript/xwipe-dms.user.js on a fake X Chat page. Nothing reaches x.com.

    pip install playwright && python -m playwright install chromium
    python test_userscript.py [other.user.js [test_name ...]]

The fake page copies what the script depends on: nested shadow roots, a virtual list, a menu that
only opens on a full right click and fills in late, a dialog that takes the focus. Time runs 40
times faster. Every id is made up.
"""
import json
import os
import sys
import threading
from concurrent.futures import ThreadPoolExecutor

from playwright.sync_api import sync_playwright

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPT = sys.argv[1] if len(sys.argv) > 1 else os.path.join(HERE, "userscript", "xwipe-dms.user.js")
ME = "42"
HOUR = 3600 * 1000
RESULTS = threading.local()  # the tests run side by side

FAST = """(() => {
  const speed = 40, start = Date.now(), now = Date.now.bind(Date), perf = performance.now.bind(performance);
  const timeout = setTimeout, interval = setInterval;
  Date.now = () => start + (now() - start) * speed;
  performance.now = () => perf() * speed;
  window.__pageTimeout = (fn, ms) => timeout(fn, ms / speed);
  window.setTimeout = (fn, ms = 0, ...a) => timeout(fn, Math.max(ms, window.__minTimer || 0) / speed, ...a);
  window.setInterval = (fn, ms, ...a) => interval(fn, ms / speed, ...a);
  const store = STORE;
  window.__store = store; window.__menu = {}; window.__logs = [];
  window.GM_getValue = (k, d) => (k in store ? store[k] : d);
  window.GM_setValue = (k, v) => { store[k] = v; };
  window.GM_registerMenuCommand = (text, fn, o) => { window.__menu[o.id] = { text, fn }; };
  for (const k of ['log', 'info', 'warn', 'error', 'debug']) console[k] = (...a) => window.__logs.push(a.join(' '));
})();"""

PAGE = """<!doctype html><meta charset="utf-8"><body><div id="host"></div><script>
const O = OPTIONS;
const FR = { del: 'Supprimer la conversation', leave: 'Quitter la conversation', ok: 'Confirmer', no: 'Annuler',
  text: 'Cette conversation sera supprimée de votre boîte de réception. Les autres personnes de la conversation pourront toujours la voir.' };
const EN = { del: 'Delete conversation', leave: 'Leave conversation', ok: 'Confirm', no: 'Cancel',
  text: 'This conversation will be deleted from your inbox. Other people in the conversation will still be able to see it.' };
const T = { ...(O.lang === 'en' ? EN : FR), ...O.texts };
let ids = O.ids.slice();
const S = window.__x = { deleted: [], opened: [], confirms: 0, steals: 0, ids: () => ids, add: (...more) => { ids.push(...more); draw(); } };
const outer = document.getElementById('host').attachShadow({ mode: 'open' });
const mid = outer.appendChild(document.createElement('div')).attachShadow({ mode: 'open' });
mid.innerHTML = `<style>[data-testid=dm-conversation-scroller]{height:300px;overflow:auto;position:relative}
 .row{position:absolute;height:60px;width:300px}a{display:block;height:60px}</style>
 <input id="search"><div id="inbox"></div><div data-testid="dm-grok-bot-item-7"><a>bot</a></div><div id="portal"></div>`;
const inbox = mid.getElementById('inbox'), portal = mid.getElementById('portal');
const el = (tag, attrs = {}, text = '') => {
  const e = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) e.setAttribute(k, v);
  e.textContent = text; return e;
};
let list, body;
function draw() {
  if (!ids.length) { inbox.replaceChildren(el('div', { 'data-testid': 'dm-empty-inbox' }, 'empty')); list = null; return; }
  if (!list) {
    list = el('div', { 'data-testid': 'dm-conversation-scroller' }); body = el('div');
    list.append(body); inbox.replaceChildren(list); list.addEventListener('scroll', draw);
  }
  body.style.height = ids.length * 60 + 'px';
  const first = Math.floor(list.scrollTop / 60);
  body.replaceChildren(...ids.slice(first, first + 7).map((id, i) => {
    const row = el('div', { 'data-testid': 'dm-conversation-item-' + id, 'data-selected': id === O.selected, class: 'row' });
    row.style.top = (first + i) * 60 + 'px';
    const a = el('a', {}, 'SECRET NAME'); row.append(a);
    let steps = [];
    for (const t of ['pointerdown', 'mousedown', 'pointerup', 'mouseup'])
      a.addEventListener(t, (e) => { if (e.button === 2 && e.composed) steps.push(t); });
    a.addEventListener('contextmenu', (e) => {
      if (steps.join() === 'pointerdown,mousedown,pointerup,mouseup' && e.clientX > 0) openMenu(id);
      steps = [];
    });
    a.addEventListener('click', () => S.opened.push(id));
    return row;
  }));
}
function item(menu, text, fn) {
  const i = el('div', { role: 'menuitem' }, text); i.addEventListener('click', () => { menu.remove(); fn(); }); menu.append(i);
}
function openMenu(id) {
  const menu = el('div', { role: 'menu', 'data-state': 'open' }); portal.append(menu);
  menu.addEventListener('keydown', (e) => { if (e.key === 'Escape') menu.remove(); });
  item(menu, 'Open in a new tab', () => S.opened.push(id));
  __pageTimeout(() => item(menu, id.startsWith('g') ? T.leave : T.del, () => openDialog(id)), 300);
}
function openDialog(id) {
  const dialog = el('div', { role: 'dialog' });
  const no = el('button', {}, T.no), ok = el('button', {}, T.ok);
  dialog.append(el('h2', {}, T.title || T.del), el('p', {}, T.text));
  if (O.checkbox) dialog.append(el('input', { type: 'checkbox' }));
  dialog.append(no, ok); portal.append(dialog); no.focus();
  no.addEventListener('click', () => dialog.remove());
  ok.addEventListener('click', () => {
    S.confirms++; dialog.remove();
    if ((O.refused || []).includes(id) || O.refused === 'all') return;
    __pageTimeout(() => {
      ids = ids.filter((x) => x !== id); S.deleted.push(id); draw();
      if (O.back === id) __pageTimeout(() => { ids.push(id); draw(); }, 600);
    }, 400);
  });
}
const focus = HTMLElement.prototype.focus;
draw();
if (O.typing) mid.getElementById('search').focus();
window.focus = window.open = () => { S.steals++; };
</script>"""


def check(name, ok):
    RESULTS.lines.append((bool(ok), name))


class Chat:
    """One fake tab. By default: set for account 42, French, the last run long ago."""

    def __init__(self, browser, ids, store=None, path="/i/chat", min_timer=0, **options):
        self.errors = []
        self.page = browser.new_page()
        self.page.on("pageerror", lambda e: self.errors.append(str(e)))
        html = PAGE.replace("OPTIONS", json.dumps({"ids": ids, **options}))
        self.page.route("**/*", lambda r: r.fulfill(body=html, content_type="text/html"))
        store = {"account": ME, "on": True} if store is None else store
        self.page.add_init_script("window.__minTimer = %d;" % min_timer + FAST.replace("STORE", json.dumps(store)))
        self.page.goto("https://x.com" + path)
        self.page.add_script_tag(path=SCRIPT)

    def get(self, js):
        return self.page.evaluate(js)

    def until_run(self, seconds=40):
        """The result of the first run to end, or None."""
        try:
            self.page.wait_for_function("window.__store.last && window.__store.last.at > Date.now() - %d" % HOUR,
                                        timeout=seconds * 1000)
        except Exception:
            return None
        last = self.get("window.__store.last")
        return {k: v for k, v in last.items() if k != "at"}

    def idle(self, minutes=6):
        """Lets fake time pass. True when nothing at all was touched."""
        self.page.wait_for_timeout(minutes * 60 * 1000 / 40)
        return self.get("window.__x.confirms") == 0 and self.get("window.__x.opened") == [] \
            and self.get("window.__store.last === undefined")


def chats(n, sep="-"):
    return ["%s%s%d" % (ME, sep, 100 + i) if i % 2 else "%d%s%s" % (100 + i, sep, ME) for i in range(n)]


def test_deletes(browser):
    """deletes every one-to-one conversation"""
    kept = ["g900", "42:42"]
    for lang in ("fr", "en"):
        c = Chat(browser, chats(13) + kept + chats(14, ":")[13:], lang=lang)
        check("%s: long list emptied, groups and note to self kept" % lang,
              c.until_run() == {"deleted": 14, "left": 0} and c.get("window.__x.ids()") == kept)
        check("%s: one confirmation each, no conversation or tab opened" % lang,
              c.get("[window.__x.confirms, window.__x.opened.length, window.__x.steals]") == [14, 0, 0])
        logs = c.get("window.__logs.join('|')")
        check("%s: log holds counts only" % lang, "deleted" in logs and "SECRET" not in logs
              and "42" not in logs and "10" not in logs)
        check("%s: no script error" % lang, c.errors == [])
    c = Chat(browser, chats(3))
    check("emptied inbox is a success", c.until_run() == {"deleted": 3, "left": 0})


def test_account(browser):
    """account"""
    check("not configured -> nothing", Chat(browser, chats(4), store={}).idle())
    c = Chat(browser, chats(4), store={"account": "77", "on": True})
    check("other account open -> nothing", c.until_run() == {"deleted": 0, "left": 4, "note": "other account"}
          and c.get("window.__x.confirms") == 0)
    c = Chat(browser, ["42-100"])
    check("one conversation proves no account -> nothing",
          c.until_run() == {"deleted": 0, "left": 1, "note": "account not proven"} and c.get("window.__x.confirms") == 0)
    c = Chat(browser, ["42-100", "42:42"])
    check("control: the note to self proves it", c.until_run() == {"deleted": 1, "left": 0})
    c = Chat(browser, ["42-100", "42-101", "77-102"])
    check("mixed owners -> nothing", c.until_run()["note"] == "account not proven" and c.get("window.__x.confirms") == 0)


def test_confirmation(browser):
    """unexpected confirmation"""
    keep = "Les autres personnes de la conversation pourront toujours la voir."
    for name, options in (
            ("deleted for everyone", {"texts": {"text": "Cette conversation sera supprimée pour tous."}}),
            ("unknown language", {"texts": {"text": "Andere können sie weiterhin sehen."}}),
            ("both sentences", {"texts": {"text": keep + " Supprimer pour tous ?"}}),
            ("leaves a group", {"texts": {"title": "Quitter la conversation"}}),
            ("extra checkbox", {"checkbox": True}),
            ("unknown button", {"texts": {"ok": "Continuer"}})):
        c = Chat(browser, chats(3), **options)
        check("%s -> not confirmed, switched off" % name, c.until_run() == {"note": "unexpected confirmation"}
              and c.get("window.__x.confirms") == 0 and c.get("window.__store.on") is False)


def test_do_not_disturb(browser):
    """does not disturb"""
    check("conversation open -> nothing", Chat(browser, chats(3), path="/i/chat/42-100").idle())
    check("conversation selected -> nothing", Chat(browser, chats(3), selected="42-101").idle())
    check("other page of X -> nothing", Chat(browser, chats(3), path="/home").idle())
    check("typing -> nothing", Chat(browser, chats(3), typing=True).idle())


def test_keys(browser):
    """a key in the page"""
    c = Chat(browser, chats(3))
    for _ in range(12):
        c.page.keyboard.press("Shift")
        c.page.wait_for_timeout(600)
    check("keys pressed all along -> nothing", c.get("window.__x.confirms") == 0)
    check("control: runs once left alone", c.until_run() == {"deleted": 3, "left": 0})
    c = Chat(browser, chats(12))
    c.page.wait_for_function("window.__x.deleted.length >= 2", timeout=30000)
    c.page.keyboard.press("Shift")
    c.page.wait_for_timeout(1200)
    n = c.get("window.__x.confirms")
    check("a key stops a run, popups closed", n < 12 and c.get(
        "document.getElementById('host').shadowRoot.querySelector('div').shadowRoot"
        ".querySelectorAll('[role=menu],[role=dialog]').length") == 0)


def test_switch_and_hour(browser):
    """switch and schedule"""
    c = Chat(browser, chats(12))
    check("menu says on", "stop" in c.get("window.__menu.state.text") or "arr" in c.get("window.__menu.state.text"))
    c.page.wait_for_function("window.__x.deleted.length >= 2", timeout=30000)
    c.get("window.__menu.state.fn()")
    c.page.wait_for_timeout(600)
    n = c.get("window.__x.confirms")
    c.page.wait_for_timeout(6000)
    check("stop ends the run for good", n < 12 and c.get("window.__x.confirms") == n)
    c = Chat(browser, chats(3), store={})
    c.page.on("dialog", lambda d: d.accept(d.default_value))
    c.get("window.__menu.state.fn()")
    check("turning on offers the account shown", c.get("window.__store") == {"account": ME, "on": True})
    c = Chat(browser, chats(3))
    c.until_run()
    c.get("window.__x.add('42-500', '42-501')")
    at = c.get("window.__store.last.at -= 50 * 60 * 1000")
    c.page.wait_for_timeout(6 * 60 * 1000 / 40)
    check("nothing during the hour", c.get("window.__store.last.at") == at and len(c.get("window.__x.ids()")) == 2)
    c.get("window.__store.last.at -= %d" % HOUR)
    check("control: the next hour deletes what arrived", c.until_run() == {"deleted": 2, "left": 0})


def test_refused(browser):
    """X refuses"""
    c = Chat(browser, chats(6), refused=["42-101"])
    check("one refused -> the others go, it is counted left", c.until_run() == {"deleted": 5, "left": 1})
    c = Chat(browser, chats(9), refused="all")
    check("three refusals in a row -> stops", c.until_run() == {"deleted": 0, "left": 9}
          and c.get("window.__x.confirms") == 3)
    c = Chat(browser, chats(4), back="42-101")
    check("row that comes back is not deleted", c.until_run() == {"deleted": 3, "left": 1})


def test_background(browser):
    """background tab (the script's timers fire once a minute)"""
    c = Chat(browser, chats(3), min_timer=60 * 1000)
    c.page.wait_for_function("window.__x.deleted.length === 1", timeout=60000)
    start = c.get("Date.now()")
    c.page.wait_for_function("window.__x.deleted.length === 3", timeout=60000)
    minutes = (c.get("Date.now()") - start) / 60000
    check("about two minutes per conversation, not five", minutes < 6)
    check("still works", c.until_run() == {"deleted": 3, "left": 0})


def run(test):
    RESULTS.lines = []
    with sync_playwright() as p:
        browser = p.chromium.launch()
        test(browser)
        browser.close()
    return test.__doc__, RESULTS.lines


def main():
    tests = [t for t in (test_deletes, test_account, test_confirmation, test_do_not_disturb, test_keys,
                         test_switch_and_hour, test_refused, test_background)
             if not sys.argv[2:] or t.__name__ in sys.argv[2:]]
    failed = total = 0
    with ThreadPoolExecutor(4) as pool:
        for title, lines in pool.map(run, tests):
            print(title)
            for ok, name in lines:
                print("  %s  %s" % ("ok " if ok else "FAIL", name))
                failed, total = failed + (not ok), total + 1
    print("\n%d passed, %d failed" % (total - failed, failed))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
