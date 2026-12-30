"""Efface tous les tweets et reponses d'un compte (jamais les retweets ni les likes).

    python wipe_all.py <rest_id>                   # compte et archive, ne supprime rien
    python wipe_all.py <rest_id> --go              # supprime et verifie
    python wipe_all.py <rest_id> --every 94 [--go] # ne fait rien si le dernier passage a moins de 94 h

Ecrit last.json (lu par la sonde des acces du serveur). Sortie 1 en cas d'echec.
"""
import json
import os
import sys
import time

from xwipe import account
from xwipe.api import XClient, XError
from xwipe.engine import Engine, Store

KINDS = {"tweet", "reply"}


def select(records):
    return [r for r in records if r.get("kind") in KINDS]


def due(last, hours, now):
    # Un echec se retente a l'heure suivante, une reussite attend son tour.
    return not last.get("ok") or now - last.get("at", 0) >= hours * 3600


def selftest():
    recs = [{"kind": k} for k in ("tweet", "reply", "retweet", "like", None)]
    assert [r["kind"] for r in select(recs)] == ["tweet", "reply"]
    assert due({}, 94, 0) and due({"ok": False, "at": 100}, 94, 101)
    assert not due({"ok": True, "at": 0}, 94, 94 * 3600 - 1)
    assert due({"ok": True, "at": 0}, 94, 94 * 3600)
    print("selftest ok")


def main():
    args = sys.argv[1:]
    if "--selftest" in args:
        return selftest()
    if not args or args[0].startswith("--"):
        sys.exit(__doc__)
    rest_id, go = args[0], "--go" in args
    store = Store(account.data_dir(), rest_id)
    path = os.path.join(store.dir, "last.json")
    try:
        with open(path, encoding="utf-8") as f:
            last = json.load(f)
    except (OSError, ValueError):
        last = {}
    # Un passage a blanc ne retarde pas le premier vrai passage.
    if "--every" in args and last.get("go") == go and not due(
            last, float(args[args.index("--every") + 1]), time.time()):
        return
    out = {"at": int(time.time()), "go": go, "ok": False}
    log = lambda msg, *_: print(msg, flush=True)
    try:
        acc = next((a for a in account.load_accounts() if a["rest_id"] == rest_id), None)
        if acc is None:
            raise XError("compte absent")
        engine = Engine(XClient(*account.credentials_of(acc), log=log), rest_id, store, log=log)
        todo = select(engine.scan())
        out["found"] = len(todo)
        missed = sorted(engine.client.incomplete - {"like"})
        if missed:
            out["incomplete"] = missed
        if go:
            res = engine.delete_selection(todo)
            out.update(deleted=res.deleted, failed=res.failed, unverified=res.unverified)
            print(res.summary(), *res.errors, sep="\n")
        out["ok"] = not (out.get("failed") or out.get("unverified") or missed)
    except XError as ex:
        out["error"] = "%s: %s" % (type(ex).__name__, ex)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(out, f)
    print(out)
    if not out["ok"]:
        sys.exit(1)


if __name__ == "__main__":
    main()
