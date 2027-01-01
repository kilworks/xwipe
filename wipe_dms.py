"""Delete the private conversations of an account, for that account only.

    python wipe_dms.py <rest_id>                   # counts, deletes nothing
    python wipe_dms.py <rest_id> --go              # archives, deletes, checks
    python wipe_dms.py <rest_id> --every 94 [--go] # exits at once if the last success is under 94 h old

X keeps two views of the same messages. The old one (/1.1/dm) can delete a
conversation but hides every end-to-end encrypted message. The new one (XChat)
lists everything but only accepts a deletion signed with a key locked behind the
owner's passcode. So XChat says what exists, /1.1/dm deletes what it can, and
the rest is reported under "not_covered".

Writes last_dms.json. Exits 1 on failure. Never prints an id, a handle or a text.
"""
import base64
import json
import os
import re
import struct
import sys
import time
import urllib.parse

from wipe_all import due
from xwipe import account
from xwipe.api import AuthError, XClient, XError
from xwipe.engine import Store

DM = "https://x.com/i/api/1.1/dm/"
PARAMS = {"include_groups": "true", "include_inbox_timelines": "true", "dm_users": "false",
          "filter_low_quality": "false", "include_quality": "all", "tweet_mode": "extended",
          "nsfw_filtering_enabled": "false"}
MAX_PAGES = 400
DELAY = 0.5
RECHECKS = (5, 20, 60)  # X is eventually consistent: seconds before each check

# XChat rejects a request whose variables are not named as in its own client.
SETTINGS = {"inbox_conversation_event_limit": 5, "inbox_conversation_limit": 20,
            "conversation_event_limit": 200, "user_event_limit": 500}
INBOX = """{ __typename
 inboxCursor { __typename ... on XChatGetInboxPageContinueCursor { cursor_id graph_snapshot_id } }
 items { has_more latest_message_events conversation_detail { __typename
  ... on XChatDirectConversationDetail { conversation_id }
  ... on XChatGroupConversationDetail { conversation_id } } } }"""
QUERIES = {
    "GetInitialXChatPageQuery": ("m1gzpOV8JFOTaFH0Xq7lMQ", "get_initial_chat_page", (
        "query GetInitialXChatPageQuery($query_settings: XChatPageQuerySettingsInput) "
        "{ get_initial_chat_page(query_settings: $query_settings, safety_level: XChat) "
        + INBOX + " }")),
    "GetInboxPageRequestQuery": ("sn-eWy4P0iEWEXUVuxTheg", "get_inbox_page", (
        "query GetInboxPageRequestQuery($continue_cursor: XChatGetInboxPageContinueCursorInput!, "
        "$query_settings: XChatPageQuerySettingsInput) { get_inbox_page(continue_cursor: "
        "$continue_cursor, query_settings: $query_settings, safety_level: XChat) " + INBOX + " }")),
    "GetMessageRequestsPageQuery": ("9ZPeVUiUU2_iLiGecVDydg", "get_message_requests_page", (
        "query GetMessageRequestsPageQuery($cursor: XChatGetMessageRequestsPageContinueCursorInput!, "
        "$query_settings: XChatPageQuerySettingsInput) { get_message_requests_page(cursor: $cursor, "
        "query_settings: $query_settings, safety_level: XChat) { __typename cursor { __typename "
        "... on XChatGetMessageRequestsPageContinueCursor { cursor_id descending } } "
        "message_request_items { conversation_id latest_message_events } } }")),
    "GetConversationPageQuery": ("GX9ZijkxG8AqRMQVD7hMnQ", "get_conversation_page", (
        "query GetConversationPageQuery($conversation_id: String, $min_local_sequence_id: "
        "NumericString!, $min_conversation_key_version: NumericString!, $query_settings: "
        "XChatPageQuerySettingsInput) { get_conversation_page(conversation_id: $conversation_id, "
        "min_local_sequence_id: $min_local_sequence_id, min_conversation_key_version: "
        "$min_conversation_key_version, query_settings: $query_settings, safety_level: XChat) "
        "{ __typename encoded_message_events has_more } }")),
}


# ------------------------------------------------------------------- requests

def send(client, url, what, **kw):
    for attempt in range(1, 6):
        status, headers, text = client._raw(url, **kw)
        if status == 429:
            if attempt < 5:
                client._sleep_for_rate_limit(headers, attempt)
            continue
        if status in (401, 403):
            raise AuthError("%s: session refused by X (HTTP %d)" % (what, status))
        return status, text
    raise XError("%s: still rate limited" % what)


def read(client, url, what, *path, **kw):
    """JSON found under `path`. Anything else raises: an odd answer is never an empty inbox."""
    status, text = send(client, url, what, **kw)
    if status != 200:
        raise XError("%s: HTTP %d" % (what, status))  # the body can hold ids
    try:
        data = json.loads(text)
        if data.get("errors"):
            raise XError("%s: X returned errors" % what)
        for key in path:
            data = data[key]
        if not isinstance(data, dict):
            raise TypeError
        return data
    except (ValueError, KeyError, TypeError, AttributeError):
        raise XError("%s: unreadable response" % what) from None


def legacy(client, path, key, **params):
    return read(client, DM + path + "?" + urllib.parse.urlencode({**PARAMS, **params}),
                path.split("/")[0], key)


def xchat(client, name, **variables):
    query_id, field, query = QUERIES[name]
    body = {"operationName": name, "queryId": query_id, "query": query,
            "variables": {**variables, "query_settings": SETTINGS}}
    return read(client, "https://api.x.com/graphql/%s/%s" % (query_id, name), name, "data", field,
                data=json.dumps(body).encode(), method="POST")


# --------------------------------------------------------------- XChat events

def _thrift(b, i, kind):
    """One Thrift TBinaryProtocol value: (value, next offset)."""
    if kind in (2, 3):
        return b[i], i + 1
    if kind in (4, 6, 8, 10):
        fmt, size = {4: (">d", 8), 6: (">h", 2), 8: (">i", 4), 10: (">q", 8)}[kind]
        return struct.unpack_from(fmt, b, i)[0], i + size
    if kind == 11:
        end = i + 4 + struct.unpack_from(">i", b, i)[0]
        if not i + 4 <= end <= len(b):
            raise ValueError("bad length")
        return b[i + 4:end], end
    if kind == 12:
        out = {}
        while b[i]:
            field = struct.unpack_from(">h", b, i + 1)[0]
            out[field], i = _thrift(b, i + 3, b[i])
        return out, i + 1
    if kind in (14, 15):
        inner, count = struct.unpack_from(">bi", b, i)
        i, out = i + 5, []
        for _ in range(count):
            value, i = _thrift(b, i, inner)
            out.append(value)
        return out, i
    if kind == 13:
        kt, vt, count = struct.unpack_from(">bbi", b, i)
        i, out = i + 6, []
        for _ in range(count):
            k, i = _thrift(b, i, kt)
            v, i = _thrift(b, i, vt)
            out.append((k, v))
        return out, i
    raise ValueError("unknown thrift type")


def decode(blob):
    try:
        ev = _thrift(base64.b64decode(blob + "=" * (-len(blob) % 4)), 0, 12)[0]
        detail = ev[7]
        return {"seq": int(ev[1]), "at": int(ev[6]), "sender": ev.get(3, b"").decode(),
                "message": 1 in detail, "delete": 8 in detail,
                "encrypted": 1 in detail and bool(detail[1].get(101)), "raw": blob}
    except (ValueError, KeyError, IndexError, TypeError, AttributeError, struct.error):
        raise XError("unreadable XChat event") from None


def live_messages(events, me):
    """Messages newer than the account's own last deletion. X keeps listing deleted conversations."""
    cut = max([e["at"] for e in events if e["delete"] and e["sender"] == me], default=-1)
    return [e for e in events if e["message"] and e["at"] > cut]


def was_deleted(events, me):
    return any(e["delete"] and e["sender"] == me for e in events) and not live_messages(events, me)


# ------------------------------------------------------------------ inventory

def key_of(cid):
    """Same key for "1:2" (XChat) and "1-2" (/1.1/dm). None for a group."""
    m = re.fullmatch(r"(\d+)[:-](\d+)", str(cid))
    return "-".join(sorted(m.groups(), key=int)) if m else None


def legacy_inbox(client):
    first = legacy(client, "inbox_initial_state.json", "inbox_initial_state")
    timelines = first.get("inbox_timelines") or {}
    if "trusted" not in timelines or "untrusted" not in timelines:
        raise XError("inbox_initial_state.json: unreadable response")
    found = dict(first.get("conversations") or {})
    for name, page in timelines.items():
        cursor = None
        for _ in range(MAX_PAGES):
            if page.get("status") == "AT_END":
                break
            if page.get("status") != "HAS_MORE" or page.get("min_entry_id") in (None, cursor):
                raise XError("inbox %s: list cut before its end" % name)
            cursor = page["min_entry_id"]
            time.sleep(DELAY)
            page = legacy(client, "inbox_timeline/%s.json" % name, "inbox_timeline", max_id=cursor)
            found.update(page.get("conversations") or {})
        else:
            raise XError("inbox %s: list cut before its end" % name)
    return found


def xchat_pages(client, page, following, cursor_key, items_key, end):
    """Every item of a paged XChat list. Stops only on X's own end marker."""
    seen = set()
    for _ in range(MAX_PAGES):
        if not isinstance(page.get(items_key), list):
            raise XError("XChat list: unreadable response")
        yield from page[items_key]
        cursor = page.get(cursor_key) or {}
        if cursor.get("__typename") == end:
            return
        if not cursor.get("cursor_id") or cursor["cursor_id"] in seen:
            break
        seen.add(cursor["cursor_id"])
        time.sleep(DELAY)
        page = following({k: v for k, v in cursor.items() if k != "__typename" and v is not None})
    raise XError("XChat list cut before its end")


def full_events(client, cid, events, me):
    """Page back to the first event, or to the account's own last deletion."""
    seen = {e["seq"]: e for e in events}
    for _ in range(MAX_PAGES):
        if any(e["delete"] and e["sender"] == me for e in seen.values()):
            return list(seen.values())
        time.sleep(DELAY)
        page = xchat(client, "GetConversationPageQuery", conversation_id=cid,
                     min_local_sequence_id=str(min(seen)) if seen else "0",
                     min_conversation_key_version="0")
        before = len(seen)
        seen.update((e["seq"], e) for e in map(decode, page.get("encoded_message_events") or []))
        if page.get("has_more") is False:
            return list(seen.values())
        if len(seen) == before:
            break
    raise XError("conversation history cut before its end")


def history(client, key):
    """Every entry /1.1/dm still serves for a conversation."""
    out, cursor = [], None
    for _ in range(MAX_PAGES):
        extra = {"max_id": cursor} if cursor else {}
        page = legacy(client, "conversation/%s.json" % key, "conversation_timeline",
                      context="FETCH_DM_CONVERSATION_HISTORY", count="100", **extra)
        out.extend(page.get("entries") or [])
        if page.get("status") == "AT_END":
            return out
        if page.get("status") != "HAS_MORE" or page.get("min_entry_id") in (None, cursor):
            break
        cursor = page["min_entry_id"]
        time.sleep(DELAY)
    raise XError("conversation history cut before its end")


def inventory(client, me, histories=True):
    """What is still in the account: {"reach", "encrypted", "empty": {key: ...}, "groups": n}.

    `histories=False` keeps the latest events only: enough to see what is left, not to count.
    """
    old = legacy_inbox(client)
    chats, groups = {}, set()
    first = xchat(client, "GetInitialXChatPageQuery")
    for item in xchat_pages(client, first,
                            lambda c: xchat(client, "GetInboxPageRequestQuery", continue_cursor=c),
                            "inboxCursor", "items", "XChatGetInboxPageEndCursor"):
        cid = (item.get("conversation_detail") or {}).get("conversation_id")
        if not cid:
            raise XError("XChat list: conversation without an id")
        if key_of(cid) is None:
            groups.add(str(cid).lstrip("g"))
            continue
        events = [decode(b) for b in item.get("latest_message_events") or []]
        if histories and item.get("has_more"):
            events = full_events(client, cid, events, me)
        chats[key_of(cid)] = events
    first = xchat(client, "GetMessageRequestsPageQuery", cursor={"descending": True})
    for item in xchat_pages(client, first,
                            lambda c: xchat(client, "GetMessageRequestsPageQuery", cursor=c),
                            "cursor", "message_request_items",
                            "XChatGetMessageRequestsPageEndCursor"):
        cid = item.get("conversation_id")
        if not cid:
            raise XError("XChat requests: conversation without an id")
        if key_of(cid) is None:
            groups.add(str(cid).lstrip("g"))
        else:
            chats.setdefault(key_of(cid), [decode(b) for b in
                                           item.get("latest_message_events") or []])
    metas = {}
    for cid, meta in old.items():
        if meta.get("type") == "ONE_TO_ONE" and key_of(cid):
            metas[key_of(cid)] = meta
        else:
            groups.add(str(cid).lstrip("g"))
    if any(me not in key.split("-") for key in [*chats, *metas]):
        raise XError("a conversation does not include this account, wrong session?")

    inv = {"reach": {}, "encrypted": {}, "empty": {}, "groups": len(groups)}
    for key in sorted({*chats, *metas}):
        events = chats.get(key, [])
        messages = live_messages(events, me)
        if key in metas or any(not m["encrypted"] for m in messages):
            inv["reach"][key] = {"meta": metas.get(key), "events": events, "messages": messages}
        elif messages:
            inv["encrypted"][key] = {"messages": messages}
        elif not was_deleted(events, me):
            inv["empty"][key] = {"messages": []}
    return inv


# ------------------------------------------------------------------- deletion

def archive(client, store, reach):
    """The only copy left afterwards. Any unreadable history raises, before the first deletion."""
    records = []
    for key, conv in reach.items():
        records.append({"id": key, "meta": conv["meta"], "entries": history(client, key),
                        "xchat_events": [e["raw"] for e in conv["events"]]})
        time.sleep(DELAY)
    # "archive-" prefix: Store.shred_archives erases it with the others.
    path = os.path.join(store.dir, "archive-dm-%s.json" % time.strftime("%Y%m%d-%H%M%S"))
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with open(fd, "w", encoding="utf-8") as f:
        json.dump({"saved_at": int(time.time()), "conversations": records}, f, ensure_ascii=False)
        f.flush()
        os.fsync(f.fileno())


def delete(client, key):
    headers = dict(client._headers(), origin="https://x.com")
    headers["content-type"] = "application/x-www-form-urlencoded"
    status, _ = send(client, DM + "conversation/%s/delete.json" % key, "delete",
                     data=b"", method="POST", headers=headers)
    return status


def wipe(client, me, store, inv, out):
    # shortcut: a message received between the archive and the deletion is not archived,
    # archive each conversation right before deleting it if that ever matters.
    archive(client, store, inv["reach"])
    refused = {}
    for key in inv["reach"]:
        try:
            status = delete(client, key)
        except AuthError:
            raise
        except XError:
            status = 0  # no network, or still rate limited: the next ones would wait as long
        if status not in (200, 204):
            refused["HTTP %d" % status] = refused.get("HTTP %d" % status, 0) + 1
        if status == 0:
            break
        time.sleep(DELAY)
    if refused:
        out["refused"] = refused
    # A 200 proves nothing: only a fresh read of both views does.
    out["unverified"] = len(inv["reach"])
    for wait in RECHECKS:
        time.sleep(wait)
        now = inventory(client, me, histories=False)
        left = [k for k in inv["reach"] if any(k in now[g] for g in ("reach", "encrypted", "empty"))]
        if not left:
            break
    out.update(deleted=len(inv["reach"]) - len(left), failed=len(left), unverified=0)


def main():
    args = sys.argv[1:]
    if not args or args[0].startswith("--"):
        sys.exit(__doc__)
    me, go = args[0], "--go" in args
    store = Store(account.data_dir(), me)
    path = os.path.join(store.dir, "last_dms.json")
    try:
        with open(path, encoding="utf-8") as f:
            last = json.load(f)
    except (OSError, ValueError):
        last = {}
    # A dry run does not delay the first real one.
    if "--every" in args and last.get("go") == go and not due(
            last, float(args[args.index("--every") + 1]), time.time()):
        return
    out = {"at": int(time.time()), "go": go, "ok": False}
    try:
        acc = next((a for a in account.load_accounts() if a["rest_id"] == me), None)
        if acc is None:
            raise XError("account not imported")
        client = XClient(*account.credentials_of(acc), log=lambda msg, *_: print(msg, flush=True))
        if client.viewer()["rest_id"] != me:
            raise AuthError("the stored session belongs to another account")
        inv = inventory(client, me)
        shown = [c for g in ("reach", "encrypted", "empty") for c in inv[g].values()]
        out.update(conversations=len(shown) + inv["groups"], can_delete=len(inv["reach"]),
                   messages=sum(len(c["messages"]) for c in shown),
                   encrypted_messages=sum(m["encrypted"] for c in shown for m in c["messages"]),
                   not_covered={g: len(inv[g]) for g in ("encrypted", "empty")})
        out["not_covered"]["groups"] = inv["groups"]
        if go and inv["reach"]:
            wipe(client, me, store, inv, out)
        out["ok"] = not out.get("failed")
    except XError as ex:
        out["error"] = "%s: %s" % (type(ex).__name__, ex)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(out, f)
    print(out)
    if any(out.get("not_covered", {}).values()):
        print("Not everything can be deleted from here, see not_covered.")
    if not out["ok"]:
        sys.exit(1)


if __name__ == "__main__":
    main()
