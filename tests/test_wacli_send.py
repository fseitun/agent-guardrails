"""narrow-send-wrapper: wacli-send takes exactly <recipient> <text> and refuses names.

WACLI_BIN points at a stub that prints its arguments, so nothing is ever sent.
"""
import os
import shutil
import stat
import subprocess
import tempfile
import unittest

from _util import path

SCRIPT = path("patterns", "narrow-send-wrapper", "wacli-send")


class WacliSend(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp(prefix="wacli-send-test-")
        cls.stub = os.path.join(cls.tmp, "wacli")
        with open(cls.stub, "w") as f:
            f.write('#!/bin/sh\nprintf "%s\\n" "$@"\n')
        os.chmod(cls.stub, os.stat(cls.stub).st_mode | stat.S_IXUSR)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def send(self, *args):
        env = dict(os.environ, WACLI_BIN=self.stub, WACLI_READONLY="1")
        return subprocess.run(["sh", SCRIPT, *args], capture_output=True, text=True, env=env)

    def test_sends_to_digits(self):
        r = self.send("5491100000000", "running late")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stdout.split("\n")[:4],
                         ["send", "text", "--to=5491100000000", "--message=running late"])

    def test_accepts_jids(self):
        for to in ("5491100000000@s.whatsapp.net", "120363000000-1600000000@g.us"):
            with self.subTest(to=to):
                self.assertEqual(self.send(to, "hi").returncode, 0)

    def test_refuses(self):
        cases = {
            "a name": ("Mom", "hi"),
            "a flag as recipient": ("--to=5491100000000", "hi"),
            "a bad JID": ("abc@s.whatsapp.net", "hi"),
            "a bad group JID": ("-123@g.us", "hi"),
            "an empty text": ("5491100000000", ""),
        }
        for why, args in cases.items():
            with self.subTest(why=why):
                r = self.send(*args)
                self.assertEqual(r.returncode, 2)
                self.assertEqual(r.stdout, "", "the real binary must not be called")

    def test_exactly_two_arguments(self):
        for args in ((), ("5491100000000",), ("5491100000000", "hi", "--extra")):
            with self.subTest(args=args):
                self.assertEqual(self.send(*args).returncode, 2)

    def test_text_is_never_parsed_as_flags(self):
        r = self.send("5491100000000", "--to=5490000000000")
        self.assertEqual(r.returncode, 0)
        self.assertIn("--to=5491100000000", r.stdout)
        self.assertIn("--message=--to=5490000000000", r.stdout)


if __name__ == "__main__":
    unittest.main()
