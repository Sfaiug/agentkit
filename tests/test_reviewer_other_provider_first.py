"""Run the answer key in tests/test_key_reviewer_other_provider_first.py."""

import sys
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures.akbin import rerun_on_tmpfs
from test_key_reviewer_other_provider_first import (  # noqa: F401
    AnotherProviderFirst, OnlyTheWriter, TheWritersProviderNext)

if __name__ == "__main__":
    rerun_on_tmpfs()
    unittest.main()
