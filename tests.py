"""Tests hors-ligne de XWipe. Aucun appel reseau.

Chaque test porte un temoin : il verifie qu'un cas correct passe ET qu'un cas
casse est bien rejete, sinon un test peut etre vert sans rien prouver.

    python tests.py
"""
import ast
import contextlib
import email.utils
import http.client
import io
import base64
import json
import os
import re
import struct
import sys
import tempfile
import urllib.error
import urllib.parse
import urllib.request
from xml.etree import ElementTree

os.environ.setdefault("XWIPE_LANG", "en")  # the checks read the English texts
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from xwipe import account as acct  # noqa: E402
from xwipe.engine import Engine, Result  # noqa: E402
from xwipe.api import TIMELINES, AuthError, XClient, XError  # noqa: E402
from xwipe import api, app, auto, i18n, login, simple  # noqa: E402
from xwipe.app import App  # noqa: E402  (importer ne cree aucune fenetre)
import wipe_all  # noqa: E402
import wipe_dms  # noqa: E402
import wipe_recent  # noqa: E402

PASS, FAIL = 0, 0


def check(label, cond):
    global PASS, FAIL
    if cond:
        PASS += 1
        print("  PASS  " + label)
    else:
        FAIL += 1
        print("  FAIL  " + label)


AUTH = "a1b2c3d4a1b2c3d4a1b2c3d4a1b2c3d4a1b2c3d4"           # bidon, juste la forme (40 hex)
CT0 = "8" * 160                                              # bidon (160 hex)


def test_import_formats():
    print("import des cookies")
    a, c = acct.parse_credentials('[{"name":"auth_token","value":"%s","domain":".x.com"},'
                                  '{"name":"ct0","value":"%s","domain":".x.com"}]' % (AUTH, CT0))
    check("export JSON d'extension", (a, c) == (AUTH, CT0))

    a, c = acct.parse_credentials("Cookie: guest_id=v1; auth_token=%s; ct0=%s; lang=fr"
                                  % (AUTH, CT0))
    check("en-tete Cookie brut", (a, c) == (AUTH, CT0))

    a, c = acct.parse_credentials("%s\n%s\n" % (AUTH, CT0))
    check("deux valeurs nues, ordre normal", (a, c) == (AUTH, CT0))

    a, c = acct.parse_credentials("%s\n%s" % (CT0, AUTH))
    check("deux valeurs nues, ordre inverse (desambigue par la forme)",
          (a, c) == (AUTH, CT0))

    a, c = acct.parse_credentials('{"auth_token":"%s","ct0":"%s"}' % (AUTH, CT0))
    check("dict simple", (a, c) == (AUTH, CT0))

    # Export brut EditThisCookie : tableau complet, champs supplementaires,
    # cookies parasites. C'est le "clique Exporter, colle tout" du produit.
    etc = json.dumps([
        {"domain": ".x.com", "name": "guest_id", "value": "v1%3A123",
         "path": "/", "secure": True, "httpOnly": False, "id": 1},
        {"domain": ".x.com", "name": "__cf_bm", "value": "abcDEF_-123",
         "path": "/", "secure": True, "httpOnly": True, "id": 2},
        {"domain": ".x.com", "name": "auth_token", "value": AUTH,
         "path": "/", "secure": True, "httpOnly": True, "expirationDate": 1.0, "id": 3},
        {"domain": ".x.com", "name": "ct0", "value": CT0,
         "path": "/", "secure": True, "httpOnly": False, "id": 4},
        {"domain": "x.com", "name": "lang", "value": "fr", "id": 5},
    ])
    a, c = acct.parse_credentials(etc)
    check("export brut EditThisCookie (tableau complet + parasites)",
          (a, c) == (AUTH, CT0))

    # temoins : ces entrees DOIVENT echouer
    for bad, why in [("", "vide"),
                     ("juste du texte sans cookie", "aucun token"),
                     (AUTH, "ct0 manquant"),
                     ("auth_token=xyz; ct0=abc", "formes invalides")]:
        try:
            acct.parse_credentials(bad)
            check("temoin rejet (%s)" % why, False)
        except acct.ImportError_:
            check("temoin rejet (%s)" % why, True)


def test_seal():
    print("chiffrement au repos")
    box = acct.seal("secret-valeur")
    check("unseal(seal(x)) == x", acct.unseal(box) == "secret-valeur")
    check("le clair n'apparait pas dans le blob", "secret-valeur" not in str(box))
    if acct.dpapi_available():
        check("DPAPI utilise sous Windows", box.get("enc") == "dpapi")
    else:
        check("repli en clair annonce hors Windows", box.get("enc") == "plain")


def test_store_roundtrip():
    print("stockage des comptes")
    with tempfile.TemporaryDirectory() as d:
        os.environ["XWIPE_HOME"] = d
        acct.upsert_account("111", "alice", "Alice", AUTH, CT0)
        acct.upsert_account("222", "bob", "Bob", AUTH, CT0)
        accts = acct.load_accounts()
        check("deux comptes stockes", len(accts) == 2)
        # meme rest_id => remplacement, pas doublon
        acct.upsert_account("111", "alice2", "Alice 2", AUTH, CT0)
        accts = acct.load_accounts()
        check("re-import du meme rest_id remplace, ne duplique pas", len(accts) == 2)
        got = [a for a in accts if a["rest_id"] == "111"][0]
        check("pseudo mis a jour", got["screen_name"] == "alice2")
        a, c = acct.credentials_of(got)
        check("cookies relus intacts", (a, c) == (AUTH, CT0))
        acct.remove_account("111")
        check("suppression d'un compte", len(acct.load_accounts()) == 1)
        del os.environ["XWIPE_HOME"]


def test_partition_method():
    print("choix de la methode de suppression")
    recs = [
        {"id": "1", "kind": "tweet", "source_id": None},
        {"id": "2", "kind": "reply", "source_id": None},
        {"id": "3", "kind": "retweet", "source_id": "900"},
        {"id": "4", "kind": "retweet", "source_id": None},  # orphelin
        {"id": "5", "kind": "like", "source_id": None},
    ]

    class FakeClient:
        def __init__(self):
            self.deleted, self.unrt, self.unliked = [], [], []
            self.alive = set()
            self.liked = set()

        def set_stop_check(self, fn):
            pass

        def delete_tweet(self, tid):
            self.deleted.append(tid)
            return True

        def source_of(self, tid):
            return {"6": "901"}.get(tid)

        def undo_retweet(self, src):
            self.unrt.append(src)
            return True

        def undo_like(self, tid):
            self.unliked.append(tid)
            return True

        def exists(self, tid):
            return tid in self.alive

        def still_liked(self, tid):
            return tid in self.liked

    fc = FakeClient()

    class FakeStore:
        def read_latest(self):
            return {"count": 4}

        def load_state(self):
            return {}

        def save_state(self, s):
            pass

    eng = Engine(fc, "42", FakeStore())
    res = eng.delete_selection(recs, delay=0, verify=True)
    check("tweet et reponse -> delete_tweet sur leur id",
          set(fc.deleted) == {"1", "2"})
    check("retweet -> undo_retweet sur le SOURCE, jamais delete_tweet",
          fc.unrt == ["900"] and "3" not in fc.deleted)
    check("like -> undo_like sur son id, jamais delete_tweet",
          fc.unliked == ["5"] and "5" not in fc.deleted)
    check("retweet orphelin (sans source) compte en echec, pas en succes",
          res.failed == 1 and res.deleted == 4)
    # temoin : un tweet encore vivant apres coup est retente puis compte en echec
    fc2 = FakeClient()
    fc2.alive = {"1"}  # X pretend l'avoir supprime mais il reste
    eng2 = Engine(fc2, "42", FakeStore())
    res2 = eng2.delete_selection(
        [{"id": "1", "kind": "tweet", "source_id": None}], delay=0, verify=True)
    check("temoin: 200 menteur -> element retente puis marque en echec",
          res2.failed == 1 and res2.deleted == 0)
    # la liste de X omet parfois le tweet source : on le redemande par l'id
    fc4 = FakeClient()
    res4 = Engine(fc4, "42", FakeStore()).delete_selection(
        [{"id": "6", "kind": "retweet", "source_id": None}], delay=0, verify=False)
    check("retweet sans source dans la liste -> source relue par l'id",
          res4.deleted == 1 and res4.failed == 0)
    # temoin like : la verif passe par still_liked, pas exists (le tweet reste)
    fc3 = FakeClient()
    fc3.liked = {"5"}  # le like resiste au retrait
    eng3 = Engine(fc3, "42", FakeStore())
    res3 = eng3.delete_selection(
        [{"id": "5", "kind": "like", "source_id": None}], delay=0, verify=True)
    check("temoin: like non retire (still_liked) -> echec, pas faux succes",
          res3.failed == 1 and res3.deleted == 0 and fc3.unliked == ["5", "5"])


def test_shred_archives():
    print("purge locale des archives")
    import tempfile
    from xwipe.engine import Store
    with tempfile.TemporaryDirectory() as d:
        st = Store(d, "42")
        st.write_archive([{"id": "1", "text": "texte sensible"}])
        st.save_state({"done": {"1": "ok"}})           # temoin : ne doit PAS partir
        check("archive presente avant purge", st.read_latest() is not None)
        n = st.shred_archives()
        check("shred efface l'archive", n >= 1 and st.read_latest() is None)
        check("temoin: state.json (pas une archive) survit", st.load_state() != {})


def test_result_summary():
    print("resume lisible")
    r = Result()
    r.deleted, r.failed = 5, 1
    check("resume mentionne succes et echecs",
          "5 supprime(s)" in r.summary() and "1 en echec" in r.summary())


def _bundle(missing=()):
    return "".join('queryId:"q",operationName:"%s",' % n for n in
                   [t[0] for t in TIMELINES] + ["Likes", "TweetResultByRestId", "DeleteTweet"]
                   if n not in missing)


def _fake_x(graphql):
    """XClient._raw hors ligne : sert un bundle factice, delegue le GraphQL."""
    def raw(self, url, **kw):
        return (200, {}, _bundle()) if url.endswith(".js") else graphql(url)
    return raw


EMPTY = '{"data":{"user":{"result":{"timeline":{"timeline":{"instructions":[]}}}}}}'


def _run_wipe_all(raw):
    old_raw, old_argv, old_sleep = XClient._raw, sys.argv, wipe_all.time.sleep
    with tempfile.TemporaryDirectory() as d:
        os.environ["XWIPE_HOME"] = d
        acct.upsert_account("111", "alice", "Alice", AUTH, CT0)
        XClient._raw, sys.argv = raw, ["wipe_all.py", "111", "--go"]
        wipe_all.time.sleep = lambda s: None
        try:
            with contextlib.redirect_stdout(io.StringIO()):
                try:
                    wipe_all.main()
                except SystemExit:
                    pass
            with open(os.path.join(d, "accounts", "111", "last.json")) as f:
                return json.load(f)
        finally:
            XClient._raw, sys.argv, wipe_all.time.sleep = old_raw, old_argv, old_sleep
            del os.environ["XWIPE_HOME"]


def test_incomplete_read_is_not_success():
    print("lecture coupee")
    out = _run_wipe_all(_fake_x(lambda url: (503, {}, "")))
    check("timelines en 503 -> pas un succes", out["ok"] is False)
    part = '{"data":{"user":{"result":null}},"errors":[{"message":"Timeout"}]}'
    check("200 avec erreurs et sans timeline -> pas un succes",
          _run_wipe_all(_fake_x(lambda url: (200, {}, part)))["ok"] is False)
    # temoin : un compte reellement vide reste un succes
    check("temoin: compte vide -> succes",
          _run_wipe_all(_fake_x(lambda url: (200, {}, EMPTY)))["ok"] is True)
    # les likes ne sont pas effaces par wipe_all : leur panne ne compte pas
    check("temoin: seule la timeline Likes en panne -> succes", _run_wipe_all(_fake_x(
        lambda url: (503, {}, "") if "/Likes?" in url else (200, {}, EMPTY)))["ok"] is True)


def test_dead_network_is_not_success():
    print("reseau absent")

    def down(self, url, **kw):
        raise XError("reseau indisponible")
    check("aucun reseau -> pas un succes", _run_wipe_all(down)["ok"] is False)
    html = _fake_x(lambda url: (200, {}, "<html>"))
    check("reponse 200 illisible -> echec note dans last.json",
          _run_wipe_all(html)["ok"] is False)


class FakeTimelines:
    """X servi par XClient._raw : des tweets, des listes paginees, des pannes au choix."""

    def __init__(self, posts, feeds, *, broken=None, sticky=False, missing=()):
        self.posts = {i: {"user_id_str": "111", "full_text": "x", **lg} for i, lg in posts.items()}
        self.online, self.feeds = set(posts), feeds
        self.broken, self.sticky, self.missing = broken or {}, sticky, missing
        self.sent = []

    def tweet(self, i, listed):
        lg = dict(self.posts[i])
        if listed and lg.pop("source_hidden", None):  # X l'omet parfois dans les listes
            lg.pop("retweeted_status_result", None)
        return {"__typename": "Tweet", "rest_id": i, "legacy": lg}

    def raw(self, url, *, data=None, **kw):
        if url.endswith(".js"):
            return 200, {}, _bundle(self.missing)
        op = re.search(r"/graphql/q/(\w+)", url).group(1)
        if op == "DeleteTweet":
            tid = json.loads(data)["variables"]["tweet_id"]
            self.sent.append(tid)
            if op in self.broken:
                return self.broken[op]
            if not self.sticky:
                self.online.discard(tid)
            return 200, {}, '{"data":{"delete_tweet":{"tweet_results":{}}}}'
        var = json.loads(urllib.parse.parse_qs(url.split("?", 1)[1])["variables"][0])
        page = int(var.get("cursor", 0))
        for key in (op, "%s#%d" % (op, page)):
            if key in self.broken:
                return self.broken[key]
        if op == "TweetResultByRestId":
            i = var["tweetId"]
            res = {"result": self.tweet(i, False)} if i in self.online else {}
            return 200, {}, json.dumps({"data": {"tweetResult": res}})
        pages = self.feeds.get(op) or [[]]
        entries = [{"content": {"entryType": "TimelineTimelineItem", "itemContent": {
            "tweet_results": {"result": self.tweet(i, True)}}}} for i in pages[page]]
        if page + 1 < len(pages):
            entries.append({"content": {"entryType": "TimelineTimelineCursor",
                                        "cursorType": "Bottom", "value": str(page + 1)}})
        return 200, {}, json.dumps({"data": {"user": {"result": {"timeline": {"timeline": {
            "instructions": [{"entries": entries}]}}}}}})


ONE = {"UserTweets": [["1"]]}
DOWN = (503, {}, "")


def test_refused_or_unverified_is_not_success():
    print("suppression refusee ou non verifiable")
    x = FakeTimelines({"1": {}}, ONE)
    out = _run_wipe_all(x.raw)
    check("temoin: X obeit -> succes", out["ok"] and out["deleted"] == 1 and not x.online)
    out = _run_wipe_all(FakeTimelines(
        {"1": {}}, ONE, broken={"DeleteTweet": DOWN, "TweetResultByRestId": DOWN}).raw)
    check("tout en 503 -> echec, rien d'annonce supprime",
          not out["ok"] and (out["deleted"], out["failed"]) == (0, 1))
    out = _run_wipe_all(FakeTimelines(
        {"1": {}}, ONE, sticky=True, broken={"TweetResultByRestId": DOWN}).raw)
    check("200 menteur et verification en panne -> pas un succes",
          not out["ok"] and (out["deleted"], out["unverified"]) == (0, 1))
    partial = (200, {}, '{"data":{"tweetResult":{}},"errors":[{"message":"Timeout"}]}')
    out = _run_wipe_all(FakeTimelines(
        {"1": {}}, ONE, sticky=True, broken={"TweetResultByRestId": partial}).raw)
    check("relecture en erreur partielle -> pas prise pour une disparition",
          not out["ok"] and (out["deleted"], out["unverified"]) == (0, 1))
    x = FakeTimelines({"1": {}}, ONE, broken={"DeleteTweet": (200, {}, '{"errors":[{}]}')})
    x.online.clear()
    out = _run_wipe_all(x.raw)
    check("temoin: refus sur un tweet deja disparu (liste en retard) -> succes",
          out["ok"] and out["failed"] == 0)


def test_verify_never_overclaims():
    print("message de verification")
    recs = [{"id": "1", "kind": "tweet"}]
    for label, answers, stop in [("relecture muette", [None], False),
                                 ("survivant puis relecture muette", [True, None], False),
                                 ("arret avant la relecture", [], True)]:
        c, logs = MiniClient(), []
        c.exists = lambda tid, a=list(answers): a.pop(0)
        res = Engine(c, "42", MiniStore(), log=lambda m, *_: logs.append(m),
                     should_stop=lambda: stop and bool(c.deleted)).delete_selection(recs, delay=0)
        check("%s -> non verifie, jamais 'bien supprime'" % label,
              (res.deleted, res.failed, res.unverified) == (0, 0, 1) and "1" not in res.removed
              and not any("bien supprime" in m for m in logs))
    logs = []
    Engine(MiniClient(), "42", MiniStore(), log=lambda m, *_: logs.append(m)
           ).delete_selection(recs, delay=0)
    check("temoin: disparition vue -> 'bien supprime'", any("bien supprime" in m for m in logs))


def test_lists_read_to_the_end():
    print("listes lues jusqu'au bout")
    ids = [str(i) for i in range(1, 6)]
    x = FakeTimelines({i: {} for i in ids}, {
        "UserTweets": [["1"], ["2"], ["3"], ["4"]],
        "UserRepliesTimeline": [["1"], ["2"], ["3"], ["4"], ["5"]]})
    _run_wipe_all(x.raw)
    check("reponse apres trois pages deja vues ailleurs -> trouvee et effacee", not x.online)
    x = FakeTimelines({"1": {}}, ONE, missing=("UserRepliesTimeline",))
    out = _run_wipe_all(x.raw)
    check("liste des reponses absente du client X -> pas un succes",
          not out["ok"] and out["incomplete"] == ["replies"])
    gone = (200, {}, '{"data":{"user":{"result":{"__typename":"UserUnavailable"}}}}')
    check("compte rendu indisponible, sans erreur -> pas un succes", not _run_wipe_all(
        FakeTimelines({}, {}, broken={op: gone for op, _ in TIMELINES}).raw)["ok"])
    x = FakeTimelines({"1": {}, "2": {}}, {"UserTweets": [["1"], ["2"]]},
                      broken={"UserTweets#1": (200, {}, '{"data":{}}')})
    check("page 2 vide de toute liste -> pas un succes", not _run_wipe_all(x.raw)["ok"])
    old, XClient._raw = XClient._raw, FakeTimelines(
        {i: {} for i in ids}, {"UserTweets": [[i] for i in ids]}).raw
    try:
        for pages, want in ((2, {"tweets"}), (5, set())):
            c = XClient(AUTH, CT0)
            c.scan("111", max_pages=pages, page_delay=0)
            check("plafond de %d pages sur 5 -> incomplet: %s" % (pages, sorted(want)),
                  c.incomplete == want)
    finally:
        XClient._raw = old


def test_manual_rt_is_wiped():
    print("'RT @' tape a la main, passage complet")
    source = {"retweeted_status_result": {"result": {"__typename": "Tweet", "rest_id": "900"}}}
    posts = {"1": {"full_text": "RT @bob: tape"}, "2": {"full_text": "RT @bob: vrai", **source},
             "3": {"full_text": "RT @bob: vrai", "source_hidden": True, **source}}
    feeds = {"UserTweets": [["1", "2", "3"]]}
    x = FakeTimelines(posts, feeds)
    out = _run_wipe_all(x.raw)
    check("le tweet tape est efface", out["ok"] and "1" not in x.online)
    check("temoin: les vrais retweets ne sont jamais envoyes", set(x.sent) <= {"1"})
    x = FakeTimelines(posts, feeds, broken={"TweetResultByRestId": DOWN})
    out = _run_wipe_all(x.raw)
    check("nature illisible -> rien d'envoye, pas un succes", x.sent == [] and not out["ok"])


def _run_wipe_recent(x):
    """(code de sortie, texte affiche) d'un wipe_recent --go."""
    for post in x.posts.values():
        post["created_at"] = email.utils.formatdate()
    old, here, printed = (XClient._raw, sys.argv, wipe_recent.time.sleep), os.getcwd(), io.StringIO()
    with tempfile.TemporaryDirectory() as d:
        os.environ["XWIPE_HOME"] = d
        acct.upsert_account("111", "alice", "Alice", AUTH, CT0)
        XClient._raw, sys.argv = x.raw, ["wipe_recent.py", "alice", "38", "--go"]
        wipe_recent.time.sleep = lambda s: None
        os.chdir(d)
        try:
            with contextlib.redirect_stdout(printed):
                wipe_recent.main()
            code = 0
        except SystemExit as ex:
            code = ex.code
        except Exception as ex:
            code = type(ex).__name__
        finally:
            os.chdir(here)
            XClient._raw, sys.argv, wipe_recent.time.sleep = old
            del os.environ["XWIPE_HOME"]
    return code, printed.getvalue()


def test_wipe_recent():
    print("wipe_recent")
    x = FakeTimelines({"1": {}}, ONE)
    check("temoin: X obeit -> sortie 0", _run_wipe_recent(x)[0] == 0 and not x.online)
    code, text = _run_wipe_recent(FakeTimelines({"1": {}}, ONE, sticky=True))
    check("200 menteur -> sortie 1, rien d'annonce supprime",
          code == 1 and "0 supprime(s)" in text)
    code, _ = _run_wipe_recent(FakeTimelines({"1": {}}, ONE, broken={"UserRepliesTimeline": DOWN}))
    check("liste en panne -> sortie 1 sans plantage (recu %s)" % code, code == 1)


class CutBody(io.BytesIO):
    def read(self, *a):
        raise http.client.IncompleteRead(b"")


def test_network_errors_are_xerror():
    print("reseau coupe en cours de reponse")
    old = urllib.request.urlopen
    for exc in (urllib.error.HTTPError("https://x.invalid/", 503, "x", {}, CutBody()),
                TimeoutError("read timed out"),
                http.client.RemoteDisconnected("closed"),
                http.client.IncompleteRead(b"")):
        def boom(*a, **k):
            raise exc
        urllib.request.urlopen = boom
        try:
            XClient(AUTH, CT0)._raw("https://x.invalid/")
            got = None
        except XError:
            got = "xerror"
        except Exception as ex:
            got = type(ex).__name__
        finally:
            urllib.request.urlopen = old
        check("%s -> XError (recu %s)" % (type(exc).__name__, got), got == "xerror")


class MiniClient:
    def __init__(self, alive=()):
        self.alive, self.deleted = set(alive), []

    def set_stop_check(self, fn):
        pass

    def delete_tweet(self, tid):
        self.deleted.append(tid)
        self.alive.discard(tid)
        return True

    def exists(self, tid):
        return tid in self.alive


class MiniStore:
    def __init__(self, done=None):
        self.state = {"done": dict(done or {})}

    def read_latest(self):
        return {"count": 1}

    def load_state(self):
        return self.state

    def save_state(self, s):
        pass


def test_stale_done_state():
    print("etat de reprise perime")
    recs = [{"id": "1", "kind": "tweet"}]
    c = MiniClient(alive={"1"})
    res = Engine(c, "42", MiniStore({"1": "ok"})).delete_selection(recs, delay=0)
    check("note 'ok' mais encore en ligne -> supprime pour de bon",
          c.deleted == ["1"] and res.deleted == 1 and res.skipped == 0)
    c = MiniClient()
    res = Engine(c, "42", MiniStore({"1": "ok"})).delete_selection(recs, delay=0)
    check("temoin: note 'ok' et bien disparu -> saute", c.deleted == [] and res.skipped == 1)


def test_stop_keeps_unprocessed_rows():
    print("arret en cours de suppression")
    recs = [{"id": str(i), "kind": "tweet"} for i in (1, 2, 3)]
    c = MiniClient()
    res = Engine(c, "42", MiniStore(), should_stop=lambda: bool(c.deleted)
                 ).delete_selection(recs, delay=0)

    class Nop:
        def __getattr__(self, name):
            return lambda *a, **k: None

    ui = Nop()
    ui.records, ui.checked, ui.status_var = list(recs), set(), Nop()
    App._on_result(ui, res)
    check("les elements non traites ou non verifies restent dans la liste",
          [r["id"] for r in ui.records] == ["1", "2", "3"])


def test_app_does_not_say_done():
    print("mot de la fin dans l'appli")
    for removed, word in (({"1"}, "Incomplete"), ({"1", "2"}, "Done")):
        said = []

        class Ui:
            records, checked = [{"id": "1"}, {"id": "2"}], {"1", "2"}
            status_var = type("S", (), {"set": lambda self, text: said.append(text)})()
            _repopulate = lambda self: None
            log = lambda self, msg, level: said.append(msg)

        res = Result()
        res.removed = removed
        App._on_result(Ui(), res)
        check("%d element(s) sur 2 retires -> %s" % (len(removed), word),
              all(t.startswith(word) for t in said) and len(said) == 2)


def test_manual_rt_is_a_tweet():
    print("'RT @' tape a la main")
    rec = {"id": "7", "kind": "retweet", "source_id": None}
    own = json.dumps({"data": {"tweetResult": {"result": {
        "__typename": "Tweet", "rest_id": "7", "legacy": {"full_text": "RT @bob: salut"}}}}})
    posts, old = [], XClient._raw

    def graphql(url):
        if "/DeleteTweet" in url:
            posts.append(url)
            return 200, {}, '{"data":{"delete_tweet":{}}}'
        return 200, {}, own

    XClient._raw = _fake_x(graphql)
    try:
        res = Engine(XClient(AUTH, CT0), "42", MiniStore()).delete_selection(
            [rec], delay=0, verify=False)
    finally:
        XClient._raw = old
    check("sans tweet source a la relecture -> DeleteTweet",
          res.deleted == 1 and len(posts) == 1)


ME = "42"


def _event(seq, kind, sender=ME, encrypted=False):
    """An XChat event as X sends it: Thrift TBinaryProtocol in base64."""
    s = lambda fid, v: struct.pack(">bhi", 11, fid, len(v)) + v.encode()
    body = (s(101, "1") if encrypted else b"") + s(100, "SECRET-TEXT") + b"\0"
    detail = struct.pack(">bh", 12, {"message": 1, "delete": 8}[kind]) + body + b"\0"
    return base64.b64encode(s(1, str(seq)) + s(3, sender) + s(6, str(1000 + seq))
                            + struct.pack(">bh", 12, 7) + detail + b"\0").decode()


class FakeX:
    """X as measured on 2026-12-29: two views, deleted conversations still listed by XChat."""

    def __init__(self):
        plain, secret = _event(1, "message"), _event(2, "message", "777", True)
        self.old = {"42-101": 1, "42-102": 1, "42-103": 1, "900": 1}
        self.chats = {"42:101": [plain], "42:102": [plain, secret], "42:103": [plain],
                      "42:104": [secret],                        # encrypted only
                      "42:105": [plain, _event(9, "delete")],    # deleted long ago
                      "g900": [plain]}                           # deleting it would leave it
        self.posts, self.broken, self.refuse, self.sticky = [], {}, False, False

    def raw(self, client, url, *, data=None, method="GET", headers=None):
        for part, answer in self.broken.items():
            if part in url:
                return answer
        ok = lambda d: (200, {}, json.dumps(d))
        m = re.search(r"conversation/([^/]+)/delete.json", url)
        if m:
            self.posts.append(m.group(1))
            if self.refuse:
                return 400, {}, "42-101 SECRET-TEXT"
            if not self.sticky:
                self.old.pop(m.group(1), None)
                self.chats[m.group(1).replace("-", ":")].append(_event(50, "delete"))
            return 200, {}, ""
        meta = lambda k: {k: {"type": "GROUP_DM" if k == "900" else "ONE_TO_ONE"}}
        keys = list(self.old)
        if "inbox_initial_state" in url:
            return ok({"inbox_initial_state": {
                "conversations": meta(keys[0]) if keys else {}, "inbox_timelines": {
                    "trusted": {"status": "HAS_MORE", "min_entry_id": "5"},
                    "untrusted": {"status": "AT_END"}}}})
        if "inbox_timeline/trusted" in url:
            rest = {k: v for key in keys[1:] for k, v in meta(key).items()}
            return ok({"inbox_timeline": {"status": "AT_END", "conversations": rest}})
        if "/dm/conversation/" in url:
            return ok({"conversation_timeline": {"status": "AT_END", "entries": [{"message": {}}]}})
        item = lambda k: {"has_more": False, "latest_message_events": self.chats[k],
                          "conversation_detail": {"conversation_id": k}}
        keys = list(self.chats)
        if "GetInitialXChatPageQuery" in url:
            return ok({"data": {"get_initial_chat_page": {"items": [item(k) for k in keys[:3]],
                "inboxCursor": {"__typename": "XChatGetInboxPageContinueCursor",
                                "cursor_id": "7"}}}})
        if "GetInboxPageRequestQuery" in url:
            return ok({"data": {"get_inbox_page": {"items": [item(k) for k in keys[3:]],
                "inboxCursor": {"__typename": "XChatGetInboxPageEndCursor"}}}})
        if "GetMessageRequestsPageQuery" in url:
            return ok({"data": {"get_message_requests_page": {"message_request_items": [],
                "cursor": {"__typename": "XChatGetMessageRequestsPageEndCursor"}}}})
        raise AssertionError("unexpected request")


def _run_dms(x, *args, viewer=ME, last=None):
    """(last_dms.json, exit code, printed text, archives) of one run."""
    old = XClient._raw, XClient.viewer, wipe_dms.time.sleep, sys.argv
    printed = io.StringIO()
    with tempfile.TemporaryDirectory() as d:
        os.environ["XWIPE_HOME"] = d
        acct.upsert_account(ME, "owner", "Owner", AUTH, CT0)
        folder = os.path.join(d, "accounts", ME)
        if last:
            os.makedirs(folder)
            with open(os.path.join(folder, "last_dms.json"), "w") as f:
                json.dump(last, f)
        XClient._raw = lambda client, url, **k: x.raw(client, url, **k)
        XClient.viewer = lambda self: {"rest_id": viewer}
        wipe_dms.time.sleep, sys.argv = lambda s: None, ["wipe_dms.py", ME, *args]
        code = 0
        try:
            with contextlib.redirect_stdout(printed):
                wipe_dms.main()
        except SystemExit as ex:
            code = ex.code
        finally:
            XClient._raw, XClient.viewer, wipe_dms.time.sleep, sys.argv = old
            del os.environ["XWIPE_HOME"]
        with open(os.path.join(folder, "last_dms.json")) as f:
            out = json.load(f)
        archives = []
        for name in sorted(os.listdir(folder)):
            if name.startswith("archive-"):
                path = os.path.join(folder, name)
                with open(path, encoding="utf-8") as f:
                    archives.append((os.stat(path).st_mode & 0o777, json.load(f)))
    return out, code, printed.getvalue(), archives


def test_dm_count():
    print("private messages: count only")
    x = FakeX()
    out, code, text, archives = _run_dms(x)
    check("both paged lists read to the end, deleted conversation left out",
          (out["conversations"], out["can_delete"], out["messages"]) == (5, 3, 5))
    check("what is out of reach is named",
          out["not_covered"] == {"encrypted": 1, "empty": 0, "groups": 1})
    check("without --go: no deletion, no archive", x.posts == [] and archives == [] and code == 0)
    check("no id and no text in the output",
          not re.search(r"SECRET|\b(101|102|103|104|105|777|900)\b", text))


def test_rate_limit_wait():
    print("rate limit: X's own reset time")
    import xwipe.api as api
    clock = [1000.0]
    old = api.time.time, api.time.sleep
    api.time.time = lambda: clock[0]
    api.time.sleep = lambda s: clock.__setitem__(0, clock[0] + s)
    try:
        c = XClient("a", "b")
        c._sleep_for_rate_limit({"x-rate-limit-reset": "1800"}, 1)
        check("reset in 800 s -> no retry before it", clock[0] >= 1800)
        clock[0] = 1000.0
        c._sleep_for_rate_limit({}, 1)
        check("control: no reset given -> 60 s", 1060 <= clock[0] < 1062)
    finally:
        api.time.time, api.time.sleep = old


def test_dm_wipe():
    print("private messages: deletion")
    x = FakeX()
    out, code, text, archives = _run_dms(x, "--go")
    check("only one-to-one conversations /1.1/dm can delete are sent",
          x.posts == ["42-101", "42-102", "42-103"])
    check("gone from both views -> success",
          code == 0 and out["ok"] and (out["deleted"], out["failed"]) == (3, 0))
    check("everything deleted was archived first, encrypted events included",
          len(archives) == 1 and [c["id"] for c in archives[0][1]["conversations"]] == x.posts
          and len(archives[0][1]["conversations"][1]["xchat_events"]) == 2)
    if os.name == "posix":
        check("archive readable by its owner only", archives[0][0] == 0o600)
    out, code, *_ = _run_dms(x, "--go")
    check("control: second run has nothing left to delete",
          code == 0 and out["can_delete"] == 0 and len(x.posts) == 3)


def test_dm_outage():
    print("private messages: outage or odd answer")
    for label, part, answer in [
            ("old list fails on page 2", "inbox_timeline/trusted", (503, {}, "")),
            ("old list cut without an end", "inbox_timeline/trusted",
             (200, {}, '{"inbox_timeline": {"status": "HAS_MORE"}}')),
            ("XChat list fails on page 2", "GetInboxPageRequestQuery", (500, {}, "")),
            ("XChat list cut without an end", "GetInboxPageRequestQuery",
             (200, {}, '{"data": {"get_inbox_page": {"items": []}}}')),
            ("XChat errors next to data", "GetInboxPageRequestQuery",
             (200, {}, '{"errors": [{}], "data": {"get_inbox_page": {"items": [], "inboxCursor":'
                       ' {"__typename": "XChatGetInboxPageEndCursor"}}}}')),
            ("answer that is not JSON", "inbox_initial_state", (200, {}, "<html>")),
            ("empty JSON object", "inbox_initial_state", (200, {}, "{}"))]:
        x = FakeX()
        x.broken[part] = answer
        out, code, *_ = _run_dms(x, "--go")
        check("%s -> failure, no count, no deletion" % label,
              code == 1 and not out["ok"] and "conversations" not in out and x.posts == [])


def test_dm_refused():
    print("private messages: deletion refused")
    x = FakeX()
    x.refuse = True
    out, code, text, _ = _run_dms(x, "--go")
    check("HTTP 400 -> failure", code == 1 and not out["ok"] and out["failed"] == 3
          and out.get("refused") == {"HTTP 400": 3})
    check("the body of the refusal is not printed", "SECRET" not in text)


def test_dm_still_there():
    print("private messages: still there after a 200")
    x = FakeX()
    x.sticky = True
    out, code, *_ = _run_dms(x, "--go")
    check("200 but still listed -> failure",
          code == 1 and not out["ok"] and (out["deleted"], out["failed"]) == (0, 3))


def test_dm_no_archive_no_deletion():
    print("private messages: unreadable history")
    x = FakeX()
    x.broken["/dm/conversation/42-103.json"] = (500, {}, "")
    out, code, _, archives = _run_dms(x, "--go")
    check("one history missing -> nothing deleted", code == 1 and x.posts == [] and archives == [])


def test_dm_wrong_session():
    print("private messages: wrong session")
    x = FakeX()
    out, code, *_ = _run_dms(x, "--go", viewer="43")
    check("session of another account -> nothing deleted", code == 1 and x.posts == [])


def test_dm_every():
    print("private messages: --every")
    now = int(wipe_dms.time.time())
    x = FakeX()
    _run_dms(x, "--go", "--every", "94", last={"ok": True, "go": True, "at": now - 3600})
    check("last success one hour ago -> nothing sent", x.posts == [])
    _run_dms(x, "--go", "--every", "94", last={"ok": False, "go": True, "at": now - 3600})
    check("control: last run failed -> runs again", len(x.posts) == 3)


# ------------------------------------------------- sign-in, languages, automatic erasing

def test_session_from_cookies():
    print("sign-in: which cookies are accepted")
    jar = [{"name": "auth_token", "value": AUTH, "domain": ".x.com"},
           {"name": "ct0", "value": CT0, "domain": ".x.com"}]
    check("x.com session found", login.session_from(jar) == (AUTH, CT0))
    check("not signed in yet -> keep waiting", login.session_from(jar[1:]) is None)
    check("same names on another site -> ignored",
          login.session_from([dict(c, domain="x.com.evil.test") for c in jar]) is None)


class FakeBrowser:
    """The DevTools socket: one list of cookies per poll, then the window is closed."""

    def __init__(self, *polls, pages=({"type": "page"},)):
        self.polls, self.pages, self.sent = list(polls), list(pages), []

    def send(self, text):
        self.sent.append(json.loads(text))

    def recv(self):
        last = self.sent[-1]
        if last["method"] == "Storage.getCookies":
            if not self.polls:
                raise ConnectionError
            result = {"cookies": self.polls.pop(0)}
        else:
            result = {"targetInfos": self.pages}
        return json.dumps({"id": last["id"], "result": result})


def _sign_in_error(ws, stop=lambda: False):
    try:
        login._wait_for_session(ws, stop, 60)
    except XError as ex:
        return str(ex)


def test_sign_in_wait():
    print("sign-in: waiting for the person")
    jar = lambda ct0: [{"name": "auth_token", "value": AUTH, "domain": ".x.com"},
                       {"name": "ct0", "value": ct0, "domain": ".x.com"}]
    old, login.time.sleep = login.time.sleep, lambda s: None
    try:
        ws = FakeBrowser([], jar("7" * 160), jar(CT0), jar(CT0))
        check("ct0 replaced during the sign-in -> the final one is kept",
              login._wait_for_session(ws, lambda: False, 60) == (AUTH, CT0))
        check("only cookies and the window list are ever asked for",
              {m["method"] for m in ws.sent} == {"Storage.getCookies", "Target.getTargets"})
        check("window closed -> clear message",
              "closed" in (_sign_in_error(FakeBrowser([])) or ""))
        check("no page left, browser still running -> same message",
              "closed" in (_sign_in_error(FakeBrowser(jar(CT0), jar(CT0), pages=())) or ""))
        check("stop button -> cancelled",
              "cancelled" in (_sign_in_error(FakeBrowser([]), lambda: True) or ""))
    finally:
        login.time.sleep = old


def _calls(path, names):
    """First argument of every call to one of `names`, `"..." % x` included."""
    with open(path, encoding="utf-8") as f:
        tree = ast.parse(f.read())
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and node.args:
            if getattr(node.func, "id", getattr(node.func, "attr", "")) in names:
                arg = node.args[0]
                arg = arg.left if isinstance(arg, ast.BinOp) else arg
                if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
                    yield arg.value


def test_languages():
    print("languages")
    here = os.path.dirname(os.path.abspath(__file__))
    src = lambda name: os.path.join(here, "xwipe", name)
    used = {t for n in ("app.py", "simple.py", "auto.py", "login.py") for t in _calls(src(n), {"_"})}
    used |= {label for _k, label, _on in simple.KINDS} | {t for _k, t in simple.EVERY}
    used |= {t for unit in app.UNITS for t in unit[1:]} | set(app.App.KINDS.values())
    check("every English text has its French (%d)" % len(used),
          len(used) > 100 and not used - set(i18n.FR))
    marks = lambda t: re.findall(r"%[sd]", t)
    check("same %s and %d on both sides", all(marks(a) == marks(b) for a, b in i18n.FR.items()))
    engine = {t for n in ("api.py", "engine.py", "account.py")
              for t in _calls(src(n), {"XError", "AuthError", "ImportError_", "log", "_log"})}
    passthrough = {"%s: HTTP %d", "%s: %s"}
    check("every engine message is translated (%d)" % len(engine),
          len(engine) > 30 and not engine - set(i18n.ENGINE) - passthrough)
    check("same number of values in engine messages",
          all(len(marks(raw)) == len(marks(t)) for raw, pair in i18n.ENGINE.items() for t in pair))
    old = i18n.FRENCH
    try:
        i18n.FRENCH = False
        nested = i18n.say("UserTweets page 3: reseau indisponible: timeout")
        check("nested engine message in English", nested == "UserTweets page 3: no network: timeout")
        check("1 item, 1,204 items", (i18n.count(1, "item", "items"), i18n.count(
            1204, "item", "items")) == ("1 item", "1,204 items"))
        i18n.FRENCH = True
        check("French text in French", i18n._("Stop") == "Arrêter"
              and i18n.say("annule") == "arrêté")
        check("unknown text unchanged", i18n.say("something else") == "something else")
    finally:
        i18n.FRENCH = old


def test_task_xml():
    print("scheduled task")
    now = 1_800_000_000
    for every, mark in (("10min", "<Interval>PT10M"), ("hour", "<Interval>PT1H"),
                        ("day", "<DaysInterval>1"), ("week", "<WeeksInterval>1")):
        xml = auto.task_xml("42", every, now)
        root = ElementTree.fromstring(xml.split("?>", 1)[1])
        check("%s: valid XML with its rhythm" % every, root is not None and mark in xml)
    check("no administrator rights", "<RunLevel>LeastPrivilege<" in xml and "Highest" not in xml)
    check("runs on battery, catches up, never twice at once",
          "<DisallowStartIfOnBatteries>false" in xml and "<StartWhenAvailable>true" in xml
          and "IgnoreNew" in xml)
    old, auto.command = auto.command, lambda r: (r"C:\Tom & Co\XWipe.exe", "--auto " + r)
    try:
        xml = auto.task_xml("42", "hour", now)
        check("a folder named 'Tom & Co' does not break the task", r"Tom &amp; Co" in xml)
    finally:
        auto.command = old


def _run_auto(raw, cfg, *, last=None, viewer=ME, inbox=None):
    """(auto_last.json, exit code, task removals, notes, archives) of one scheduled run."""
    saved = (XClient._raw, XClient.viewer, auto.time.sleep, auto._schtasks, auto.notify)
    tasks, notes, on = [], [], [True]

    def schtasks(*args):
        tasks.append(args[0])
        on[0] = on[0] and args[0] != "/delete"
        return 0 if on[0] or args[0] == "/delete" else 1
    with tempfile.TemporaryDirectory() as d:
        os.environ["XWIPE_HOME"] = d
        acct.upsert_account(ME, "owner", "Owner", AUTH, CT0)
        auto._write(ME, "auto.json", cfg)
        if last:
            auto._write(ME, "auto_last.json", last)
        XClient._raw = lambda client, url, **k: raw(client, url, **k)
        if viewer:
            XClient.viewer = lambda self: {"rest_id": viewer}
        auto.time.sleep, auto._schtasks, auto.notify = lambda s: None, schtasks, notes.append
        try:
            code = auto.run(ME)
            out = auto.read(ME, "auto_last.json")
            archives = []
            for name in os.listdir(os.path.join(d, "accounts", ME)):
                if name.startswith("archive-2"):
                    with open(os.path.join(d, "accounts", ME, name), encoding="utf-8") as f:
                        archives.append([r["kind"] for r in json.load(f)["records"]])
        finally:
            (XClient._raw, XClient.viewer, auto.time.sleep, auto._schtasks, auto.notify) = saved
            del os.environ["XWIPE_HOME"]
    return out, code, tasks, notes, archives


def _mixed():
    """A tweet, a reply, a retweet and a like."""
    mine = {"user_id_str": ME}
    return FakeTimelines(
        {"1": mine, "2": dict(mine, in_reply_to_status_id_str="9"),
         "3": dict(mine, full_text="RT @a: b", retweeted_status_result={"result": {"rest_id": "8"}}),
         "4": {"user_id_str": "777"}},
        {"UserTweets": [["1", "2", "3"]], "Likes": [["4"]]})


def test_auto_erases_only_ticked():
    print("automatic erasing: only what was ticked")
    x = _mixed()
    raw = lambda client, url, **k: x.raw(url, **k)
    out, code, tasks, notes, archives = _run_auto(raw, {"every": "hour", "kinds": ["tweet", "reply"]})
    check("tweet and reply erased, retweet and like untouched",
          sorted(x.sent) == ["1", "2"] and code == 0 and out["ok"] and out["deleted"] == 2)
    check("the local copy holds only what was erased",
          [sorted(a) for a in archives] == [["reply", "tweet"]])
    check("the task stays", "/delete" not in tasks and notes == [])
    likes_only = FakeTimelines({"4": {"user_id_str": "777"}}, {"Likes": [["4"]]})
    *_rest, archives = _run_auto(lambda c, url, **k: likes_only.raw(url, **k),
                                 {"every": "hour", "kinds": ["tweet", "reply"]})
    check("nothing to erase -> no file written", archives == [])


def test_auto_session_expired():
    print("automatic erasing: session expired")
    asked = []

    def refused(client, url, **k):
        asked.append(url)
        return (200, {}, _bundle() + 'queryId:"q",operationName:"Viewer"') if url.endswith(
            ".js") else (401, {}, "")
    out, code, tasks, notes, _a = _run_auto(
        refused, {"every": "hour", "kinds": ["tweet", "dm"]}, viewer=None)
    check("task removed, person told once", "/delete" in tasks and len(notes) == 1
          and out["stopped"] is True and code == 1)
    check("X asked once, no retry", len([u for u in asked if "graphql" in u]) == 1)
    x = _mixed()
    out, _code, tasks, *_rest = _run_auto(lambda c, url, **k: x.raw(url, **k),
                                          {"every": "hour", "kinds": ["tweet"]}, viewer="43")
    check("session of another account -> nothing erased, stopped",
          x.sent == [] and out["stopped"] and "/delete" in tasks)
    down = lambda client, url, **k: (503, {}, "") if "graphql" in url else (200, {}, _bundle())
    out, code, tasks, notes, _a = _run_auto(down, {"every": "hour", "kinds": ["tweet"]})
    check("control: X down is not an expired session -> the task stays",
          code == 1 and "/delete" not in tasks and not out.get("stopped") and notes == [])


def test_auto_messages():
    print("automatic erasing: private messages every ten minutes")
    x, asked = FakeX(), []

    def raw(client, url, **k):
        asked.append(url)
        if url.endswith(".js"):
            return 200, {}, 'queryId:"q",operationName:"Viewer"'
        if "/Viewer?" in url:
            return 200, {}, json.dumps({"data": {"viewer": {"user_results": {"result": {
                "rest_id": ME}}}}})
        return x.raw(client, url, **k)
    cfg = {"every": "10min", "kinds": ["dm"]}
    out, code, *_rest = _run_auto(raw, cfg, viewer=None)
    check("the three conversations it can erase are gone",
          code == 0 and out["conversations"] == 3 and len(x.posts) == 3)
    check("the group is never left", "900" not in x.posts and "900" in x.old)
    busy = len(asked)
    asked.clear()
    _run_auto(raw, cfg, viewer=None)
    print("        measured: %d requests to erase 3 conversations, %d when nothing is new"
          % (busy, len(asked)))
    check("a pass with nothing new stays under 10 requests", 0 < len(asked) < 10)

    x.old["42-101"], x.chats["42:101"] = 1, [_event(40, "message")]
    first = [True]

    def slow(client, url, **k):
        if first[0]:
            first[0] = False
            return 429, {}, ""
        return x.raw(client, url, **k)
    nap, XClient._sleep_for_rate_limit = XClient._sleep_for_rate_limit, lambda *a: None
    try:
        out, *_rest = _run_auto(slow, cfg)
    finally:
        XClient._sleep_for_rate_limit = nap
    wait = out.get("not_before", 0) - out["at"]
    check("429 -> finishes, then leaves X alone for an hour",
          out["conversations"] == 1 and 3590 <= wait <= 3700)
    asked.clear()
    _run_auto(raw, cfg, last=out)
    check("run during that hour -> not one request", asked == [])
    asked.clear()
    _run_auto(raw, cfg, last=dict(out, not_before=0))
    check("control: after that hour it reads again", len(asked) > 0)

    x.old["42-102"], x.chats["42:102"] = 1, [_event(41, "message")]
    no_posts = lambda client, url, **k: (200, {}, "") if url.endswith(".js") or url.endswith(
        "x.com/") else x.raw(client, url, **k)
    out, code, *_rest = _run_auto(no_posts, {"every": "hour", "kinds": ["tweet", "dm"]})
    check("posts unreadable -> messages still erased, run not called a success",
          out["conversations"] == 1 and code == 1)

    t = _mixed()
    both = lambda client, url, **k: (x.raw(client, url, **k) if "/dm/" in url or "XChat" in url
                                     or "PageQuery" in url or "PageRequest" in url
                                     else t.raw(url, **k))
    now = int(auto.time.time())
    _run_auto(both, {"every": "10min", "kinds": ["tweet", "dm"]}, last={"posts_at": now - 1200})
    check("tweets read 20 min ago -> left for the next hour", t.sent == [])
    _run_auto(both, {"every": "10min", "kinds": ["tweet", "dm"]}, last={"posts_at": now - 3600})
    check("control: an hour later they go", t.sent == ["1"])


def test_only_one():
    print("window and task at the same time")
    if sys.platform != "win32":
        return

    def free():
        try:
            with auto.only_one("42"):
                return True
        except XError:
            return False
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as d:
        os.environ["XWIPE_HOME"] = d
        try:
            with auto.only_one("42"):
                check("second one refused", not free())
            check("control: free again afterwards", free())
        finally:
            del os.environ["XWIPE_HOME"]


def test_simple_selection():
    print("first screen: what the button erases")
    var = lambda on: type("V", (), {"get": lambda self: on})()
    defaults = {k: on for k, _label, on in simple.KINDS}
    check("only tweets and replies ticked at first",
          [k for k, on in defaults.items() if on] == ["tweet", "reply"])

    class Ui:
        ticked = simple.Simple.ticked
        vars = {k: var(on) for k, on in defaults.items()}
        app = type("A", (), {"records": [{"id": k, "kind": k} for k in
                                         ("tweet", "reply", "retweet", "like")],
                             "dm": {"reach": {"1-2": {}}}})()
    sel, dm = simple.Simple.selection(Ui())
    check("retweets, likes and messages left out",
          [r["kind"] for r in sel] == ["tweet", "reply"] and dm is None)
    Ui.vars = {k: var(True) for k in defaults}
    sel, dm = simple.Simple.selection(Ui())
    check("control: all ticked -> all taken", len(sel) == 4 and dm is not None)


def test_result_with_messages():
    print("result: posts and messages together")
    for dm, word in (({"deleted": 2, "failed": 0, "unverified": 0}, "Done"),
                     ({"deleted": 1, "failed": 1, "unverified": 0}, "Incomplete"),
                     ({"error": "no answer"}, "Incomplete")):
        said, boxes = [], []

        class Ui:
            records, checked = [{"id": "1"}], {"1"}
            status_var = type("S", (), {"set": lambda self, text: said.append(text)})()
            _repopulate = lambda self: None
            log = lambda self, msg, level: None
        res = Result()
        res.deleted, res.removed = 1, {"1"}
        old, app.messagebox.showwarning = app.messagebox.showwarning, lambda *a, **k: boxes.append(a)
        try:
            App._on_result(Ui(), res, dm)
        finally:
            app.messagebox.showwarning = old
        check("%s -> %s" % (sorted(dm.items()), word), said[0].startswith(word + ": 1 erased")
              and bool(boxes) == ("error" in dm))


# ------------------------------------------ second look at the engine, 2027-01-01

def _client():
    c = XClient(AUTH, CT0)
    c._bundle = _bundle()
    return c


def test_reply_starting_with_rt():
    print("a reply that starts with 'RT @'")
    x = FakeTimelines({"1": {"full_text": "RT @bob: indeed", "in_reply_to_status_id_str": "9",
                             "in_reply_to_screen_name": "alice"},
                       "2": {"full_text": "RT @bob: typed by hand"}},
                      {"UserTweets": [["1", "2"]]})
    c = _client()
    c._raw = lambda url, **k: x.raw(url, **k)
    kinds = {r["id"]: r["kind"] for r in c.scan("111", page_delay=0)}
    check("it stays a reply, so unticked replies are left alone", kinds.get("1") == "reply")
    check("control: without a reply it is a tweet", kinds.get("2") == "tweet")


def test_untick_all_means_all():
    print("detailed screen: untick all")

    class Ui:
        worker = None
        records = [{"id": "1", "kind": "tweet"}, {"id": "2", "kind": "like"}]
        _pending, checked = records[:1], {"1", "2"}
        tree = type("T", (), {"get_children": lambda self: []})()
        _update_counts = lambda self, n: None
        _bulk_check = App._bulk_check
    ui = Ui()
    App._check_none(ui)
    check("rows hidden by the filter are unticked too", ui.checked == set())
    App._check_all(ui)
    check("control: tick all only takes what is shown", ui.checked == {"1"})
    ui.worker = object()
    App._check_none(ui)
    check("selection locked while erasing", ui.checked == {"1"})


def test_unreadable_is_not_gone():
    print("unreadable tweet: neither gone nor unliked")
    c = _client()
    answer = lambda d: setattr(c, "gql_get", lambda *a, **k: {"data": d})
    answer({})
    check("answer without a tweet field -> unknown", c.exists("5") is None)
    answer({"tweetResult": {"result": {"__typename": "TweetUnavailable"}}})
    check("unavailable tweet -> like unknown", c.still_liked("5") is None)
    answer({"tweetResult": {}})
    check("control: empty field -> deleted", c.exists("5") is False and c.still_liked("5") is False)
    answer({"tweetResult": {"result": {"__typename": "Tweet", "legacy": {"favorited": False}}}})
    check("control: read and not liked -> removed", c.still_liked("5") is False)


def test_session_lost_while_checking():
    print("session lost during the second try")

    class C(MiniClient):
        calls = 0

        def delete_tweet(self, tid):
            self.calls += 1
            if self.calls > 2:
                raise AuthError("expired")
            return True

        def exists(self, tid):
            return True
    c = C()
    try:
        Engine(c, "42", MiniStore()).delete_selection(
            [{"id": i, "kind": "tweet"} for i in "12"], delay=0)
        raised = False
    except AuthError:
        raised = True
    check("reported as an expired session, no further request", raised and c.calls == 3)


def test_session_never_in_clear():
    print("session at rest")
    if sys.platform == "win32":
        old = acct._dpapi

        def broken(*_a):
            raise OSError("no DPAPI")
        acct._dpapi = broken
        try:
            acct.seal("secret")
            kept = True
        except OSError:
            kept = False
        finally:
            acct._dpapi = old
        check("encryption refused by Windows -> nothing written in clear", not kept)
        return
    modes, dump, mask = [], json.dump, os.umask(0o022)
    with tempfile.TemporaryDirectory() as d:
        os.environ["XWIPE_HOME"] = d
        acct.json.dump = lambda data, f, **k: (modes.append(os.fstat(f.fileno()).st_mode & 0o777),
                                               dump(data, f, **k))
        try:
            acct.save_accounts([])
        finally:
            acct.json.dump = dump
            os.umask(mask)
            del os.environ["XWIPE_HOME"]
    check("file private before the first byte is written", modes == [0o600])


def test_rate_limit_edges():
    print("rate limit: edges")
    clock, naps = [1000.0], []
    old = api.time

    class Time:
        time = staticmethod(lambda: clock[0])

        @staticmethod
        def sleep(s):
            clock[0] += s
    api.time = Time
    try:
        def wait(headers):
            start = clock[0]
            _client()._sleep_for_rate_limit(headers, 3)
            return clock[0] - start
        check("reset 905 s away is respected", wait(
            {"x-rate-limit-reset": str(clock[0] + 905)}) >= 905)
        check("reset already past -> short pause", wait(
            {"x-rate-limit-reset": str(clock[0] - 1)}) <= 10)
        check("control: no header -> growing pause", wait({}) >= 180)
        c = _client()
        c._raw = lambda url, **k: (429, {}, "")
        c._sleep_for_rate_limit = lambda h, n: naps.append(n)
        for call in (c.gql_get, c.gql_post):
            naps.clear()
            try:
                call("Likes", {}, tries=3)
            except XError:
                pass
            check("no pause after the last try", naps == [1, 2])
    finally:
        api.time = old
    boom = urllib.error.HTTPError("u", 429, "m", email.message_from_string(
        "X-Rate-Limit-Reset: 5\n\n"), io.BytesIO(b""))
    opener = urllib.request.urlopen

    def refuse(*_a, **_k):
        raise boom
    urllib.request.urlopen = refuse
    try:
        headers = _client()._raw("https://x.com/")[1]
    finally:
        urllib.request.urlopen = opener
    check("header found whatever its case", headers.get("x-rate-limit-reset") == "5")


def test_result_trusts_the_engine():
    print("result: failures count even with an empty selection")

    class Ui:
        records, checked = [{"id": "1"}], set()
        status_var = type("S", (), {"set": lambda self, text: said.append(text)})()
        _repopulate = lambda self: None
        log = lambda self, msg, level: None
    said, res = [], Result()
    res.failed = 1
    App._on_result(Ui(), res)
    check("one failure -> Incomplete", said[0].startswith("Incomplete"))


def test_cancelled_import_keeps_nothing():
    print("paste dialog: cancel")
    for cancelled in (True, False):
        nop = lambda *a, **k: None
        widget = type("W", (), {"get": lambda self, *a: "%s\n%s" % (AUTH, CT0), "configure": nop})()

        class Now:
            def __init__(self, fn, q):
                self.fn = fn

            def cancelled(self):
                return cancelled

            def start(self):
                self.fn(self)
        ui = type("D", (), {"text": widget, "msg": widget, "btn_ok": widget,
                            "q": type("Q", (), {"put": nop})()})()
        saved = app.Worker, XClient.viewer
        app.Worker = Now
        XClient.viewer = lambda self: {"rest_id": "7", "screen_name": "s", "name": "S"}
        with tempfile.TemporaryDirectory() as d:
            os.environ["XWIPE_HOME"] = d
            try:
                app.ImportDialog._import(ui)
                kept = len(acct.load_accounts())
            finally:
                app.Worker, XClient.viewer = saved
                del os.environ["XWIPE_HOME"]
        check("cancelled -> no account kept" if cancelled else "control: not cancelled -> kept",
              kept == (0 if cancelled else 1))


def test_old_bundle_still_served():
    print("X changed its ids, the old bundle is still served")
    for fixable in (True, False):
        asked = []

        def raw(url, **_k):
            asked.append(url)
            if url == "https://x.com/":
                return 200, {}, "main.beef.js" if fixable else ""
            if url.endswith("beef.js"):
                return 200, {}, _bundle().replace('"q"', '"new"')
            if url.endswith(".js"):
                return 200, {}, _bundle()
            return (200, {}, '{"data":{"ok":1}}') if "/new/" in url else (404, {}, "")
        c = XClient(AUTH, CT0)
        c._raw = raw
        nap, api.time.sleep = api.time.sleep, lambda s: None
        try:
            try:
                got = c.gql_get("Likes", {})
            except XError:
                got = None
            sent = c.gql_post("DeleteTweet", {})
        finally:
            api.time.sleep = nap
        if fixable:
            check("404 -> current ids read, request sent again", got == {"data": {"ok": 1}}
                  and sent == {"data": {"ok": 1}})
        else:
            check("control: still 404 -> clear failure, home page not hammered",
                  got is None and sent.get("_http") == 404 and asked.count("https://x.com/") == 4)


def test_dm_stuck_cursor():
    print("private messages: stuck cursor, endless rate limit")
    calls = []
    page = {"items": [], "c": {"__typename": "More", "cursor_id": "STUCK"}}
    nap, wipe_dms.time.sleep = wipe_dms.time.sleep, lambda s: None
    try:
        try:
            list(wipe_dms.xchat_pages(None, page, lambda c: calls.append(c) or page,
                                      "c", "items", "End"))
            raised = False
        except XError:
            raised = True
        check("same cursor twice -> stops with an error", raised and len(calls) == 1)
    finally:
        wipe_dms.time.sleep = nap
    x = FakeX()
    x.broken["delete.json"] = (429, {}, "")
    tries = []
    old, XClient._sleep_for_rate_limit = XClient._sleep_for_rate_limit, \
        lambda self, h, n: tries.append(n)
    try:
        out, code, *_rest = _run_dms(x, "--go")
    finally:
        XClient._sleep_for_rate_limit = old
    check("X keeps refusing -> gives up after one conversation",
          code == 1 and out["failed"] == 3 and len(tries) <= 5)


def test_stop_while_reading():
    print("stop while reading")
    x = FakeTimelines({"1": {}, "2": {}}, {"UserTweets": [["1"], ["2"]]})
    for stop in (True, False):
        c, asked = _client(), []

        def raw(url, **k):
            asked.append(url)
            return x.raw(url, **k)
        c._raw = raw
        c.set_stop_check(lambda: stop and bool(asked))
        c.scan("111", page_delay=0)
        check("stopped -> said incomplete" if stop else "control: read to the end -> complete",
              bool(c.incomplete) == stop and (not stop or {"tweets", "like"} <= c.incomplete))


def main():
    for fn in (test_import_formats, test_seal, test_store_roundtrip,
               test_partition_method, test_shred_archives, test_result_summary,
               test_incomplete_read_is_not_success,
               test_dead_network_is_not_success, test_network_errors_are_xerror,
               test_stale_done_state, test_stop_keeps_unprocessed_rows,
               test_refused_or_unverified_is_not_success, test_verify_never_overclaims,
               test_lists_read_to_the_end, test_manual_rt_is_wiped, test_wipe_recent,
               test_app_does_not_say_done,
               test_manual_rt_is_a_tweet, test_rate_limit_wait, test_dm_count, test_dm_wipe,
               test_dm_outage, test_dm_refused, test_dm_still_there,
               test_dm_no_archive_no_deletion, test_dm_wrong_session, test_dm_every,
               test_session_from_cookies, test_sign_in_wait, test_languages, test_task_xml,
               test_auto_erases_only_ticked, test_auto_session_expired, test_auto_messages,
               test_only_one, test_simple_selection, test_result_with_messages,
               test_reply_starting_with_rt,
               test_untick_all_means_all,
               test_unreadable_is_not_gone,
               test_session_lost_while_checking,
               test_session_never_in_clear,
               test_rate_limit_edges,
               test_result_trusts_the_engine,
               test_cancelled_import_keeps_nothing,
               test_old_bundle_still_served,
               test_dm_stuck_cursor,
               test_stop_while_reading):
        fn()
    print("\n%d passe(s), %d echec(s)" % (PASS, FAIL))
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
