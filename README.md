# imap-drafts

English · [简体中文](README.zh-CN.md) · [Deutsch](README.de.md)

Write emails as data, drop them into someone's Drafts folder over IMAP, and
let that person read and send them from their own mail client.

I built this for a concrete job: helping students send a few dozen tailored
internship applications from their own university mailbox. The students
wanted the letters written for them, but the emails had to go out from their
own address, and I did not want to hold anyone's password in a chat window
or click Send on someone else's behalf. IMAP `APPEND` solves all three: the
messages are stored straight into Drafts, the mailbox owner reviews them,
and only they can send.

It is also packaged as a Claude Code skill (`SKILL.md`) so an agent can run
the same workflow without being taught it again each time.

## What it does

- builds `.eml` files from a JSON batch (recipient, subject, body, attachments)
- runs a preflight over the batch: leftover placeholders, empty bodies,
  duplicate recipients, missing attachments, and for German mail the
  presence of umlauts and the absence of the informal `du`
- dry-runs by default; `--go` writes
- appends to the Drafts folder with the `\Draft` flag, detected through
  SPECIAL-USE attributes rather than a guessed folder name
- fetches every message back and compares SHA-256 with what was sent
- skips anything already in Sent or already identical in Drafts, so
  re-running a batch is safe
- read-only inbox triage (human / bounce / auto-reply)
- threaded reply drafts that take `To` from the original `Reply-To`/`From`
  and carry `In-Reply-To`/`References`

What it deliberately cannot do: send. There is no SMTP code in the tool and
the test suite checks that this stays true.

## Install

Python 3.9 or newer, standard library only.

```bash
git clone https://github.com/yusongcao2004/imap-drafts.git
cd imap-drafts
python3 -m unittest discover -s tests
```

To use it as a Claude Code skill, copy or symlink the directory into
`~/.claude/skills/imap-drafts`.

## Use

The mailbox owner stores the password once, in their own terminal:

```bash
security add-generic-password -a "owner@example.org" -s "imap-drafts" -w
```

Then:

```bash
# see folders and what was detected as Drafts / Sent
python3 scripts/imap_drafts.py folders owner@example.org

# build .eml files locally and read them
python3 scripts/imap_drafts.py build --spec examples/batch.json --out eml_demo

# dry run, then write
python3 scripts/imap_drafts.py put owner@example.org --eml-dir eml_demo
python3 scripts/imap_drafts.py put owner@example.org --eml-dir eml_demo --go

# later
python3 scripts/imap_drafts.py verify owner@example.org --eml-dir eml_demo
python3 scripts/imap_drafts.py scan   owner@example.org --days 7
python3 scripts/imap_drafts.py reply  owner@example.org examples/replies.json --go
```

Domains with a preset: TUM, Gmail, GMX, web.de, Posteo, mailbox.org,
iCloud. Anything else takes `--host`. Microsoft 365 accounts with basic
authentication disabled will not log in; that needs OAuth2, which this tool
does not implement.

Not on macOS? `--password-cmd "pass show mail/owner@example.org"` (or
`secret-tool`, or `op read`) replaces the Keychain.

## The batch file

```json
{
  "batch_id": "praktikum-2026-10",
  "sender_name": "Erika Mustermann",
  "sender_email": "erika.mustermann@mytum.de",
  "lang": "de",
  "items": [
    {
      "slug": "01_lehrstuhl",
      "to": "sekretariat@example-lehrstuhl.de",
      "subject": "Bewerbung um eine Ingenieurpraxis ab März 2027",
      "body": "Sehr geehrte Damen und Herren,\n\n...",
      "attachments": ["Lebenslauf.pdf"]
    }
  ]
}
```

`batch_id` plus `slug` determine the `Message-ID`, which is why the same
batch can be run twice without producing duplicates.

## Notes for anyone adapting this

`references/protocol.md` has the details: why CRLF matters, how SPECIAL-USE
folder detection works, what the Sent check can and cannot see, provider
quirks. `references/prompt.md` is a self-contained brief you can hand to
another agent or a colleague who has never touched IMAP.

Two habits worth keeping even if you rewrite everything: never build an
email address from a name pattern, and delete the Keychain entry when the
work for that person is done.

## License

MIT.
