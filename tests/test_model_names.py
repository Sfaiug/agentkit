"""No model is named as a turn's retry or attempt folder is.

A turn's folder carries its model's name (`executor-<model>`), a retry of it ends in `-retry<n>`
and a later attempt in `-attempt<n>`, and the readers in turns.py tell them apart by those words
alone.  config.load refuses each name they would take for one of another turn's, in one line
whatever the name holds and before the config offers its table, and no name they read as its own
model's, nor a key of `[models]` that is no table, whose latest attempt and retry the readers
resume; and a name ak makes from a model's label
(config.short_name) is never one it refuses, whatever the label says.

Offline: a throwaway HOME, and a round whose folders are made by hand.
"""

import json
import os
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures.sandbox import Sandbox  # noqa: E402
from agentkit import config, prompts, roundloop, transitions, turns  # noqa: E402

BETA = ('[models.beta]\nharness = "claude"\nmodel = "beta"\neffort = "high"\nprovider = "acme"\n\n'
        '[providers.acme]\nmode = "subscription"\n')
# Each a reader takes for a retry or a later attempt of the first builder's turn, `executor`,
# or of beta's; the last three behind a line break.
MISREAD = ("retry", "retry1", "retrying", "beta-retry", "beta-retry1", "beta-retry-fast",
           "attempt2", "beta-attempt2", "beta-attempt007", "beta\n-retry", "beta\u2028-retry",
           "beta\n-attempt2")
# Each read as its own model's turn, however near one of those it is written: an attempt's
# number is the digits free_dir writes, 0 to 9 and no other; the last holds a line break.
OWN = ("attempt", "attempt-2", "beta-attempt", "beta-attempt2x", "beta-attempt2\n",
       "beta-attempt²", "beta-attempt٢", "beta-attempt+2", "reattempt2", "retr", "betaretry",
       "beta_retry", "beta\nblue")


class ModelNames(Sandbox):
    def named(self, name):
        """The config file with beta and a model called `name`, and a round beta and then that
        model took over from its first builder, the model's turn still open: the round."""
        entry = BETA.replace("[models.beta]", f"[models.{json.dumps(name, ensure_ascii=False)}]")
        (config.HOME / config.CONFIG_NAME).write_text(entry.partition("[providers")[0] + BETA)
        round_dir = self.root / name.encode().hex() / "round-1"
        for age, folder in enumerate(("executor", "executor-beta", f"executor-{name}"), 1):
            (round_dir / folder).mkdir(parents=True)
            os.utime(round_dir / folder, (age, age))
        return round_dir

    def test_load_refuses_each_name_a_reader_takes_for_a_retry_or_attempt(self):
        for name in MISREAD:
            with self.subTest(name):
                round_dir = self.named(name)
                self.assertNotEqual(turns.open_worker(round_dir)[0], f"executor-{name}")
                with self.assertRaises(config.Error) as refused:
                    config.load()
                self.assertEqual(len(str(refused.exception).splitlines()), 1)
                self.assertIn(f"[models.{name!r}] needs another name", str(refused.exception))

    def test_load_takes_each_name_the_readers_read_as_its_own(self):
        for name in OWN:
            with self.subTest(name):
                round_dir = self.named(name)
                self.assertIn(name, config.load()["models"])
                self.assertEqual(turns.open_worker(round_dir),
                                 (f"executor-{name}", "fresh", None))

    def test_each_reader_resumes_the_latest_attempt_s_retry_of_each_name_its_own(self):
        for name in OWN:
            round_dir = self.named(name)
            for role, reader in (("executor", turns.open_worker), ("reviewer", turns.open_review)):
                with self.subTest(name=name, role=role):
                    for suffix in ("", "-attempt2", "-attempt2-retry1"):
                        (round_dir / f"{role}-{name}{suffix}").mkdir(exist_ok=True)
                        (round_dir / f"{role}-{name}{suffix}" / "session_id").write_text(
                            f"sid{suffix}")
                    self.assertEqual(reader(round_dir),
                                     (f"{role}-{name}", "resume", "sid-attempt2-retry1"))

    def test_open_second_attempt_of_a_multiline_model_keeps_its_base(self):
        for model, earlier in (("acme\nblue", None), ("beta-attempt2\n", None),
                               ("acme\n[blue]", None), ("acme\nbl?e", "acme\nblue"),
                               ("acme\n*", "acme\nblue")):
            for role, reader in (("executor", turns.open_worker),
                                 ("reviewer", turns.open_review)):
                with self.subTest((model, role)):
                    rd = self.root / f"second-{model.encode().hex()}-{role}"
                    name = f"{role}-{model}"
                    entries = []
                    if earlier:
                        other = f"{role}-{earlier}"
                        entries += [(other, None), (f"{other}-attempt2", "other-session"),
                                    (f"{other}-attempt2-retry1", "other-retry")]
                    entries += [(name, None), (f"{name}-attempt2", "saved-session")]
                    for age, (folder, sid) in enumerate(entries, 1):
                        path = rd / folder
                        path.mkdir(parents=True)
                        if sid:
                            (path / "session_id").write_text(sid)
                        os.utime(path, (age, age))
                    self.assertEqual(reader(rd), (name, "resume", "saved-session"))
                    self.assertEqual(
                        turns.free_dir(SimpleNamespace(dir=lambda n: rd / n), reader(rd)[0]),
                        rd / f"{name}-attempt3")
                    retry = rd / f"{name}-attempt2-retry1"
                    retry.mkdir()
                    (retry / "session_id").write_text("saved-retry")
                    os.utime(retry, (len(entries) + 1, len(entries) + 1))
                    self.assertEqual(reader(rd), (name, "resume", "saved-retry"))

    def test_attempt_and_retry_scans_ignore_unreadable_entries_and_unlistable_rounds(self):
        private = self.root / "private"
        (private / "diagnostics").mkdir(parents=True)
        private.chmod(0)
        try:
            for case in ("unrelated-link", "unlistable-round"):
                with self.subTest(case):
                    rd = self.root / case
                    out = rd / "reviewer-acme\nblue"
                    out.mkdir(parents=True)
                    (out / "final.md").write_text("answer")
                    if case == "unrelated-link":
                        (rd / "diagnostics").symlink_to(private / "diagnostics")
                    else:
                        rd.chmod(0o300)
                    try:
                        self.assertEqual(turns.latest_turn(rd, out.name), out)
                        self.assertEqual(turns.call_dirs(out), [out])
                        if case == "unrelated-link":
                            self.assertEqual(turns.open_review(rd), (out.name, None, None))
                    finally:
                        rd.chmod(0o700)
        finally:
            private.chmod(0o700)

    def test_load_refuses_a_table_by_its_name_before_the_config_offers_it(self):
        # the first is offered as soon as another model's add takes its provider in
        for lacks in ('harness = "claude"\nmodel = "beta"\neffort = "high"\nprovider = "zeta"\n',
                      'kept = "yes"\n'):
            with self.subTest(lacks):
                (config.HOME / config.CONFIG_NAME).write_text(
                    f"{BETA}\n[models.beta-retry]\n{lacks}")
                with self.assertRaises(config.Error) as refused:
                    config.load()
                self.assertIn("[models.'beta-retry'] needs another name", str(refused.exception))

    def test_load_takes_a_key_of_models_that_is_no_table_whatever_its_name(self):
        (config.HOME / config.CONFIG_NAME).write_text(BETA + "\n[models]\nretry_limit = 3\n")
        self.assertEqual(config.offered(config.load()), ["beta"])

    def test_a_name_made_from_a_label_is_one_load_takes(self):
        (config.HOME / config.CONFIG_NAME).write_text(BETA)
        for label in ("Beta Retry", "Retry", "Retrying Beta 2", "Beta Attempt2", "Attempt 2",
                      "Lab/Beta", "Beta/", "Be\0ta"):
            config.add_model(config.load(), config.model_entry(
                "claude", label.lower(), label, effort="high", provider="acme"), label)
        self.assertEqual(list(config.load()["models"]),
                         ["beta", "beta-2", "model", "beta-3", "beta-4", "attempt", "lab-beta",
                          "beta-5", "be-ta"])

    def test_glob_characters_in_model_name_keep_attempts_and_retries(self):
        # Also place a decoy `beta1` beside each alias: an unescaped glob like `beta[1]` or
        # `beta*` would miss its own folders and pick up `beta1`'s instead.
        for name in ("beta[1]", "beta*", "beta?", "beta["):
            with self.subTest(name):
                entry = BETA.replace("[models.beta]", f"[models.{json.dumps(name)}]")
                (config.HOME / config.CONFIG_NAME).write_text(entry)
                self.assertIn(name, config.offered(config.load()))
                rd = self.root / f"glob-{name.encode().hex()}" / "round-1"
                base = rd / f"reviewer-{name}"
                retry = base.with_name(f"{base.name}-retry1")
                attempt = base.with_name(f"{base.name}-attempt2")
                decoy = rd / "reviewer-beta1"
                decoy_retry = decoy.with_name(f"{decoy.name}-retry1")
                decoy_attempt = decoy.with_name(f"{decoy.name}-attempt2")
                for path in (base, retry, attempt, decoy, decoy_retry, decoy_attempt):
                    path.mkdir(parents=True)
                (retry / "final.md").write_text("answer")
                (attempt / "session_id").write_text("attempt-session")
                (decoy_retry / "final.md").write_text("answer")
                (decoy_attempt / "session_id").write_text("decoy-session")
                # Give decoy_retry a newer mtime than retry so an unescaped `beta*`/`beta?` glob
                # would pick it over `name`'s own retry; keep `attempt` newest for open_review.
                for age, path in enumerate((decoy, base, retry, decoy_retry, decoy_attempt, attempt), 1):
                    os.utime(path, (age, age))
                self.assertEqual(turns.attempt_dirs(rd, base.name), [base, attempt])
                self.assertEqual(turns.open_review(rd), (base.name, "resume", "attempt-session"))
                (attempt / "session_id").unlink()
                attempt.rmdir()
                self.assertEqual(turns.latest_turn(rd, base.name), retry)
                self.assertEqual(prompts.written_answer(base, "answer"), retry / "final.md")
                with patch.object(roundloop.hand_in, "read", return_value=None) as read:
                    roundloop.record_disputes(None, base)
                self.assertEqual([call.args[0] for call in read.call_args_list],
                                 [base / roundloop.hand_in.FILE, retry / roundloop.hand_in.FILE])
                with patch.object(transitions.history, "add_turn_tokens") as add:
                    transitions.history_role_tokens("acme", "reviewer", base)
                self.assertEqual(add.call_args.args[2], [base, retry])


if __name__ == "__main__":
    unittest.main()
