"""Offline tests. No network, no Keychain. A small fake IMAP server object
stands in for imaplib so the append/verify/dedupe logic is exercised end to end.

Run:  python3 -m unittest discover -s tests -v
"""
import email
import io
import json
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from email import policy
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "scripts"))
import imap_drafts as M  # noqa: E402


def load_spec(path):
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)


def spec_with(items, **extra):
    base = {"batch_id": "test-batch", "sender_name": "Test Sender",
            "sender_email": "sender@mytum.de", "lang": "de", "items": items}
    base.update(extra)
    return base


def good_item(slug="01_a", to="prof@example.org"):
    return {"slug": slug, "to": to, "subject": "Bewerbung um ein Praktikum",
            "body": ("Sehr geehrte Damen und Herren,\n\nich möchte mich um ein "
                     "Praktikum bewerben und würde mich über eine Rückmeldung freuen.\n\n"
                     "Mit freundlichen Grüßen")}


class FakeIMAP:
    """Just enough of imaplib.IMAP4_SSL for the code paths under test."""

    def __init__(self, folders=None):
        self.folders = folders or [
            ("\\HasNoChildren", "INBOX"),
            ("\\HasNoChildren \\Drafts", "Drafts"),
            ("\\HasNoChildren \\Sent", "Sent"),
        ]
        self.store = {name: [] for _, name in self.folders}   # name -> [(flags, raw)]
        self.selected = None
        self.appends = 0

    def list(self):
        lines = [f'({flags}) "/" "{name}"'.encode() for flags, name in self.folders]
        return "OK", lines

    def select(self, folder, readonly=False):
        name = folder.strip('"')
        if name not in self.store:
            return "NO", [b"nope"]
        self.selected = name
        return "OK", [str(len(self.store[name])).encode()]

    def append(self, folder, flags, date, raw):
        self.store[folder.strip('"')].append((flags, raw))
        self.appends += 1
        return "OK", [b"APPEND ok"]

    def uid(self, cmd, charset, *criteria):
        msgs = self.store[self.selected]
        if cmd == "SEARCH":
            crit = " ".join(criteria)
            hits = []
            for i, (_, raw) in enumerate(msgs, 1):
                msg = email.message_from_bytes(raw, policy=policy.default)
                if crit == "ALL":
                    hits.append(i)
                elif crit.startswith("HEADER "):
                    _, header, value = crit.split(" ", 2)
                    if str(msg.get(header, "")) == value.strip('"'):
                        hits.append(i)
                elif crit.startswith("TO "):
                    to = crit.split('"')[1]
                    subj = crit.split('"')[3]
                    if to in str(msg.get("To", "")) and subj == str(msg.get("Subject", "")):
                        hits.append(i)
            return "OK", [" ".join(str(h) for h in hits).encode()]
        if cmd == "FETCH":
            # real signature: conn.uid("FETCH", uid, "(BODY.PEEK[] FLAGS)")
            idx = int(charset) - 1
            flags, raw = msgs[idx]
            head = f"{int(charset)} (FLAGS ({flags.strip('()')}) BODY[] {{{len(raw)}}}".encode()
            return "OK", [(head, raw), b")"]
        raise AssertionError(cmd)

    def logout(self):
        return "BYE", []


class Args:
    def __init__(self, **kw):
        self.host = None
        self.port = None
        self.service = "imap-drafts"
        self.password_cmd = None
        self.go = False
        self.spec = None
        self.eml_dir = None
        self.account = "sender@mytum.de"
        self.__dict__.update(kw)


class TestFolders(unittest.TestCase):
    def test_special_use_wins_over_name(self):
        f = FakeIMAP([("\\Drafts", "Entwürfe"), ("", "Drafts")])
        self.assertEqual(M.drafts_folder(f), "Entwürfe")

    def test_name_fallback(self):
        f = FakeIMAP([("", "INBOX"), ("", "Drafts")])
        self.assertEqual(M.drafts_folder(f), "Drafts")

    def test_missing_drafts_fails_closed(self):
        f = FakeIMAP([("", "INBOX")])
        with self.assertRaises(SystemExit):
            M.drafts_folder(f)

    def test_list_parses_unquoted_names(self):
        f = FakeIMAP()
        f.list = lambda: ("OK", [b'(\\HasNoChildren) "." INBOX', b'(\\Drafts) "." Drafts'])
        self.assertEqual(M.list_folders(f), [("\\HasNoChildren", "INBOX"), ("\\Drafts", "Drafts")])


class TestBuild(unittest.TestCase):
    def test_message_shape(self):
        spec = spec_with([good_item()])
        m = M.build_message(spec, spec["items"][0])
        self.assertEqual(m["To"], "prof@example.org")
        self.assertIn("Test Sender", m["From"])
        self.assertTrue(m["Message-ID"].startswith("<") and m["Message-ID"].endswith("@mytum.de>"))
        self.assertEqual(m[M.BATCH_HEADER], "test-batch")
        raw = M.raw_bytes(m)
        self.assertIn(b"\r\n", raw)
        self.assertNotIn(b"\n\n", raw.replace(b"\r\n", b""))  # no bare LF pairs

    def test_message_id_is_stable(self):
        spec = spec_with([good_item()])
        a = M.build_message(spec, spec["items"][0])["Message-ID"]
        b = M.build_message(spec, spec["items"][0])["Message-ID"]
        self.assertEqual(a, b)

    def test_umlauts_survive(self):
        spec = spec_with([good_item()])
        m = M.build_message(spec, spec["items"][0])
        back = email.message_from_bytes(M.raw_bytes(m), policy=policy.default)
        self.assertIn("Grüßen", back.get_body().get_content())

    def test_attachment(self):
        with tempfile.NamedTemporaryFile(suffix=".pdf", delete=False) as fh:
            fh.write(b"%PDF-1.4 fake")
        try:
            item = dict(good_item(), attachments=[fh.name])
            m = M.build_message(spec_with([item]), item)
            names = [p.get_filename() for p in m.iter_attachments()]
            self.assertEqual(names, [os.path.basename(fh.name)])
        finally:
            os.unlink(fh.name)


class TestPreflight(unittest.TestCase):
    def test_clean_spec_passes(self):
        self.assertEqual(M.preflight_spec(spec_with([good_item()])), [])

    def test_catches_the_usual_mistakes(self):
        bad = dict(good_item(), body="Hallo XXX, hier ist du Text ohne Laenge.")
        problems = M.preflight_spec(spec_with([bad, good_item(slug="01_a")]))
        joined = "\n".join(problems)
        self.assertIn("placeholder", joined)
        self.assertIn("'du' form", joined)
        self.assertIn("umlaut", joined)
        self.assertIn("shorter than 80", joined)
        self.assertIn("duplicate slug", joined)
        self.assertIn("already used", joined)

    def test_missing_attachment(self):
        item = dict(good_item(), attachments=["/nonexistent/cv.pdf"])
        self.assertTrue(any("attachment not found" in p for p in M.preflight_spec(spec_with([item]))))

    def test_bad_recipient(self):
        item = good_item(to="not-an-address")
        self.assertTrue(any("bad recipient" in p for p in M.preflight_spec(spec_with([item]))))

    def test_phone_only_when_forbidden(self):
        item = dict(good_item(), body=good_item()["body"] + "\nTel. +49 151 12345678")
        self.assertEqual(M.preflight_spec(spec_with([item])), [])
        self.assertTrue(any("phone" in p for p in M.preflight_spec(spec_with([item], forbid_phone=True))))


class TestPut(unittest.TestCase):
    def run_put(self, fake, go, spec_path):
        out = io.StringIO()
        with mock.patch.object(M, "connect", return_value=fake), \
             mock.patch.object(M, "account_lock", return_value=io.StringIO()), \
             redirect_stdout(out):
            M.cmd_put(Args(spec=spec_path, go=go))
        return out.getvalue()

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.spec_path = os.path.join(self.tmp, "batch.json")
        with open(self.spec_path, "w", encoding="utf-8") as fh:
            json.dump(spec_with([good_item("01_a", "a@example.org"),
                                 good_item("02_b", "b@example.org")]), fh)

    def test_dry_run_writes_nothing(self):
        fake = FakeIMAP()
        text = self.run_put(fake, go=False, spec_path=self.spec_path)
        self.assertIn("DRY RUN", text)
        self.assertEqual(fake.appends, 0)

    def test_go_appends_and_verifies(self):
        fake = FakeIMAP()
        text = self.run_put(fake, go=True, spec_path=self.spec_path)
        self.assertEqual(fake.appends, 2)
        self.assertIn("appended 2, all verified", text)
        self.assertTrue(all("\\Draft" in flags for flags, _ in fake.store["Drafts"]))

    def test_rerun_is_idempotent(self):
        fake = FakeIMAP()
        self.run_put(fake, go=True, spec_path=self.spec_path)
        text = self.run_put(fake, go=True, spec_path=self.spec_path)
        self.assertEqual(fake.appends, 2)
        self.assertIn("identical draft already on server", text)

    def test_skips_what_the_owner_already_sent(self):
        fake = FakeIMAP()
        spec = load_spec(self.spec_path)
        sent_msg = M.build_message(spec, spec["items"][0])
        fake.store["Sent"].append(("\\Seen", M.raw_bytes(sent_msg)))
        text = self.run_put(fake, go=True, spec_path=self.spec_path)
        self.assertEqual(fake.appends, 1)
        self.assertIn("already in Sent", text)

    def test_preflight_failure_blocks_everything(self):
        with open(self.spec_path, "w", encoding="utf-8") as fh:
            json.dump(spec_with([good_item(), dict(good_item("02"), body="XXX")]), fh)
        fake = FakeIMAP()
        with self.assertRaises(SystemExit):
            self.run_put(fake, go=True, spec_path=self.spec_path)
        self.assertEqual(fake.appends, 0)


class TestBuildCommand(unittest.TestCase):
    def test_build_writes_eml_and_manifest(self):
        tmp = tempfile.mkdtemp()
        spec_path = os.path.join(tmp, "b.json")
        with open(spec_path, "w", encoding="utf-8") as fh:
            json.dump(spec_with([good_item()]), fh)
        out = os.path.join(tmp, "eml")
        with redirect_stdout(io.StringIO()):
            M.cmd_build(Args(spec=spec_path, out=out))
        self.assertTrue(os.path.exists(os.path.join(out, "01_a.eml")))
        man = load_spec(os.path.join(out, "manifest.json"))
        self.assertEqual(man["items"][0]["to"], "prof@example.org")
        # the .eml dir round-trips through preflight_eml
        entries = M.load_eml_dir(out)
        self.assertEqual(M.preflight_eml(entries), [])


class TestReplyMeta(unittest.TestCase):
    def test_reply_to_beats_from(self):
        raw = (b"From: Office <office@example.org>\r\nReply-To: Prof <prof@example.org>\r\n"
               b"Subject: Re: Praktikum\r\nMessage-ID: <x@example.org>\r\n\r\nhi\r\n")
        meta = M.reply_meta(email.message_from_bytes(raw, policy=policy.default))
        self.assertEqual(meta["to"], "prof@example.org")

    def test_classify(self):
        self.assertEqual(M.classify("Undeliverable: x", "", "postmaster@x"), "bounce")
        self.assertEqual(M.classify("Automatische Antwort", "Abwesenheit", "a@b"), "auto")
        self.assertEqual(M.classify("Re: Praktikum", "Gerne, kommen Sie vorbei", "a@b"), "human")


class TestNoSMTP(unittest.TestCase):
    def test_source_has_no_smtp(self):
        src = open(os.path.join(HERE, "..", "scripts", "imap_drafts.py"), encoding="utf-8").read()
        self.assertNotIn("smtplib", src)
        self.assertNotIn("sendmail", src)


if __name__ == "__main__":
    unittest.main()
