---
name: imap-drafts
description: >-
  Put pre-written emails into a person's mailbox Drafts folder over IMAP, so
  they can review and send them from their own mail client. Use this whenever
  the task is "prepare N emails for someone to send" (application campaigns,
  cold outreach, batch replies, follow-ups) and the person must keep control of
  the Send button. Covers building .eml files from a JSON spec, preflight
  checks, dry-run, idempotent IMAP APPEND with the Draft flag, byte-level
  verification against the server, Sent-folder dedupe, read-only inbox triage,
  and threaded reply drafts. Password comes from the macOS Keychain or a
  secret-store command, never from the chat. There is no SMTP anywhere in it.
---

# imap-drafts

Write emails as data, store them in the owner's Drafts, let the owner send.

The whole trick is one IMAP command: `APPEND`. A mail server exposes IMAP so
clients can read mail; `APPEND` is the part of the protocol that stores a
complete message into a folder. Store into the Drafts folder with the `\Draft`
flag and the message appears in the owner's mail client as if they had typed
it and clicked Save. Sending is a different protocol (SMTP) that this skill
does not touch.

## Rules that do not bend

1. **Never send.** No SMTP, no "send" API, no automation of the mail client.
   The test suite checks that `smtplib` never appears in the script.
2. **Never see the password.** The owner stores it once in the macOS Keychain
   from their own terminal. The script reads it from there. Do not accept a
   password pasted in chat; if one appears, tell the owner to change it.
3. **Never invent an address.** Recipients come from a list the owner gave
   you, or from the `Reply-To`/`From` header of a message you are answering.
   Pattern-guessing `firstname.lastname@` is how bounces and embarrassment
   happen.
4. **Dry-run first, then `--go`.** The dry run prints exactly what would be
   written. Show it to the owner before writing.
5. **Verify after writing.** Every appended message is fetched back and
   SHA-256-compared. A mismatch stops the batch.

## Workflow

### 0. One-time: the owner stores the password

They run this in their own terminal and type the password when prompted:

```bash
security add-generic-password -a "owner@example.org" -s "imap-drafts" -w
```

Not on macOS? Any command that prints the password works:
`--password-cmd "pass show mail/owner@example.org"`.

### 1. Check the connection and folder names

```bash
python3 scripts/imap_drafts.py folders owner@example.org
```

Prints every folder with its SPECIAL-USE flags and which ones were detected
as Drafts and Sent. Domains without a preset need `--host imap.example.org`.

### 2. Write the batch as JSON

See `examples/batch.json`. One object per email: `slug` (unique file-safe
id), `to`, `subject`, `body`, optional `cc` and `attachments`. Top level:
`batch_id`, `sender_name`, `sender_email`, optional `lang` (`de` switches on
German checks: umlauts present, no informal `du`), optional `forbid_phone`.

Write the body as plain text with real line breaks. Umlauts and ß go in
directly; the script encodes them.

### 3. Build locally and read them

```bash
python3 scripts/imap_drafts.py build --spec batch.json --out eml_2026-10-01
```

Writes one `.eml` per item plus `manifest.json`. Open a couple in a mail
client or `cat` them. This step needs no network and no password, so do it
even when the owner is not around.

### 4. Dry run, show the owner, then write

```bash
python3 scripts/imap_drafts.py put owner@example.org --eml-dir eml_2026-10-01
python3 scripts/imap_drafts.py put owner@example.org --eml-dir eml_2026-10-01 --go
```

(`--spec batch.json` works in place of `--eml-dir` if you skipped step 3.)

What `put` does before writing anything:

- runs preflight (placeholders, empty bodies, duplicate recipients, missing
  attachments, language checks) and refuses the whole batch on any problem
- looks in Sent: if the owner already sent this Message-ID or the same
  recipient + subject, that item is skipped
- looks in Drafts: an identical draft is skipped (re-running is safe); a
  different draft with the same Message-ID stops with a message
- takes a per-account lock so two runs cannot interleave

Then it appends, fetches each message back, compares hashes, and prints the
Drafts count before and after.

### 5. Later: verify, scan, reply

```bash
python3 scripts/imap_drafts.py verify owner@example.org --eml-dir eml_2026-10-01
python3 scripts/imap_drafts.py scan   owner@example.org --days 7 --json scan.json
python3 scripts/imap_drafts.py reply  owner@example.org replies.json --go
```

`scan` is read-only and sorts the inbox into human / bounce / auto so the
replies that need a person are at the top. `reply` takes `match_from`
(a substring of the original sender), finds the newest matching message,
threads the reply with `In-Reply-To`/`References`, prefixes the subject with
`AW:` or `Re:`, and sets `To` from the original `Reply-To`/`From`.

## What to report back

After a dry run: the table of recipient / subject / attachments. After
`--go`: how many were appended, how many verified, Drafts count before and
after, and a reminder that the drafts are now the owner's to read and send.

## Files

```
SKILL.md                 this file
README.md                the same story for people, not agents
scripts/imap_drafts.py   the tool (stdlib only, one file)
references/protocol.md   how APPEND works, provider notes, everything that bit us
references/prompt.md     a self-contained brief to hand another agent
examples/batch.json      a two-item batch
examples/replies.json    a reply batch
tests/                   offline tests with a fake IMAP server
```

Run the tests with `python3 -m unittest discover -s tests`.
