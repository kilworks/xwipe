"""Supprime les posts d'un compte XWipe plus recents que N heures.

    python wipe_recent.py <account_id> 38          # dry-run, liste seulement
    python wipe_recent.py <account_id> 38 --go     # supprime pour de vrai

Reutilise l'API et le trousseau DPAPI de XWipe. Rien n'est supprime sans --go.
"""
import sys, json, time, email.utils

# ponytail: console Windows en cp1252, les emojis des tweets la font planter
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

sys.path.insert(0, __file__.rsplit("\\", 1)[0])
from xwipe import account, api


def parse_when(rec):
    """created_at X est au format RFC 2822 ('Wed Sep 17 15:21:03 +0000 2026')."""
    raw = rec.get("created_at")
    if not raw:
        return None
    try:
        return email.utils.parsedate_to_datetime(raw).timestamp()
    except (TypeError, ValueError):
        return None


def main():
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    go = "--go" in sys.argv
    if len(args) != 2:
        sys.exit(__doc__)
    handle, hours = args[0], float(args[1])

    accounts = account.load_accounts()
    acc = next((a for a in accounts if a["screen_name"] == handle), None)
    if acc is None:
        sys.exit(f"compte {handle} absent du trousseau XWipe "
                 f"({[a['screen_name'] for a in accounts]})")

    auth_token, ct0 = account.credentials_of(acc)
    x = api.XClient(auth_token, ct0, log=lambda m: print(m, flush=True))
    cutoff = time.time() - hours * 3600

    print(f"scan de @{handle} (rest_id {acc['rest_id']})...")
    items = x.scan(acc["rest_id"])
    # ponytail: created_at manquant => on garde, jamais supprimer sur une date inconnue
    # ponytail: tweets+replies par defaut, --all inclut retweets et likes,
    # --replies ne garde que les reponses
    if "--replies" in sys.argv:
        kinds = {"reply"}
    elif "--all" in sys.argv:
        kinds = None
    else:
        kinds = {"tweet", "reply"}
    recent = [r for r in items
              if (t := parse_when(r)) is not None and t >= cutoff
              and (kinds is None or r.get("kind") in kinds)]
    recent.sort(key=lambda r: parse_when(r), reverse=True)

    print(f"\n{len(items)} items lus, {len(recent)} dans les {hours:g} dernieres heures:\n")
    for r in recent:
        print(f"  [{r.get('kind','?'):8}] {r['id']}  {(r.get('created_at') or '')[:22]}  "
              f"{(r.get('text','') or '')[:70]!r}")

    stamp = time.strftime("%Y%m%d-%H%M%S")
    out = f"wipe_recent-{handle}-{stamp}.json"
    with open(out, "w", encoding="utf-8") as fh:
        json.dump(recent, fh, ensure_ascii=False, indent=2)
    print(f"\narchive: {out}")

    if not go:
        print("\nDRY-RUN. Relance avec --go pour supprimer.")
        return

    ok = fail = 0
    for r in recent:
        kind = r.get("kind")
        if kind == "like":
            done = x.undo_like(r["id"])
        elif kind == "retweet":
            done = x.undo_retweet(r.get("source_id") or r["id"])
        else:
            done = x.delete_tweet(r["id"])
        print(f"  {'OK ' if done else 'ECHEC'} {kind} {r['id']}")
        ok, fail = (ok + 1, fail) if done else (ok, fail + 1)
        time.sleep(0.8)
    print(f"\n{ok} supprimes, {fail} echecs sur {len(recent)}")


if __name__ == "__main__":
    main()
