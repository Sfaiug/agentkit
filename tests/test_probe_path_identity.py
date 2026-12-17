"""A probe keeps the draft and removes its output even when text decoding aliases their names."""

import os
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import patch

if __name__ == "__main__" and sys.argv[1:2] == ["--big5"]:
    # gitcall selects its decoder at import. Give only the crashing child Python's
    # Big5 codec, independent of the host's installed locales.
    def fsdecode(path):
        path = os.fspath(path)
        return path if isinstance(path, str) else path.decode("big5", "surrogateescape")

    def fsencode(path):
        path = os.fspath(path)
        return path if isinstance(path, bytes) else path.encode("big5", "surrogateescape")

    sys.getfilesystemencoding = lambda: "big5"
    os.fsdecode, os.fsencode = fsdecode, fsencode

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_probe_resume as resume
from agentkit import config, gate, gitcall, prompts, record, roundloop, worker


REPLACEMENT = "\ufffd".encode()
HIDDEN = {b"hidden\r.txt": b"hidden\n.txt", b"hidden\xe9.txt": b"hidden" + REPLACEMENT + b".txt"}
PAIRS = {
    b"notes\r.txt": b"notes\n.txt",
    b"other\n.txt": b"other\r.txt",
    b"byte\xe9": b"byte" + REPLACEMENT,
    b"text" + REPLACEMENT: b"text\xe9",
    b"caf\xc3\xa9[1]": b"caf\xe9[1]",
    b"draft-\xa1\xfe.txt": b"draft-\xa2A.txt",
    b"other-\xa2A.txt": b"other-\xa1\xfe.txt",
    **HIDDEN,
}


def probe(root, kind, crash=False):
    lp = resume.make_loop(root)
    saved = {}

    def produce(*_args, **_kwargs):
        for name in PAIRS.values():
            with open(os.path.join(os.fsencode(lp.wt), name), "wb") as output:
                output.write(b"output")
        if crash:
            os._exit(73)
        saved.update(record.read_state(lp.run_dir)["probe_checkout"])
        return 0, "", False

    with patch.object(worker, "boxed", produce), patch.object(gate, "run_suite", produce):
        if kind == "proof":
            prompts.proof_on(lp, "true", lp.run_dir / "proof.log", "main")
        else:
            roundloop.target_fails(lp, "main", "$ true\n[exit 1]\n")
    return saved


class ProbePathIdentity(unittest.TestCase):
    commit = resume.ProbeResume.commit

    def setUp(self):
        resume.ProbeResume.setUp(self)
        gitcall.git(self.wt, "checkout", "-q", "main")
        (self.wt / ".gitignore").write_bytes(b"\n".join(HIDDEN) + b"\n")
        gitcall.git(self.wt, "add", ".gitignore")
        gitcall.git(self.wt, "commit", "-qm", "Ignore drafts on the probe revision")
        gitcall.git(self.wt, "checkout", "-q", "ak/fix-api")

    def path(self, name):
        return self.wt / name.decode("ascii", "surrogateescape")

    def restored(self):
        self.assertEqual(gitcall.git(self.wt, "rev-parse", "HEAD"), self.head)
        self.assertEqual(gitcall.head_branch(self.wt, short=True), "ak/fix-api")
        self.assertNotIn("probe_checkout", record.read_state(self.directory))

    def check_probe(self, kind, restart=None):
        for name in PAIRS:
            self.path(name).write_bytes(b"draft")
            # TemporaryDirectory's own listing can lose the original spelling in Big5.
            self.addCleanup(self.path(name).unlink, missing_ok=True)
        if restart:
            # Write the receipt in the other filesystem encoding.
            utf8 = "1" if sys.getfilesystemencoding() == "ascii" else "0"
            env = {**os.environ, "LC_ALL": "C", "PYTHONUTF8": utf8, "PYTHONCOERCECLOCALE": "0"}
            result = subprocess.run([sys.executable, __file__, restart, str(self.root), kind],
                                    env=env, timeout=30)
            self.assertEqual(result.returncode, 73)
            saved = record.read_state(self.directory)["probe_checkout"]
            resume.make_loop(self.root)
        else:
            saved = probe(self.root, kind)
        for name in PAIRS:
            with self.subTest(draft=name):
                self.assertEqual(self.path(name).read_bytes(), b"draft")
        for name in PAIRS.values():
            with self.subTest(output=name):
                self.assertFalse(self.path(name).exists())
        self.restored()
        self.assertNotIn("before", saved)
        self.assertEqual(saved["before_hex"], sorted(p.hex() for p in [*PAIRS, b"local-note"]))

    def test_proof(self):
        self.check_probe("proof")

    def test_target(self):
        self.check_probe("target")

    def test_interrupted_proof(self):
        self.check_probe("proof", restart="--crash")

    def test_interrupted_target(self):
        self.check_probe("target", restart="--crash")

    def test_big5_restart(self):
        # Both A1 FE and A2 41 decode to U+FF0F in Big5.
        for kind in ("proof", "target"):
            with self.subTest(kind=kind):
                self.check_probe(kind, restart="--big5")

    def test_new_repository_beside_a_draft_directory(self):
        draft = self.path(b"dir\r/draft")
        draft.parent.mkdir()
        draft.write_bytes(b"draft")
        lp = resume.make_loop(self.root)
        proof = prompts.proof_on(lp, r"git init -q $'dir\n'", self.directory / "proof.log", "main")
        self.assertEqual(proof["returncode"], 0)
        self.assertEqual(draft.read_bytes(), b"draft")
        self.assertFalse(self.path(b"dir\n").exists())
        self.restored()

    def legacy(self, draft):
        self.path(draft).write_bytes(b"draft")
        state = record.read_state(self.directory)
        state["probe_checkout"] = {
            "head": self.head, "branch": "ak/fix-api", "label": "old proof",
            "before": ["local-note", draft.decode(errors="replace").replace("\r", "\n")]}
        record.save_state(self.directory, state)
        gitcall.git(self.wt, "checkout", "-q", "--detach", "main")
        (self.wt / "keep.txt").write_bytes(b"probe edit")
        (self.wt / "new").write_bytes(b"output")
        return state["probe_checkout"]

    def test_unambiguous_legacy_names_were_utf8(self):
        draft = b"caf\xc3\xa9"
        self.legacy(draft)
        resume.make_loop(self.root)
        self.assertEqual(self.path(draft).read_bytes(), b"draft")
        self.assertFalse((self.wt / "new").exists())
        self.restored()

    def check_ambiguous(self, draft):
        alias = HIDDEN[draft]
        saved = self.legacy(draft)
        self.path(alias).write_bytes(b"alias")
        visible = gitcall.git_bytes(self.wt, "ls-files", "-z", "--others",
                                    "--exclude-standard").split("\0")
        self.assertIn(alias.decode(), visible)
        self.assertNotIn(draft.decode(errors="surrogateescape"), visible)
        with self.assertRaises(config.Error):
            resume.make_loop(self.root)
        self.assertEqual(self.path(draft).read_bytes(), b"draft")
        self.assertEqual(self.path(alias).read_bytes(), b"alias")
        self.assertEqual((self.wt / "keep.txt").read_bytes(), b"probe edit")
        self.assertEqual((self.wt / "new").read_bytes(), b"output")
        self.assertEqual(record.read_state(self.directory)["probe_checkout"], saved)

    def test_visible_lf_does_not_identify_a_legacy_draft(self):
        self.check_ambiguous(b"hidden\r.txt")

    def test_visible_replacement_does_not_identify_a_legacy_draft(self):
        self.check_ambiguous(b"hidden\xe9.txt")


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] in ("--crash", "--big5"):
        with resume.sandbox(Path(sys.argv[2])):
            probe(Path(sys.argv[2]), sys.argv[3], crash=True)
    else:
        unittest.main(verbosity=2)
