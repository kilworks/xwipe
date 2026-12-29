"""Tests hors-ligne de XWipe. Aucun appel reseau.

Chaque test porte un temoin : il verifie qu'un cas correct passe ET qu'un cas
casse est bien rejete, sinon un test peut etre vert sans rien prouver.

    python tests.py
"""
import contextlib
import http.client
import io
import json
import os
import sys
import tempfile
import urllib.error
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from xwipe import account as acct  # noqa: E402
from xwipe.engine import Engine, Result  # noqa: E402
from xwipe.api import TIMELINES, XClient, XError  # noqa: E402
from xwipe.app import App  # noqa: E402  (importer ne cree aucune fenetre)
import wipe_all  # noqa: E402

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


def _fake_x(graphql):
    """XClient._raw hors ligne : sert un bundle factice, delegue le GraphQL."""
    bundle = "".join('queryId:"q",operationName:"%s",' % n for n in
                     [t[0] for t in TIMELINES] + ["Likes", "TweetResultByRestId", "DeleteTweet"])

    def raw(self, url, **kw):
        return (200, {}, bundle) if url.endswith(".js") else graphql(url)
    return raw


def _run_wipe_all(raw):
    old_raw, old_argv = XClient._raw, sys.argv
    with tempfile.TemporaryDirectory() as d:
        os.environ["XWIPE_HOME"] = d
        acct.upsert_account("111", "alice", "Alice", AUTH, CT0)
        XClient._raw, sys.argv = raw, ["wipe_all.py", "111", "--go"]
        try:
            with contextlib.redirect_stdout(io.StringIO()):
                try:
                    wipe_all.main()
                except SystemExit:
                    pass
            with open(os.path.join(d, "accounts", "111", "last.json")) as f:
                return json.load(f)
        finally:
            XClient._raw, sys.argv = old_raw, old_argv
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
          _run_wipe_all(_fake_x(lambda url: (200, {}, '{"data":{}}')))["ok"] is True)
    # les likes ne sont pas effaces par wipe_all : leur panne ne compte pas
    check("temoin: seule la timeline Likes en panne -> succes", _run_wipe_all(_fake_x(
        lambda url: (503, {}, "") if "/Likes?" in url else (200, {}, '{"data":{}}')))["ok"] is True)


def test_dead_network_is_not_success():
    print("reseau absent")

    def down(self, url, **kw):
        raise XError("reseau indisponible")
    check("aucun reseau -> pas un succes", _run_wipe_all(down)["ok"] is False)
    html = _fake_x(lambda url: (200, {}, "<html>"))
    check("reponse 200 illisible -> echec note dans last.json",
          _run_wipe_all(html)["ok"] is False)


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
    check("les elements non traites restent dans la liste",
          [r["id"] for r in ui.records] == ["2", "3"])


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


def main():
    for fn in (test_import_formats, test_seal, test_store_roundtrip,
               test_partition_method, test_shred_archives, test_result_summary,
               test_incomplete_read_is_not_success,
               test_dead_network_is_not_success, test_network_errors_are_xerror,
               test_stale_done_state, test_stop_keeps_unprocessed_rows,
               test_manual_rt_is_a_tweet):
        fn()
    print("\n%d passe(s), %d echec(s)" % (PASS, FAIL))
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
