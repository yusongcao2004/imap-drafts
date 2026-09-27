# Brief for an agent that has never done this

Copy everything below the line into the other agent's context. It is
self-contained; the agent does not need this repository, though using
`scripts/imap_drafts.py` is easier than rewriting it.

---

You are going to place pre-written emails into a person's mailbox **Drafts**
folder over IMAP, with no GUI automation. They will open Drafts, read, and
click Send themselves. Read all of this before writing code.

## The mechanism in one paragraph

IMAP is the protocol mail clients use to read a mailbox. It has an `APPEND`
command that stores a complete message into any folder. Name the Drafts
folder, set the `\Draft` flag, and the message appears in the owner's client
as if they had typed it and saved it. Nothing is sent: sending is SMTP, a
different protocol, and you will never open an SMTP connection.

## Rules

1. **No SMTP, ever.** Do not import `smtplib`; do not call any send API.
2. **No plaintext password.** Not as an argument, file, env var, or chat
   message. The owner stores it once in the macOS Keychain from their own
   terminal:
   ```bash
   security add-generic-password -a "<email>" -s "imap-drafts" -w
   ```
   You read it with
   `security find-generic-password -a "<email>" -s "imap-drafts" -w`.
   If that fails, stop and ask the owner to run the first command. Do not
   fall back to asking for the password.
3. **Never invent an address.** Recipients come from the owner's list or
   from the `Reply-To`/`From` header of a message you are answering.
4. **Dry-run first.** Print recipient, subject, attachments, byte size for
   every message. Write only after the owner says go.
5. **Verify after writing.** Fetch each message back and compare SHA-256.
   Stop the batch on the first mismatch.

## Minimal working code (stdlib only)

```python
import imaplib, ssl, time, hashlib, subprocess, re
from email.message import EmailMessage
from email.utils import format_datetime, make_msgid
from datetime import datetime, timezone

def keychain_password(account, service="imap-drafts"):
    r = subprocess.run(["security", "find-generic-password", "-a", account,
                        "-s", service, "-w"], capture_output=True, text=True)
    if r.returncode != 0:
        raise SystemExit(f'No Keychain entry. Owner runs: security add-generic-password '
                         f'-a "{account}" -s "{service}" -w')
    return r.stdout.strip()

def connect(account, host, port=993):
    conn = imaplib.IMAP4_SSL(host, port, ssl_context=ssl.create_default_context())
    conn.login(account, keychain_password(account))
    return conn

def quote(name):
    return '"' + name.replace('"', '\\"') + '"'

def find_drafts(conn):
    typ, lines = conn.list()
    for raw in lines:
        line = raw.decode() if isinstance(raw, bytes) else raw
        if "\\Drafts" in line:                      # RFC 6154 SPECIAL-USE
            return line.rsplit(" ", 1)[-1].strip('"')
    for cand in ("Drafts", "Entwürfe", "INBOX/Drafts", "[Gmail]/Drafts"):
        if conn.select(quote(cand), readonly=True)[0] == "OK":
            return cand
    raise SystemExit("Drafts folder not found; print conn.list() and ask.")

def build(sender_name, sender_email, to, subject, body, attachments=()):
    m = EmailMessage()
    m["From"] = f"{sender_name} <{sender_email}>"
    m["To"] = to
    m["Subject"] = subject
    m["Date"] = format_datetime(datetime.now(timezone.utc))
    m["Message-ID"] = make_msgid(domain=sender_email.split("@")[1])
    m.set_content(body.rstrip() + "\n", charset="utf-8")
    for path in attachments:
        with open(path, "rb") as fh:
            m.add_attachment(fh.read(), maintype="application", subtype="pdf",
                             filename=path.rsplit("/", 1)[-1])
    return m

def raw_bytes(m):
    return m.as_bytes(policy=m.policy.clone(linesep="\r\n"))   # CRLF is mandatory

def count(conn, folder):
    return int(conn.select(quote(folder), readonly=True)[1][0])

def put(account, host, messages, go=False):
    conn = connect(account, host)
    try:
        drafts = find_drafts(conn)
        before = count(conn, drafts)
        print(f"Drafts '{drafts}': {before} messages")
        for m in messages:
            att = [p.get_filename() for p in m.iter_attachments()]
            print(f"  -> {m['To']} | {m['Subject'][:60]} | {att or 'no attachments'}")
        if not go:
            print("DRY RUN, nothing written. Call again with go=True after the owner confirms.")
            return
        for m in messages:
            raw = raw_bytes(m)
            typ, _ = conn.append(quote(drafts), r"(\Draft)",
                                 imaplib.Time2Internaldate(time.time()), raw)
            if typ != "OK":
                raise SystemExit(f"APPEND failed for {m['To']}")
            conn.select(quote(drafts), readonly=True)
            typ, data = conn.uid("SEARCH", None, f'HEADER Message-ID "{m["Message-ID"]}"')
            uid = data[0].split()[-1]
            typ, fetched = conn.uid("FETCH", uid, "(BODY.PEEK[])")
            got = b"".join(p[1] for p in fetched if isinstance(p, tuple))
            if hashlib.sha256(got).digest() != hashlib.sha256(raw).digest():
                raise SystemExit("Server copy differs from local copy. Stop and report.")
            print(f"  wrote and verified {m['To']}")
        print(f"Drafts now {count(conn, drafts)} (was {before}). Owner sends.")
    finally:
        conn.logout()
```

Hosts: TUM `mail.tum.de`, Gmail `imap.gmail.com` (App Password), GMX
`imap.gmx.net`. Microsoft 365 usually needs OAuth2 and will not work with a
password; say so instead of trying workarounds.

## Traps

- Bare `\n` line endings get rejected or rewritten. Always CRLF.
- Quote folder names; `Sent Items` has a space.
- Never retry an APPEND blindly after an error: you get duplicates. Check
  Drafts first.
- Look in Sent before writing: if the owner already sent that message, do
  not create a second draft.
- Replies must copy `In-Reply-To` and `References` from the original and
  use the original `Reply-To`/`From` as `To`.
- One process per mailbox at a time.
- When the job is done, delete the Keychain entry
  (`security delete-generic-password -a "<email>" -s "imap-drafts"`) and
  tell the owner.

## What to report

Dry-run table, then after writing: appended count, verified count, Drafts
before/after, and the sentence "these are in your Drafts; only you can send".
