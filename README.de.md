# imap-drafts

[English](README.md) · [简体中文](README.zh-CN.md) · Deutsch

E-Mails als Daten schreiben, sie per IMAP in den Entwürfe-Ordner einer Person legen und diese Person sie in ihrem eigenen Mailprogramm lesen und abschicken lassen.

Ich habe das für eine konkrete Aufgabe gebaut: Studierenden dabei zu helfen, ein paar Dutzend zugeschnittene Praktikumsbewerbungen aus ihrem eigenen Uni-Postfach zu verschicken. Die Studierenden wollten, dass die Anschreiben für sie geschrieben werden, aber die E-Mails mussten von ihrer eigenen Adresse rausgehen, und ich wollte weder jemandes Passwort in einem Chatfenster halten noch für jemand anderen auf Senden klicken. IMAP `APPEND` löst alle drei Punkte: Die Nachrichten landen direkt in den Entwürfen, die Inhaberin oder der Inhaber des Postfachs prüft sie, und nur sie selbst können senden.

Es ist außerdem als Claude Code Skill (`SKILL.md`) verpackt, damit ein Agent denselben Workflow ausführen kann, ohne ihn jedes Mal neu beigebracht zu bekommen.

## Was es macht

- erzeugt `.eml`-Dateien aus einem JSON-Batch (Empfänger, Betreff, Text, Anhänge)
- führt einen Preflight über den Batch aus: übrig gebliebene Platzhalter, leere Texte, doppelte Empfänger, fehlende Anhänge und bei deutschen Mails das Vorhandensein von Umlauten und das Fehlen des informellen `du`
- macht standardmäßig einen Dry Run; `--go` schreibt
- hängt an den Entwürfe-Ordner mit dem Flag `\Draft` an, erkannt über SPECIAL-USE-Attribute statt über einen geratenen Ordnernamen
- holt jede Nachricht zurück und vergleicht den SHA-256 mit dem, was gesendet wurde
- überspringt alles, was schon in Gesendet liegt oder identisch schon in den Entwürfen ist, sodass ein Batch gefahrlos erneut ausgeführt werden kann
- schreibgeschützte Sichtung des Posteingangs (Mensch / Bounce / automatische Antwort)
- Antwortentwürfe im Thread, die `To` aus dem ursprünglichen `Reply-To`/`From` übernehmen und `In-Reply-To`/`References` mitführen

Was es bewusst nicht kann: senden. Im Tool gibt es keinen SMTP-Code, und die Testsuite prüft, dass das so bleibt.

## Installation

Python 3.9 oder neuer, nur Standardbibliothek.

```bash
git clone https://github.com/yusongcao2004/imap-drafts.git
cd imap-drafts
python3 -m unittest discover -s tests
```

Um es als Claude Code Skill zu nutzen, das Verzeichnis nach `~/.claude/skills/imap-drafts` kopieren oder dorthin symlinken.

## Verwendung

Die Inhaberin oder der Inhaber des Postfachs speichert das Passwort einmal im eigenen Terminal:

```bash
security add-generic-password -a "owner@example.org" -s "imap-drafts" -w
```

Dann:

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

Domains mit Voreinstellung: TUM, Gmail, GMX, web.de, Posteo, mailbox.org, iCloud. Alles andere braucht `--host`. Microsoft-365-Konten mit deaktivierter Basic Authentication können sich nicht anmelden; dafür wäre OAuth2 nötig, das dieses Tool nicht implementiert.

Nicht auf macOS? `--password-cmd "pass show mail/owner@example.org"` (oder `secret-tool`, oder `op read`) ersetzt den Schlüsselbund (Keychain).

## Die Batch-Datei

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

`batch_id` zusammen mit `slug` bestimmt die `Message-ID`, deshalb kann derselbe Batch zweimal ausgeführt werden, ohne Duplikate zu erzeugen.

## Hinweise für alle, die das anpassen wollen

`references/protocol.md` enthält die Details: warum CRLF wichtig ist, wie die SPECIAL-USE-Ordnererkennung funktioniert, was die Prüfung von Gesendet sehen kann und was nicht, Eigenheiten der Anbieter. `references/prompt.md` ist ein in sich geschlossenes Briefing, das sich an einen anderen Agent oder an eine Kollegin oder einen Kollegen weitergeben lässt, die nie mit IMAP gearbeitet haben.

Zwei Gewohnheiten, die es wert sind, beibehalten zu werden, auch wenn man alles neu schreibt: nie eine E-Mail-Adresse aus einem Namensmuster zusammenbauen, und den Keychain-Eintrag löschen, wenn die Arbeit für die jeweilige Person erledigt ist.

## License

MIT.
