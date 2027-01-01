# XWipe

Erase your own tweets, replies, retweets, likes and private messages from X
(Twitter), from a Windows app. Sign in, tick what should go, confirm. It can then
repeat by itself. The app talks to x.com directly: no server, no API key, nothing
sent anywhere else.

![The first screen of XWipe](docs/simple.png)

## Three steps

1. Download `XWipe.exe` from the [releases page](https://github.com/kilworks/xwipe/releases)
   and double-click it. Nothing to install. It needs Windows 10 or 11, and Chrome or Edge.
2. Click **Sign in to X**. A separate browser window opens on x.com: sign in there as
   usual. It closes by itself once you are in.
3. Tick what you want gone, click **Erase**, and read the confirmation. It says how many
   items will go. This is permanent on X.

### Windows will warn you

XWipe.exe is not signed: a signing certificate costs money and this project has none. On the
first launch SmartScreen shows "Windows protected your PC" and hides the button: click
**More info**, then **Run anyway**. Some antivirus programs also distrust unsigned
single-file apps.

Do not take that on faith. Each release gives the SHA-256 of the file built by GitHub
Actions from this code. Compare it with yours in PowerShell, and do not run the file if they
differ:

    Get-FileHash .\XWipe.exe

## What it does

- Reads the full account back to its creation date: tweets, replies, retweets,
  and likes, merged and de-duplicated across X's timelines.
- Removes exactly what you select. Tweets and replies are deleted, retweets are
  undone on the source tweet, likes are removed with UnfavoriteTweet.
- Verifies every removal by re-querying the tweet id, since an HTTP 200 does not
  prove deletion (X is eventually consistent and the timelines lag).
- Keeps a local archive before any deletion, so you have a copy of what you
  removed. X allows no undo on its side.
- Speaks English, or French when Windows is in French.

## Why it is built this way

- **Identity by rest_id, never the handle.** A renamed account keeps its rest_id,
  which is the only stable identifier. XWipe only ever touches content owned by
  the session it holds.
- **queryId extracted at runtime.** X rotates its GraphQL query ids; XWipe reads
  them from the current web bundle instead of hardcoding them.
- **Cookies encrypted at rest.** On Windows they are sealed with DPAPI, bound to
  your Windows user. A stolen file on another machine is useless.

## How the sign-in works

XWipe starts your Chrome, or else Edge, on an empty profile in its own folder. Your usual
profile is never opened. You type your password on x.com, and XWipe does not read it: it only
reads the cookies of x.com in that window, over a debugging port picked at random and open to
this PC only. The port closes with the window and the profile is deleted right after. While
the window is open, another program running on your PC could use that port too.

The session is then kept encrypted in `%APPDATA%\XWipe`. **Sign out** erases it from the PC.

If the window does not work for you, **Paste cookies instead** accepts an export from the
EditThisCookie extension, a raw `Cookie:` header from the browser dev tools, or the two values
`auth_token` and `ct0` one under the other.

## What the first screen erases

Tweets and replies are ticked. Retweets, likes and private messages are not, and are never
touched unless you tick them. The number on the button is what will be erased, no more.

The last line gives the exact result. `Incomplete` means that something failed, or that X
would not confirm it is gone: those items stay in the list, so count again and erase again.

**Choose one by one** opens the detailed screen: filter by type, tick rows with Space or
Enter, then erase the selection. **Erase backups** there deletes the local copies.

![The detailed screen](docs/screenshot.png)

### Private messages

Erasing a conversation removes it for you only: **the other person keeps their copy**. XWipe
cannot erase end-to-end encrypted conversations and never leaves a group. The screen says how
many of each were left alone.

To have messages vanish on both sides, X Chat has its own "Disappearing messages" setting, for
each conversation. It applies to new messages, for every participant
([X Help Center](https://help.x.com/en/using-x/about-chat),
[X API documentation](https://docs.x.com/x-api/chat/turn-on-disappearing-messages-in-a-chat-conversation)).
The **Disappearing messages** button shows where it is. XWipe cannot switch it on and never asks
for your X Chat passcode.

## Repeat automatically

Tick **Repeat automatically** and choose every hour, every day or every week. From then on,
**every new tweet you post is erased** without asking, along with the other kinds that were
ticked at that moment.

- It is a scheduled task of your Windows user, named `XWipe-<account number>`. It needs no
  administrator rights, opens no window, and runs while the PC is on and you are logged in.
- Untick the box to remove the task. Do it before deleting `XWipe.exe`. If you move the file,
  open it once from its new place so the task follows.
- If X ends your session, the task removes itself and a notification tells you to sign in again.
- With private messages ticked, every 10 minutes is offered as well. Posts stay hourly. X does not publish
  the limits of these requests, so if it answers "too many requests", XWipe finishes the pass and
  then waits an hour. One hour is the default. On the test server, a pass with nothing new costs
  7 requests.
- Only what is erased is copied to the local archive.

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

Delete those in the X app. They do not make the run fail, so read `not_covered`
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

## Limits

- X caps the profile history it serves at roughly 3200 posts per timeline. Past
  that server-side ceiling, no client can reach further back.
- The window runs on Windows only. `wipe_all.py` and `wipe_dms.py` also run on Linux.
- The window works with the keyboard alone, but screen readers cannot read it: the
  toolkit it is built on (Tk 8.6) gives them nothing.
- Not affiliated with X. You act on an account whose session you hold, and
  deletion on X is permanent.

## Run from source and build

Python 3 with tkinter. The sign-in window needs `websocket-client`; the rest is the standard
library.

    pip install -r requirements-build.txt
    python -m xwipe
    python -m PyInstaller xwipe.spec --noconfirm --clean

The result is `dist/XWipe.exe`. GitHub Actions does the same on every pull request
(`.github/workflows/build.yml`) and prints the SHA-256.

## Tests

- `python tests.py` runs the offline suite (164 checks on Windows, 163 on Linux). No network.
  It needs the packages of `requirements-build.txt` too.
- `e2e_windows.py` runs in GitHub Actions only. It drives the built exe with the keyboard, on
  a fresh Windows, against a fake x.com: sign-in, erase, scheduled task, expired session.
- `ACCOUNT_ENV=<path to .env> python it_readonly.py` runs a live, read-only
  integration test against a real account. The destructive methods are trapped,
  so it cannot remove anything.

## Borrowed work

The sign-in window adapts the browser launch and shutdown of
[gemini-notebook-mcp-cli](https://github.com/jacob-bd/gemini-notebook-mcp-cli) (MIT,
Jacob Ben-David). The exe includes
[websocket-client](https://github.com/websocket-client/websocket-client) (Apache-2.0).

## License

XWipe is proprietary, commercial software. It is not open source and not free to
use. A valid paid license is required. See [LICENSE](LICENSE) for the terms, and
contact the copyright holder for licensing.
