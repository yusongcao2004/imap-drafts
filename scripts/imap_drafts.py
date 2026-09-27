#!/usr/bin/env python3
"""imap-drafts: put pre-written emails into a mailbox's Drafts folder over IMAP.

Nothing here can send mail. There is no SMTP code in this file, and there
never will be. The mailbox owner opens Drafts, reads, and clicks Send.

Subcommands
    folders  <account>                       list folders and SPECIAL-USE flags
    build    --spec batch.json --out DIR     write .eml files locally (offline)
    put      <account> (--spec F | --eml-dir D) [--go]   dry-run, then append
    verify   <account> --eml-dir DIR         byte-compare local .eml vs server
    scan     <account> [--days N] [--json F] read-only inbox triage
    reply    <account> replies.json [--go]   threaded replies into Drafts

Password: never from an argument, file, environment variable or prompt.
Default is the macOS Keychain (service "imap-drafts", account = mailbox
address). Use --password-cmd to plug in another secret store ("pass show x",
"op read ...", "secret-tool lookup ..."). The command's stdout is the password.

Only the Python standard library is used.
"""
import argparse
import email
import fcntl
import hashlib
import imaplib
import json
import os
import re
import shlex
import ssl
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timedelta, timezone
from email import policy
from email.message import EmailMessage
from email.utils import format_datetime, getaddresses, make_msgid, parsedate_to_datetime

VERSION = "1.0.0"
KEYCHAIN_SERVICE = "imap-drafts"
BATCH_HEADER = "X-Imap-Drafts-Batch"
ITEM_HEADER = "X-Imap-Drafts-Item"

# Provider presets, keyed by sender domain. Anything else needs --host.
# Microsoft consumer/365 mailboxes have basic auth switched off; an app
# password or OAuth is required there, which this tool does not implement.
PROVIDERS = {
    "mytum.de": ("mail.tum.de", 993),
    "tum.de": ("mail.tum.de", 993),
    "gmail.com": ("imap.gmail.com", 993),
    "googlemail.com": ("imap.gmail.com", 993),
    "outlook.com": ("outlook.office365.com", 993),
    "hotmail.com": ("outlook.office365.com", 993),
    "live.com": ("outlook.office365.com", 993),
    "gmx.de": ("imap.gmx.net", 993),
    "gmx.net": ("imap.gmx.net", 993),
    "web.de": ("imap.web.de", 993),
    "posteo.de": ("posteo.de", 993),
    "mailbox.org": ("imap.mailbox.org", 993),
    "icloud.com": ("imap.mail.me.com", 993),
}

PLACEHOLDER = re.compile(r"XXX|TODO|TBD\b|PLACEHOLDER|\{\{|\[\[|【|】|<name>|<Name>", re.I)
PHONE = re.compile(r"\+?\d[\d /-]{8,}\d")
UMLAUT = re.compile(r"[äöüßÄÖÜ]")
DU_FORM = re.compile(r"\b(du|dich|dir|dein|deine|deinem|deinen|deiner)\b", re.I)
ADDRESS = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")

AUTO_REPLY = re.compile(
    r"automat|out of office|out-of-office|abwesen|urlaub|vacation|maternity|"
    r"elternzeit|auto[- ]?reply|automatic reply|eingangsbest|has been received", re.I)
BOUNCE = re.compile(
    r"undeliver|delivery (has )?failed|mail delivery|postmaster|returned to sender|"
    r"550 |RESOLVER\.|未送达", re.I)


# --------------------------------------------------------------------------- #
# credentials and connection
# --------------------------------------------------------------------------- #

def keychain_password(account, service=KEYCHAIN_SERVICE):
    """Read from the macOS Keychain. Fail closed; never prompt."""
    try:
        r = subprocess.run(
            ["/usr/bin/security", "find-generic-password", "-a", account,
             "-s", service, "-w"], capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.SubprocessError):
        r = None
    if r and r.returncode == 0 and r.stdout.strip():
        return r.stdout.strip()
    raise SystemExit(
        f"No Keychain entry for {account}. The mailbox owner runs this once, in "
        f"their own terminal, and types the password when asked:\n"
        f'  security add-generic-password -a "{account}" -s "{service}" -w\n'
        f"On other systems pass --password-cmd (e.g. \"pass show mail/{account}\").")


def command_password(cmd):
    r = subprocess.run(shlex.split(cmd), capture_output=True, text=True, timeout=30)
    if r.returncode != 0 or not r.stdout.strip():
        raise SystemExit(f"--password-cmd returned nothing usable (exit {r.returncode}).")
    return r.stdout.strip().splitlines()[0]


def resolve_host(account, host=None, port=None):
    if host:
        return host, int(port or 993)
    domain = account.rsplit("@", 1)[-1].lower()
    if domain in PROVIDERS:
        h, p = PROVIDERS[domain]
        return h, int(port or p)
    raise SystemExit(f"No preset for @{domain}. Pass --host (and --port if not 993).")


def connect(account, args):
    host, port = resolve_host(account, args.host, args.port)
    pw = command_password(args.password_cmd) if args.password_cmd \
        else keychain_password(account, args.service)
    ctx = ssl.create_default_context()
    conn = imaplib.IMAP4_SSL(host, port, ssl_context=ctx)
    try:
        conn.login(account, pw)
    except imaplib.IMAP4.error as exc:
        raise SystemExit(f"Login failed for {account} at {host}:{port}: {exc}")
    del pw
    print(f"connected: {account} @ {host}:{port}")
    return conn


# --------------------------------------------------------------------------- #
# folders
# --------------------------------------------------------------------------- #

def quote(name):
    return '"' + name.replace("\\", "\\\\").replace('"', '\\"') + '"'


def list_folders(conn):
    """Return [(flags, name)] from LIST. Handles quoted and unquoted names."""
    typ, lines = conn.list()
    if typ != "OK":
        raise SystemExit(f"LIST failed: {lines}")
    out = []
    for raw in lines or []:
        line = raw.decode("utf-8", "replace") if isinstance(raw, bytes) else str(raw)
        m = re.match(r'\((?P<flags>[^)]*)\)\s+(?:"[^"]*"|NIL)\s+(?P<name>.+)$', line)
        if not m:
            continue
        name = m.group("name").strip()
        if name.startswith('"') and name.endswith('"'):
            name = name[1:-1].replace('\\"', '"')
        out.append((m.group("flags"), name))
    return out


def find_special(conn, flag, name_fallbacks=()):
    """SPECIAL-USE attribute first (RFC 6154); well-known names as fallback."""
    folders = list_folders(conn)
    for flags, name in folders:
        if flag.lower() in {f.lower() for f in flags.split()}:
            return name
    names = {n for _, n in folders}
    for cand in name_fallbacks:
        if cand in names:
            return cand
    raise SystemExit(f"No folder with {flag}. Folders: {sorted(names)}")


def drafts_folder(conn):
    return find_special(conn, "\\Drafts",
                        ("Drafts", "Entwürfe", "INBOX/Drafts", "INBOX.Drafts", "[Gmail]/Drafts"))


def sent_folder(conn):
    try:
        return find_special(conn, "\\Sent",
                            ("Sent", "Sent Items", "Gesendet", "Gesendete Elemente",
                             "INBOX/Sent", "INBOX.Sent", "[Gmail]/Sent Mail"))
    except SystemExit:
        return None


def select_count(conn, folder, readonly=True):
    typ, data = conn.select(quote(folder), readonly=readonly)
    if typ != "OK":
        raise SystemExit(f"Cannot select {folder}: {data}")
    return int(data[0])


# --------------------------------------------------------------------------- #
# building messages
# --------------------------------------------------------------------------- #

def stable_message_id(batch_id, slug, sender):
    digest = hashlib.sha256(f"{batch_id}|{slug}".encode()).hexdigest()[:24]
    return f"<{digest}@{sender.rsplit('@', 1)[-1]}>"


def build_message(spec, item):
    """One EmailMessage from batch spec + item. Deterministic Message-ID so
    re-running the same batch is idempotent instead of duplicating drafts."""
    sender = spec["sender_email"]
    m = EmailMessage()
    m["From"] = f'{spec.get("sender_name", "").strip()} <{sender}>'.strip()
    m["To"] = item["to"]
    if item.get("cc"):
        m["Cc"] = item["cc"]
    m["Subject"] = item["subject"]
    m["Date"] = format_datetime(datetime.now(timezone.utc))
    m["Message-ID"] = stable_message_id(spec["batch_id"], item["slug"], sender)
    m[BATCH_HEADER] = spec["batch_id"]
    m[ITEM_HEADER] = item["slug"]
    if item.get("in_reply_to"):
        m["In-Reply-To"] = item["in_reply_to"]
        m["References"] = (item.get("references", "") + " " + item["in_reply_to"]).strip()
    m.set_content(item["body"].rstrip() + "\n", charset="utf-8")
    for path in item.get("attachments", ()):
        with open(path, "rb") as fh:
            data = fh.read()
        maintype, subtype = guess_type(path)
        m.add_attachment(data, maintype=maintype, subtype=subtype,
                         filename=os.path.basename(path))
    return m


def guess_type(path):
    ext = os.path.splitext(path)[1].lower()
    return {
        ".pdf": ("application", "pdf"),
        ".png": ("image", "png"),
        ".jpg": ("image", "jpeg"),
        ".jpeg": ("image", "jpeg"),
        ".txt": ("text", "plain"),
        ".zip": ("application", "zip"),
        ".docx": ("application", "vnd.openxmlformats-officedocument.wordprocessingml.document"),
    }.get(ext, ("application", "octet-stream"))


def raw_bytes(msg):
    """Wire format: CRLF line endings. Servers reject or mangle bare LF."""
    return msg.as_bytes(policy=msg.policy.clone(linesep="\r\n"))


def sha(data):
    return hashlib.sha256(data).hexdigest()


def load_json(path):
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)


# --------------------------------------------------------------------------- #
# preflight
# --------------------------------------------------------------------------- #

def preflight_spec(spec):
    """Return a list of problems. Empty list = go. Any problem = nothing written."""
    problems = []
    for key in ("batch_id", "sender_email", "items"):
        if not spec.get(key):
            problems.append(f"spec missing '{key}'")
    if problems:
        return problems
    if not ADDRESS.fullmatch(spec["sender_email"]):
        problems.append(f"sender_email is not an address: {spec['sender_email']!r}")
    lang = spec.get("lang", "")
    slugs, recipients = set(), set()
    for i, it in enumerate(spec["items"]):
        tag = it.get("slug") or f"item#{i}"
        for key in ("slug", "to", "subject", "body"):
            if not it.get(key):
                problems.append(f"{tag}: missing '{key}'")
        if not it.get("slug") or not it.get("to"):
            continue
        if it["slug"] in slugs:
            problems.append(f"{tag}: duplicate slug")
        slugs.add(it["slug"])
        for _, addr in getaddresses([it["to"]]):
            if not ADDRESS.fullmatch(addr):
                problems.append(f"{tag}: bad recipient {addr!r}")
            elif addr.lower() in recipients:
                problems.append(f"{tag}: recipient {addr} already used in this batch")
            recipients.add(addr.lower())
        text = f"{it.get('subject', '')}\n{it.get('body', '')}"
        if PLACEHOLDER.search(text):
            problems.append(f"{tag}: placeholder text left in subject/body")
        if len(it.get("body", "").strip()) < 80:
            problems.append(f"{tag}: body shorter than 80 characters")
        if lang == "de":
            if not UMLAUT.search(it.get("body", "")):
                problems.append(f"{tag}: German body without any umlaut/ß (encoding or wrong language?)")
            if DU_FORM.search(it.get("body", "")):
                problems.append(f"{tag}: informal 'du' form in a German application email")
        if spec.get("forbid_phone") and PHONE.search(it.get("body", "")):
            problems.append(f"{tag}: phone number in body (forbid_phone is set)")
        for path in it.get("attachments", ()):
            if not os.path.isfile(path):
                problems.append(f"{tag}: attachment not found: {path}")
            elif os.path.getsize(path) == 0:
                problems.append(f"{tag}: attachment is empty: {path}")
    return problems


def load_eml_dir(path):
    """[(filename, EmailMessage, raw)] sorted by name."""
    out = []
    for name in sorted(os.listdir(path)):
        if not name.lower().endswith(".eml"):
            continue
        with open(os.path.join(path, name), "rb") as fh:
            raw = fh.read()
        msg = email.message_from_bytes(raw, policy=policy.default)
        out.append((name, msg, raw))
    if not out:
        raise SystemExit(f"No .eml files in {path}")
    return out


def preflight_eml(entries):
    problems, ids, tos = [], set(), set()
    for name, msg, _ in entries:
        if not msg.get("To"):
            problems.append(f"{name}: no To header")
        if not msg.get("Subject"):
            problems.append(f"{name}: no Subject")
        mid = msg.get("Message-ID")
        if not mid:
            problems.append(f"{name}: no Message-ID (cannot verify or dedupe)")
        elif mid in ids:
            problems.append(f"{name}: duplicate Message-ID")
        ids.add(mid)
        for _, addr in getaddresses([msg.get("To", "")]):
            if addr.lower() in tos:
                problems.append(f"{name}: recipient {addr} already used in this batch")
            tos.add(addr.lower())
        body = msg.get_body(preferencelist=("plain",))
        text = body.get_content() if body else ""
        if PLACEHOLDER.search(f"{msg.get('Subject', '')}\n{text}"):
            problems.append(f"{name}: placeholder text left in message")
    return problems


# --------------------------------------------------------------------------- #
# server-side helpers
# --------------------------------------------------------------------------- #

def uids_for_header(conn, folder, header, value):
    conn.select(quote(folder), readonly=True)
    typ, data = conn.uid("SEARCH", None, f'HEADER {header} "{value}"')
    return data[0].split() if typ == "OK" and data and data[0] else []


def fetch_raw(conn, uid):
    typ, data = conn.uid("FETCH", uid, "(BODY.PEEK[] FLAGS)")
    if typ != "OK":
        return b"", ""
    raw = b"".join(p[1] for p in data if isinstance(p, tuple))
    flags = " ".join(p[0].decode("utf-8", "replace") if isinstance(p[0], bytes) else str(p[0])
                     for p in data if isinstance(p, tuple))
    return raw, flags


def already_sent(conn, sent, msg):
    """True if a message with this Message-ID or (To, Subject) sits in Sent."""
    if not sent:
        return False
    mid = msg.get("Message-ID")
    if mid and uids_for_header(conn, sent, "Message-ID", mid):
        return True
    conn.select(quote(sent), readonly=True)
    subj = str(msg.get("Subject", "")).replace('"', '\\"')
    for _, addr in getaddresses([msg.get("To", "")]):
        typ, data = conn.uid("SEARCH", None, f'TO "{addr}" SUBJECT "{subj}"')
        if typ == "OK" and data and data[0]:
            return True
    return False


def account_lock(account):
    root = os.path.join(tempfile.gettempdir(), "imap-drafts-locks")
    os.makedirs(root, exist_ok=True)
    fh = open(os.path.join(root, re.sub(r"[^\w.@-]", "_", account) + ".lock"), "w")
    try:
        fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        raise SystemExit(f"Another imap-drafts process is working on {account}. Wait for it.")
    return fh


# --------------------------------------------------------------------------- #
# subcommands
# --------------------------------------------------------------------------- #

def cmd_folders(args):
    conn = connect(args.account, args)
    try:
        for flags, name in list_folders(conn):
            print(f"  {name:40s} {flags}")
        print("drafts ->", drafts_folder(conn))
        print("sent   ->", sent_folder(conn) or "(none found)")
    finally:
        conn.logout()


def cmd_build(args):
    spec = load_json(args.spec)
    problems = preflight_spec(spec)
    if problems:
        print("Preflight failed; nothing written:")
        for p in problems:
            print("  -", p)
        sys.exit(1)
    if os.path.exists(args.out) and os.listdir(args.out):
        raise SystemExit(f"{args.out} exists and is not empty; use a fresh directory.")
    os.makedirs(args.out, exist_ok=True)
    manifest = []
    for it in spec["items"]:
        msg = build_message(spec, it)
        raw = raw_bytes(msg)
        fn = os.path.join(args.out, f"{it['slug']}.eml")
        with open(fn, "wb") as fh:
            fh.write(raw)
        manifest.append({"slug": it["slug"], "file": os.path.basename(fn),
                         "to": msg["To"], "subject": msg["Subject"],
                         "message_id": msg["Message-ID"], "sha256": sha(raw),
                         "attachments": [p.get_filename() for p in msg.iter_attachments()]})
    with open(os.path.join(args.out, "manifest.json"), "w", encoding="utf-8") as fh:
        json.dump({"batch_id": spec["batch_id"], "sender": spec["sender_email"],
                   "built": datetime.now(timezone.utc).isoformat(), "items": manifest},
                  fh, ensure_ascii=False, indent=1)
    print(f"built {len(manifest)} .eml files in {args.out} (plus manifest.json)")


def collect_batch(args):
    """-> [(label, msg, raw)] from --spec or --eml-dir, after preflight."""
    if args.spec:
        spec = load_json(args.spec)
        problems = preflight_spec(spec)
        entries = []
        if not problems:
            for it in spec["items"]:
                msg = build_message(spec, it)
                entries.append((it["slug"], msg, raw_bytes(msg)))
    else:
        entries = load_eml_dir(args.eml_dir)
        problems = preflight_eml(entries)
    if problems:
        print("Preflight failed; nothing will be written:")
        for p in problems:
            print("  -", p)
        sys.exit(1)
    return entries


def print_plan(entries):
    for label, msg, raw in entries:
        att = [p.get_filename() for p in msg.iter_attachments()]
        print(f"  {label:24s} -> {msg['To']}")
        print(f"  {'':24s}    {str(msg['Subject'])[:70]}")
        print(f"  {'':24s}    {len(raw):,} bytes, attachments: {att or 'none'}")


def cmd_put(args):
    entries = collect_batch(args)
    print(f"batch: {len(entries)} message(s)\n")
    print_plan(entries)
    lock = account_lock(args.account)
    conn = connect(args.account, args)
    try:
        drafts = drafts_folder(conn)
        sent = sent_folder(conn)
        before = select_count(conn, drafts)
        print(f"\nDrafts folder '{drafts}': {before} message(s) now")

        skip, todo = [], []
        for label, msg, raw in entries:
            if already_sent(conn, sent, msg):
                skip.append((label, "already in Sent - the owner sent this one"))
                continue
            mid = msg.get("Message-ID")
            existing = uids_for_header(conn, drafts, "Message-ID", mid) if mid else []
            if existing:
                got, _ = fetch_raw(conn, existing[-1])
                if sha(got) == sha(raw):
                    skip.append((label, "identical draft already on server"))
                else:
                    skip.append((label, "a DIFFERENT draft with this Message-ID exists; "
                                        "delete it in the mail client first"))
                continue
            todo.append((label, msg, raw))
        for label, why in skip:
            print(f"  skip {label}: {why}")
        if not todo:
            print("nothing to append.")
            return
        if not args.go:
            print(f"\nDRY RUN: {len(todo)} would be appended. Re-run with --go to write.")
            return

        ok = 0
        for label, msg, raw in todo:
            typ, _ = conn.append(quote(drafts), r"(\Draft)",
                                 imaplib.Time2Internaldate(time.time()), raw)
            if typ != "OK":
                raise SystemExit(f"APPEND failed at {label}; {ok} written before that.")
            uids = uids_for_header(conn, drafts, "Message-ID", msg["Message-ID"])
            got, flags = fetch_raw(conn, uids[-1]) if uids else (b"", "")
            same = sha(got) == sha(raw)
            has_flag = "\\Draft" in flags
            print(f"  wrote {label}: verified={'yes' if same else 'NO'} "
                  f"draft-flag={'yes' if has_flag else 'unknown'}")
            if not same:
                raise SystemExit("Server copy differs from local copy. Stopping; "
                                 "check the mailbox before retrying.")
            ok += 1
        after = select_count(conn, drafts)
        print(f"\nappended {ok}, all verified. Drafts: {before} -> {after}.")
        print("The mailbox owner reviews them in Drafts and sends. This tool cannot send.")
    finally:
        conn.logout()
        lock.close()


def cmd_verify(args):
    entries = load_eml_dir(args.eml_dir)
    conn = connect(args.account, args)
    try:
        drafts = drafts_folder(conn)
        good = 0
        for name, msg, raw in entries:
            mid = msg.get("Message-ID")
            uids = uids_for_header(conn, drafts, "Message-ID", mid) if mid else []
            if not uids:
                print(f"  MISSING  {name}")
                continue
            got, flags = fetch_raw(conn, uids[-1])
            same = sha(got) == sha(raw)
            good += same
            print(f"  {'OK      ' if same else 'DIFFERS '} {name}  ({flags.strip()})")
        print(f"{good}/{len(entries)} byte-identical on server")
        sys.exit(0 if good == len(entries) else 1)
    finally:
        conn.logout()


def strip_quoted(text, limit=1500):
    out = []
    for line in text.splitlines():
        s = line.strip()
        if s.startswith((">", "____", "-----")):
            break
        if re.match(r"^(On .+wrote:|Am .+schrieb|发件人[:：]|Von: |From: )", s) and out:
            break
        out.append(line)
    return re.sub(r"\n{3,}", "\n\n", "\n".join(out)).strip()[:limit]


def body_text(msg):
    b = msg.get_body(preferencelist=("plain", "html"))
    if b is None:
        return ""
    try:
        t = b.get_content()
    except Exception:
        return ""
    if b.get_content_type() == "text/html":
        t = re.sub(r"(?is)<(script|style)[^>]*>.*?</\1>", " ", t)
        t = re.sub(r"<[^>]+>", " ", t)
    return strip_quoted(t.replace("&nbsp;", " "))


def classify(subject, body, from_addr):
    blob = f"{subject} {from_addr} {body[:400]}"
    if BOUNCE.search(blob):
        return "bounce"
    if AUTO_REPLY.search(f"{subject} {body[:300]}"):
        return "auto"
    return "human"


def reply_meta(msg):
    """Everything a threaded reply needs. 'to' is taken from Reply-To, else
    From, exactly as printed. Never retype an address by hand."""
    frm = str(msg.get("From", ""))
    source = str(msg.get("Reply-To", "") or "") or frm
    addrs = ADDRESS.findall(source)
    return {
        "from_display": frm.strip(),
        "to": addrs[-1].lower() if addrs else "",
        "subject": str(msg.get("Subject", "")).strip(),
        "message_id": str(msg.get("Message-ID", "")).strip(),
        "references": str(msg.get("References", "")).strip(),
    }


def scan_inbox(conn, days, folder="INBOX", limit=300):
    select_count(conn, folder)
    typ, data = conn.uid("SEARCH", None, "ALL")
    uids = data[0].split() if data and data[0] else []
    cutoff = datetime.now(timezone.utc) - timedelta(days=days)
    rows = []
    for uid in uids[-limit:]:
        raw, _ = fetch_raw(conn, uid)
        if not raw:
            continue
        msg = email.message_from_bytes(raw, policy=policy.default)
        try:
            when = parsedate_to_datetime(msg["Date"])
            if when.tzinfo is None:
                when = when.replace(tzinfo=timezone.utc)
        except Exception:
            continue
        if when < cutoff:
            continue
        meta = reply_meta(msg)
        body = body_text(msg)
        rows.append({**meta, "uid": uid.decode(), "date": when.isoformat(),
                     "tier": classify(meta["subject"], body, meta["to"]), "body": body})
    rows.sort(key=lambda r: r["date"])
    return rows


def cmd_scan(args):
    conn = connect(args.account, args)
    try:
        rows = scan_inbox(conn, args.days)
    finally:
        conn.logout()
    order = {"human": 0, "bounce": 1, "auto": 2}
    counts = {}
    for r in rows:
        counts[r["tier"]] = counts.get(r["tier"], 0) + 1
    print(f"INBOX, last {args.days} days: {len(rows)} message(s) {counts}\n")
    for r in sorted(rows, key=lambda r: (order[r["tier"]], r["date"])):
        mark = {"human": "[human]", "bounce": "[bounce]", "auto": "[auto]"}[r["tier"]]
        print(f"{mark:9s} {r['date'][:16]}  {r['from_display'][:60]}")
        if r["tier"] == "human":
            print(f"          {r['subject'][:76]}")
            print(f"          {r['body'][:240]}")
        print()
    if args.json:
        with open(args.json, "w", encoding="utf-8") as fh:
            json.dump(rows, fh, ensure_ascii=False, indent=1)
        print("->", args.json)


def cmd_reply(args):
    spec = load_json(args.replies)
    for key in ("batch_id", "sender_email", "items"):
        if not spec.get(key):
            raise SystemExit(f"replies file missing '{key}'")
    conn = connect(args.account, args)
    try:
        rows = scan_inbox(conn, args.days)
        items, problems = [], []
        for it in spec["items"]:
            key = it.get("match_from", "").lower()
            hits = [r for r in rows if key and (key in r["from_display"].lower()
                                                or key in r["to"].lower())]
            if not hits:
                problems.append(f"{it.get('slug')}: no message in the last {args.days} days "
                                f"matching match_from={it.get('match_from')!r}")
                continue
            orig = hits[-1]
            if not orig["message_id"]:
                problems.append(f"{it.get('slug')}: original has no Message-ID; cannot thread")
                continue
            subj = orig["subject"]
            if not re.match(r"^\s*(AW|Re|RE|Antw):", subj):
                subj = ("AW: " if spec.get("lang") == "de" else "Re: ") + subj
            items.append({**it, "to": orig["to"], "subject": subj,
                          "in_reply_to": orig["message_id"], "references": orig["references"]})
        spec = {**spec, "items": items}
        problems += preflight_spec(spec) if items else []
        if problems:
            print("Preflight failed; nothing written:")
            for p in problems:
                print("  -", p)
            sys.exit(1)
        entries = []
        for it in items:
            msg = build_message(spec, it)
            entries.append((it["slug"], msg, raw_bytes(msg)))
        print_plan(entries)
        if not args.go:
            print(f"\nDRY RUN: {len(entries)} reply draft(s) would be written. Add --go.")
            return
        drafts = drafts_folder(conn)
        before = select_count(conn, drafts)
        for label, msg, raw in entries:
            typ, _ = conn.append(quote(drafts), r"(\Draft)",
                                 imaplib.Time2Internaldate(time.time()), raw)
            if typ != "OK":
                raise SystemExit(f"APPEND failed at {label}")
            uids = uids_for_header(conn, drafts, "Message-ID", msg["Message-ID"])
            got, _ = fetch_raw(conn, uids[-1]) if uids else (b"", "")
            print(f"  wrote {label}: verified={'yes' if sha(got) == sha(raw) else 'NO'}")
        print(f"Drafts: {before} -> {select_count(conn, drafts)}. The owner sends.")
    finally:
        conn.logout()


# --------------------------------------------------------------------------- #

def main(argv=None):
    ap = argparse.ArgumentParser(prog="imap_drafts", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--version", action="version", version=VERSION)
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("account", help="mailbox address, also the login name")
    common.add_argument("--host", help="IMAP host (needed if the domain has no preset)")
    common.add_argument("--port", type=int)
    common.add_argument("--service", default=KEYCHAIN_SERVICE,
                        help=f"Keychain service name (default {KEYCHAIN_SERVICE})")
    common.add_argument("--password-cmd",
                        help="shell command whose stdout is the password (pass/op/secret-tool)")
    sub = ap.add_subparsers(dest="cmd", required=True)

    sub.add_parser("folders", parents=[common], help="list folders and detected Drafts/Sent")

    b = sub.add_parser("build", help="write .eml files from a JSON spec (offline)")
    b.add_argument("--spec", required=True)
    b.add_argument("--out", required=True)

    p = sub.add_parser("put", parents=[common], help="append a batch to Drafts")
    g = p.add_mutually_exclusive_group(required=True)
    g.add_argument("--spec")
    g.add_argument("--eml-dir")
    p.add_argument("--go", action="store_true", help="actually write (default is dry run)")

    v = sub.add_parser("verify", parents=[common], help="compare local .eml files with server")
    v.add_argument("--eml-dir", required=True)

    s = sub.add_parser("scan", parents=[common], help="read-only inbox triage")
    s.add_argument("--days", type=int, default=7)
    s.add_argument("--json")

    r = sub.add_parser("reply", parents=[common], help="threaded reply drafts")
    r.add_argument("replies")
    r.add_argument("--days", type=int, default=14)
    r.add_argument("--go", action="store_true")

    args = ap.parse_args(argv)
    {"folders": cmd_folders, "build": cmd_build, "put": cmd_put,
     "verify": cmd_verify, "scan": cmd_scan, "reply": cmd_reply}[args.cmd](args)


if __name__ == "__main__":
    main()
