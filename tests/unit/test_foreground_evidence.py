"""Deterministic tests of the foreground evidence classification (no GUI input)."""
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'e2e'))
from foreground_evidence import ForegroundCounts, ForegroundProbe
import json
import threading
from unittest.mock import Mock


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


class ForegroundProbeTests(unittest.TestCase):
    def probe(self, handle=123, windows=(5, 5), pid=987654, waits=(0x102, 0x102), owner_ok=True):
        # Construct only the sampling state; no Windows calls or actual GUI input.
        f = ForegroundProbe.__new__(ForegroundProbe)
        f.user, f.kernel = Mock(), Mock()
        f.counts = ForegroundCounts()
        f.stop = threading.Event()
        f.lock = threading.Lock()
        f.root_pid = f.root_handle = None
        f.root_bound = f.sampler_failed = f.close_failed = False
        f.thread = Mock()
        f.user.GetForegroundWindow.side_effect = windows
        def owner(window, output):
            output._obj.value = pid
            return int(owner_ok)
        f.user.GetWindowThreadProcessId.side_effect = owner
        f.kernel.OpenProcess.return_value = handle
        f.kernel.WaitForSingleObject.side_effect = waits
        f.kernel.CloseHandle.return_value = 1
        return f

    def test_invalid_pid_and_failed_binding(self):
        f = self.probe(handle=None)
        for pid in (True, 0, -1, 2**32, '1'):
            f.bind_root(pid)
        f.kernel.OpenProcess.assert_not_called()
        f.bind_root(987654)
        f._sample_once()
        r = f.finish()
        self.assertFalse(r['root_bound'])
        self.assertEqual(r['root_unavailable'], 1)
        f.kernel.OpenProcess.assert_called_once_with(0x00100000, False, 987654)
        f.kernel.CloseHandle.assert_not_called()

    def test_live_exact_match_and_cleanup(self):
        f = self.probe()
        f.bind_root(987654)
        with self.assertRaisesRegex(RuntimeError, '^Foreground root already bound$'):
            f.bind_root(42)
        f._sample_once()
        r = f.finish()
        self.assertTrue(r['root_bound'])
        self.assertEqual(r['root_pid_match'], 1)
        self.assertFalse(r['sampler_failed'])
        self.assertFalse(r['close_failed'])
        self.assertEqual(r, f.finish())
        f.kernel.CloseHandle.assert_called_once_with(123)
        self.assertNotIn('987654', json.dumps(r))
        self.assertTrue(all(type(v) in (int, bool) for v in r.values()))

    def test_unstable_window_or_failed_owner(self):
        for kw in ({'windows': (5, 6)}, {'owner_ok': False}):
            with self.subTest(kw=kw):
                f = self.probe(**kw)
                f.bind_root(987654)
                f._sample_once()
                r = f.finish()
                self.assertEqual(r['observation_unavailable'], 1)
                self.assertEqual(r['root_pid_match'], 0)

    def test_exit_or_wait_failure_during_sample(self):
        for waits in ((0x102, 0), (0x102, 0xffffffff), (0xffffffff, 0x102)):
            with self.subTest(waits=waits):
                f = self.probe(waits=waits)
                f.bind_root(987654)
                f._sample_once()
                r = f.finish()
                self.assertEqual(r['root_unavailable'], 1)
                self.assertEqual(r['root_pid_match'], 0)

    def test_sampler_failure_is_visible(self):
        f = self.probe()
        f.user.GetForegroundWindow.side_effect = OSError('synthetic private detail')
        f._sample()
        r = f.finish()
        self.assertTrue(r['sampler_failed'])
        self.assertEqual(r['samples'], 0)
        self.assertNotIn('private', json.dumps(r))

    def test_failed_handle_close_is_visible(self):
        f = self.probe()
        f.bind_root(987654)
        f.kernel.CloseHandle.return_value = 0
        r = f.finish()
        self.assertTrue(r['close_failed'])
        self.assertEqual(f.root_handle, 123)
