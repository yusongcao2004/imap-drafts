# How this works, and what bit us

## The one command

IMAP (RFC 3501) is the protocol mail clients use to read a mailbox. It also
has `APPEND`:

```
tag APPEND "Drafts" (\Draft) "27-Sep-2026 10:00:00 +0000" {12345}
<12345 bytes of RFC 5322 message>
```

The server stores the bytes as a new message in that folder with those
flags. The owner's client syncs, and the draft is there. That is the entire
mechanism. Nothing is sent; SMTP is a separate protocol on a separate port
that this tool never opens.

## Finding the right folder

Do not assume the folder is called `Drafts`. Use the SPECIAL-USE attributes
from RFC 6154: the server marks the folder with `\Drafts` (and `\Sent`,
`\Trash`) in the `LIST` response regardless of its display name. German
clients create `Entwürfe`, Gmail uses `[Gmail]/Drafts`, some servers nest
under `INBOX.`. The script prefers the attribute and falls back to known
names only if no attribute is present.

Always quote folder names in `SELECT`/`APPEND` (`"Sent Items"`), otherwise
spaces break the command.

## Wire format

- Line endings must be `\r\n`. Python's `EmailMessage.as_bytes()` produces
  `\n` unless you clone the policy with `linesep="\r\n"`. Bare LF is rejected
  by some servers and silently rewritten by others, which then breaks the
  hash verification.
- Set `charset="utf-8"` on `set_content`, and umlauts, ß, CJK all survive.
  Never transliterate `ä` to `ae` in a German application letter.
- Give every message a `Message-ID`. The script derives it from
  `batch_id + slug`, so the same batch built twice yields the same IDs; that
  is what makes re-running `put` skip what is already on the server.
- `Date` must be present and RFC-formatted; some clients hide drafts without
  it.

## Verification

After `APPEND`, `UID SEARCH HEADER Message-ID "<...>"` finds the stored
copy; `UID FETCH n (BODY.PEEK[] FLAGS)` returns the bytes without marking
anything as read. Compare SHA-256 of what came back with what was sent. If a
server rewrites messages on append (rare, but Exchange has done it), the
hash differs and the run stops rather than pretending.

Some servers return an `APPENDUID` response (RFC 4315) with the new UID.
The script does not depend on it because not every server sends it.

## Idempotency and the Sent check

Before writing, the script looks at two folders:

- **Sent**: if the owner already sent a message with this Message-ID, or to
  this recipient with this subject, the item is skipped. The owner may have
  sent from the previous batch; writing it again would create a duplicate
  draft that they might send twice.
- **Drafts**: a byte-identical draft is skipped. A different draft with the
  same Message-ID stops the run, because that means someone edited the draft
  in the client and the tool must not overwrite their work.

Note the limits: if the owner moved a sent message out of Sent, or their
client strips custom headers, the check cannot see it. Say so in the report.

## Locking

Two processes appending to the same account at once produce interleaved,
duplicated results. The script takes an exclusive `flock` per account in the
temp directory. That protects one machine; it does not protect two machines
against each other.

## Providers

| domain | host | notes |
|---|---|---|
| mytum.de, tum.de | mail.tum.de:993 | login with the full address |
| gmail.com | imap.gmail.com:993 | needs an App Password (2-step verification on); IMAP must be enabled in settings |
| outlook.com / hotmail / Microsoft 365 | outlook.office365.com:993 | basic auth is switched off for most tenants; needs OAuth2, which this tool does not implement |
| gmx, web.de, posteo, mailbox.org, icloud | see the preset table in the script | iCloud needs an app-specific password |

Anything else: `--host` and `--port`. If the domain is a university, the
IT help page usually lists the IMAP host under "Mail clients" or
"Thunderbird setup".

## Credentials

The macOS Keychain is the default because it is already there and the
`security` CLI is scriptable:

```bash
security add-generic-password -a "owner@example.org" -s "imap-drafts" -w   # owner types it
security find-generic-password -a "owner@example.org" -s "imap-drafts" -w  # script reads it
security delete-generic-password -a "owner@example.org" -s "imap-drafts"   # when the job is done
```

The last line matters. When the work for a person is finished, delete their
entry and tell them. On Linux, `secret-tool` (libsecret) or `pass` do the
same job through `--password-cmd`.

If a password is ever pasted into a chat or a file, it is compromised:
tell the owner to change it, and do not store the pasted value anywhere.

## Replies

A reply that is not threaded lands as a new conversation, and the
recipient may not connect it to their own message. Threading needs two
headers copied from the original: `In-Reply-To: <original Message-ID>` and
`References: <original References> <original Message-ID>`.

The `To` of a reply is the original's `Reply-To` if present, else `From`,
exactly as the header states. Retyping an address from memory produced a
real bounce once (a chair's office address guessed as `info.sec@...` when the
real one was `office.eisec@...`). The script reads the header; do not
override it by hand.

## Things that are not this tool's job

- Deciding who to write to and what to say. That is the campaign; this
  tool only delivers finished text to Drafts.
- Deleting or moving anything in the mailbox. `scan` is read-only; `put`
  and `reply` only add to Drafts.
- OAuth2 providers. If the account is Microsoft 365 with basic auth
  disabled, this tool cannot log in. Use a provider that allows an app
  password, or hand the .eml files to the owner to import.
