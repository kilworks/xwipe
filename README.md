# XWipe

Delete your own tweets, replies, retweets and likes on X (Twitter), from a
desktop app. You import an account by pasting its session cookies, read the
account, pick what to remove, and confirm. The machine talks to x.com directly:
no server, no API key, nothing sent anywhere else.

![XWipe](docs/screenshot.png)

## What it does

- Reads the full account back to its creation date: tweets, replies, retweets,
  and likes, merged and de-duplicated across X's timelines.
- Removes exactly what you select. Tweets and replies are deleted, retweets are
  undone on the source tweet, likes are removed with UnfavoriteTweet.
- Verifies every removal by re-querying the tweet id, since an HTTP 200 does not
  prove deletion (X is eventually consistent and the timelines lag).
- Keeps a local archive before any deletion, so you have a copy of what you
  removed. X allows no undo on its side.

## Why it is built this way

- **Identity by rest_id, never the handle.** A renamed account keeps its rest_id,
  which is the only stable identifier. XWipe only ever touches content owned by
  the session it holds.
- **queryId extracted at runtime.** X rotates its GraphQL query ids; XWipe reads
  them from the current web bundle instead of hardcoding them.
- **Cookies encrypted at rest.** On Windows they are sealed with DPAPI, bound to
  your Windows user. A stolen file on another machine is useless.

## Run it

Download `XWipe.exe` and double-click. It is a single standalone file, no
install, no dependency.

To run from source (Python 3, standard library only, needs tkinter):

    python -m xwipe

## Import an account

The simplest path uses the EditThisCookie browser extension:

1. Open x.com while logged into the account.
2. Click the EditThisCookie icon, then Export.
3. Paste the whole export into XWipe. It finds `auth_token` and `ct0` on its own.

A raw `Cookie:` header copied from the browser dev tools works too, as does
pasting the two values `auth_token` and `ct0` one under the other.

## Use it

1. Pick the account, click Read the account.
2. Filter by type (tweets, replies, retweets, likes) and check what you want to
   remove. Space or Enter toggles a row; the toolbar checks or clears the view.
3. Click Delete the selection and confirm. Removal runs, then a verification
   pass re-checks each item and retries anything still present. An item X would not
   confirm as gone stays in the list, and the last line says `Incomplet`.
4. Erase local backups when you are done, to remove the on-disk copy of what was
   read.

## Wipe everything from a server

`wipe_all.py` removes every tweet and reply of one account (retweets and likes stay) without the
window. It never touches likes. It needs Python 3 and nothing else.

Copy `wipe_all.py` and the `xwipe/` folder to the server, then import the account
once. Paste the cookies at the prompt, on one line, so they stay out of the shell
history:

    python3 -c "
    from getpass import getpass
    from xwipe import account
    from xwipe.api import XClient
    a, c = account.parse_credentials(getpass('cookies: '))
    w = XClient(a, c).viewer()
    account.upsert_account(w['rest_id'], w['screen_name'], w['name'], a, c)
    print(w['rest_id'])"

The number it prints is the `rest_id` used below.

| Command | Effect |
|---|---|
| `python3 wipe_all.py <rest_id>` | Counts and archives. Deletes nothing. |
| `python3 wipe_all.py <rest_id> --go` | Deletes now, then checks each item on X. |
| `python3 wipe_all.py <rest_id> --every 94 --go` | Same, but exits at once if the last success is under 94 hours old. |

The last line of output is the count, also saved in `last.json`:

    {'at': 1798501714, 'go': True, 'ok': True, 'found': 1, 'deleted': 1, 'failed': 0, 'unverified': 0}

The exit code is 1 when something failed, when X did not answer the check of a
deleted item (counted under `unverified`, never under `deleted`), or when a timeline
of your own posts could not be read to the end (listed under `incomplete`). Run it again: a
failed run is not held back by `--every`.

To repeat it on a schedule, put your `rest_id`, user and folder in
`server/xwipe.service`, add `--go` to its `ExecStart` line, copy it and
`server/xwipe.timer` to `/etc/systemd/system/`, then:

    sudo systemctl daemon-reload
    sudo systemctl enable --now xwipe.timer

The timer fires every hour and `--every` decides whether to act, so a reboot
delays a run by an hour at most. A manual `--go` restarts the 94 hours.

Outside Windows there is no DPAPI: the cookies sit unencrypted in
`~/.xwipe/accounts.json`, readable by their owner only. Set `XWIPE_HOME` to use
another folder.

## Delete private messages from a server

`wipe_dms.py` does the same for private conversations. Copy it next to
`wipe_all.py`; it uses the same imported account.

| Command | Effect |
|---|---|
| `python3 wipe_dms.py <rest_id>` | Counts. Deletes nothing, archives nothing. |
| `python3 wipe_dms.py <rest_id> --go` | Archives, deletes, then reads both lists again. |
| `python3 wipe_dms.py <rest_id> --every 94 --go` | Same, but exits at once if the last success is under 94 hours old. |

**The other person keeps their copy.** X deletes a conversation "for the
authenticated user only; other participants keep it"
([X API documentation](https://docs.x.com/x-api/chat/delete-a-chat-conversation)).

X has two message systems, and the script reads both. The old one (`/1.1/dm`)
can delete, but does not show end-to-end encrypted messages. The new one (XChat)
lists everything, including conversations you already deleted, but its deletion has
to be signed with a key protected by your chat passcode, which this script does not
have. So these are counted under `not_covered` and left alone:

- `encrypted`: conversations holding only encrypted messages;
- `empty`: conversations still listed without any message;
- `groups`: deleting a group conversation makes you leave the group.

Delete the first two with the [browser script](#delete-encrypted-conversations-from-the-browser)
or in the X app. They do not make the run fail, so read `not_covered`
before calling the account empty. The result is saved in `last_dms.json`:

    {'at': 1798526834, 'go': False, 'ok': True, 'conversations': 6, 'can_delete': 4, 'messages': 31, 'encrypted_messages': 9, 'not_covered': {'encrypted': 1, 'empty': 0, 'groups': 1}}

`messages` leaves groups out. With `--go`, `deleted` and `failed` follow, and `refused` counts the HTTP
errors X gave. A conversation is `deleted` only once it is gone from both systems.
The exit code is 1 when one is still there, or when a list, a history or an answer
could not be read to the end; in that last case nothing is deleted.

The archive is `~/.xwipe/accounts/<rest_id>/archive-dm-<date>.json`, readable by
its owner only. Encrypted messages are saved as X sends them, still encrypted.
X limits how fast histories can be read, so a run can pause for several minutes.

To schedule it, use `server/xwipe-dms.service` and `server/xwipe-dms.timer` the
same way as above. It does not touch `xwipe.timer`.

## Delete encrypted conversations from the browser

`userscript/xwipe-dms.user.js` is a [Tampermonkey](https://www.tampermonkey.net)
script. While a tab is open on `x.com/i/chat` with chat unlocked, it deletes the
one-to-one conversations of the list every hour, by clicking X's own "Delete
conversation" and "Confirm". X's client signs the deletion itself: the script reads
no passcode, key or cookie, and sends nothing on its own.

1. In Tampermonkey: Create a new script, paste the file, save.
2. Open `x.com/i/chat`, then pick **Choose the account** in the Tampermonkey menu
   and enter the numeric id of the account. It is filled in when the list proves it.

It is off until that second step. The same menu turns it off and back on, and shows
the last result. Before acting, it checks that:

- the inbox belongs to the chosen account: two different conversations share only
  their owner, and a note to self proves it alone. With a single conversation and no
  note to self, nothing is deleted;
- no conversation is open, no text field has the focus, and the page got no key, click
  or wheel for two minutes. Any of these stops a run, which starts again later;
- X's dialog says the other people will still be able to see the conversation. If it
  says anything else, the script does not confirm and turns itself off.

Groups, notes to self, Grok chats and message requests are never touched. X must be in
English or French. Three refusals in a row end the run until the next hour, and the
list is read again at the end to count what is really gone. In a background tab,
browsers slow pages down: expect about two minutes per conversation. It only sees
conversations that are in the list.

Parts of it come from [x-dm-bulk-delete](https://github.com/LLLn-J/x-dm-bulk-delete)
(MIT, notice kept in the file).

## Limits

- X caps the profile history it serves at roughly 3200 posts per timeline. Past
  that server-side ceiling, no client can reach further back.
- The window runs on Windows only and its interface is French. `wipe_all.py`
  and `wipe_dms.py` also run on Linux.
- Not affiliated with X. You act on an account whose session you hold, and
  deletion on X is permanent.

## Build

    python -m PyInstaller xwipe.spec --noconfirm --clean

The result is `dist/XWipe.exe`.

## Tests

- `python tests.py` runs the offline suite (67 checks, 68 on
  Linux). No network.
- `python test_userscript.py` runs the browser script on a fake chat page (37 checks,
  about a minute). It needs `pip install playwright` and
  `python -m playwright install chromium`. Nothing reaches X.
- `ACCOUNT_ENV=<path to .env> python it_readonly.py` runs a live, read-only
  integration test against a real account. The destructive methods are trapped,
  so it cannot remove anything.

## License

XWipe is proprietary, commercial software. It is not open source and not free to
use. A valid paid license is required. See [LICENSE](LICENSE) for the terms, and
contact the copyright holder for licensing.
