"""Deterministic tests of the foreground evidence classification (no GUI input)."""
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'e2e'))
from foreground_evidence import ForegroundCounts


class ForegroundCountsTests(unittest.TestCase):
    def test_partition_and_transitions(self):
        c = ForegroundCounts()
        for row in [(1, 10, None, False), (1, 10, 10, True),
                    (2, 20, 10, True), (2, 20, 10, False),
                    (3, 0, 10, True), (None, 0, 10, False)]:
            c.record(*row)
        self.assertEqual(c.summary(), dict(samples=6, transitions=3,
            root_pid_match=1, unmatched_pid=1, root_unavailable=2,
            no_window=1, observation_unavailable=1))

    def test_expired_root_pid_never_matches(self):
        c = ForegroundCounts()
        c.record(5, 100, 100, False)
        self.assertEqual(c.summary()['root_pid_match'], 0)
        self.assertEqual(c.summary()['root_unavailable'], 1)

    def test_empty_sampling_does_not_claim_success(self):
        c = ForegroundCounts()
        self.assertEqual(c.summary()['samples'], 0)
        self.assertEqual(c.summary()['root_pid_match'], 0)
