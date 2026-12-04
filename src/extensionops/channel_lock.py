"""Cross-process/session serialization of one extension identity on Windows."""
from contextlib import contextmanager
import ctypes
from ctypes import wintypes
import re

_kernel = ctypes.WinDLL("kernel32", use_last_error=True)
_kernel.CreateMutexW.argtypes = [ctypes.c_void_p, wintypes.BOOL, wintypes.LPCWSTR]
_kernel.CreateMutexW.restype = wintypes.HANDLE
_kernel.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
_kernel.WaitForSingleObject.restype = wintypes.DWORD
_kernel.ReleaseMutex.argtypes = [wintypes.HANDLE]
_kernel.ReleaseMutex.restype = wintypes.BOOL
_kernel.CloseHandle.argtypes = [wintypes.HANDLE]
_kernel.CloseHandle.restype = wintypes.BOOL

@contextmanager
def channel_lock(eid):
    """A kernel mutex survives neither the owner nor its last handle.

    The name includes the exact extension ID, independent of state root and
    desktop session. Default Windows ACLs apply; inaccessible names fail
    closed. WAIT_ABANDONED transfers ownership but does NOT prove that the
    previous operation succeeded. Always reconcile its durable request.
    """
    if not isinstance(eid, str) or not re.fullmatch(r"[a-p]{32}", eid):
        raise RuntimeError("Exact extension ID required")
    h = _kernel.CreateMutexW(None, False, "Global\\ExtensionOps.Channel.v1." + eid)
    if not h:
        raise ctypes.WinError(ctypes.get_last_error())
    owned = False
    try:
        result = _kernel.WaitForSingleObject(h, 0)
        if result == 0x102:
            raise RuntimeError("Extension channel busy")
        if result not in (0, 0x80):
            raise ctypes.WinError(ctypes.get_last_error())
        owned = True
        yield
    finally:
        try:
            if owned and not _kernel.ReleaseMutex(h):
                raise ctypes.WinError(ctypes.get_last_error())
        finally:
            _kernel.CloseHandle(h)
