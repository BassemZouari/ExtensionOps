"""Bounded foreground evidence for a disposable browser's reported root.

Counts only; no window names, contents, raw handles or process IDs in results.
Sampling and PID matching are not proof of causal attribution or coverage of
children, short transitions between samples, or startup before readiness.
PID reuse between readiness and opening the handle cannot be ruled out.
"""
import ctypes
from ctypes import wintypes
import threading


class ForegroundCounts:
    def __init__(self):
        self.previous = None
        self.samples = self.transitions = 0
        self.counts = dict(root_pid_match=0, unmatched_pid=0, root_unavailable=0,
                           no_window=0, observation_unavailable=0)

    def record(self, window, pid, root_pid, root_live):
        if self.samples and self.previous != window:
            self.transitions += 1
        self.previous = window
        self.samples += 1
        if not window:
            kind = 'no_window'
        elif not pid:
            kind = 'observation_unavailable'
        elif not root_pid or not root_live:
            kind = 'root_unavailable'
        elif pid == root_pid:
            kind = 'root_pid_match'
        else:
            kind = 'unmatched_pid'
        self.counts[kind] += 1

    def summary(self):
        return dict(samples=self.samples, transitions=self.transitions, **self.counts)


class ForegroundProbe:
    """Observe the reported root PID; never query foreground process contents."""
    def __init__(self):
        self.user = ctypes.WinDLL('user32', use_last_error=True)
        self.kernel = ctypes.WinDLL('kernel32', use_last_error=True)
        self.user.GetForegroundWindow.argtypes = []
        self.user.GetForegroundWindow.restype = wintypes.HWND
        self.user.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
        self.user.GetWindowThreadProcessId.restype = wintypes.DWORD
        self.kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        self.kernel.OpenProcess.restype = wintypes.HANDLE
        self.kernel.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
        self.kernel.WaitForSingleObject.restype = wintypes.DWORD
        self.kernel.CloseHandle.argtypes = [wintypes.HANDLE]
        self.kernel.CloseHandle.restype = wintypes.BOOL
        self.counts = ForegroundCounts()
        self.stop = threading.Event()
        self.lock = threading.Lock()
        self.root_pid = self.root_handle = None
        self.root_bound = self.sampler_failed = self.close_failed = False
        self.thread = threading.Thread(target=self._sample, daemon=True)
        self.thread.start()

    def bind_root(self, pid):
        # One root only: the fallback fixture does not restart the browser root.
        if type(pid) is not int or not 0 < pid <= 0xffffffff:
            return
        with self.lock:
            if self.root_pid is not None:
                raise RuntimeError('Foreground root already bound')
            self.root_pid = pid
            # SYNCHRONIZE only, no memory/query access and no mutation.
            self.root_handle = self.kernel.OpenProcess(0x00100000, False, pid)
            self.root_bound = bool(self.root_handle)

    def _sample_once(self):
        with self.lock:
            window = self.user.GetForegroundWindow()
            owner = wintypes.DWORD()
            live_before = bool(self.root_handle and self.kernel.WaitForSingleObject(self.root_handle, 0) == 0x102)
            valid = bool(window and self.user.GetWindowThreadProcessId(window, ctypes.byref(owner)))
            # Reject an unstable window observation or an exited root.
            valid = valid and self.user.GetForegroundWindow() == window
            live_after = bool(self.root_handle and self.kernel.WaitForSingleObject(self.root_handle, 0) == 0x102)
            self.counts.record(window, owner.value if valid else 0, self.root_pid, live_before and live_after)

    def _sample(self):
        try:
            while not self.stop.wait(.05):
                self._sample_once()
        except Exception:
            self.sampler_failed = True

    def finish(self):
        self.stop.set()
        self.thread.join()
        with self.lock:
            if self.root_handle:
                self.close_failed = not bool(self.kernel.CloseHandle(self.root_handle))
                if not self.close_failed:
                    self.root_handle = None
            return dict(self.counts.summary(), root_bound=self.root_bound,
                        sampler_failed=self.sampler_failed, close_failed=self.close_failed)
