"""Tests hors-ligne de XWipe. Aucun appel reseau.

Chaque test porte un temoin : il verifie qu'un cas correct passe ET qu'un cas
casse est bien rejete, sinon un test peut etre vert sans rien prouver.

    python tests.py
"""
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

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from xwipe import account as acct  # noqa: E402
from xwipe.engine import Engine, Result  # noqa: E402
from xwipe.api import TIMELINES, XClient, XError  # noqa: E402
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
    ui.records, ui.checked, ui.status = list(recs), set(), Nop()
    App._on_result(ui, res)
    check("les elements non traites ou non verifies restent dans la liste",
          [r["id"] for r in ui.records] == ["1", "2", "3"])


def test_app_does_not_say_done():
    print("mot de la fin dans l'appli")
    for removed, word in (({"1"}, "Incomplet"), ({"1", "2"}, "Termine")):
        said = []

        class Ui:
            records, checked = [{"id": "1"}, {"id": "2"}], {"1", "2"}
            status = type("S", (), {"configure": lambda self, text: said.append(text)})()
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
               test_dm_no_archive_no_deletion, test_dm_wrong_session, test_dm_every):
        fn()
    print("\n%d passe(s), %d echec(s)" % (PASS, FAIL))
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
