"""Conservative local Windows path checks for cooperative filesystem users.

Check the lexical path before resolving it. Reject all reparse-point ancestors
and multiply linked regular files. These are preflight checks, not a race-free
sandbox against another process with the same account permissions.
"""
from pathlib import Path, PureWindowsPath
import re
import stat

def lexical(path):
    p=Path(path)
    if not p.is_absolute() or not re.fullmatch(r"[A-Za-z]:",p.drive) or p.root!="\\":
        raise RuntimeError("Absolute local drive path required")
    for component in p.parts[1:]:
        if (component in (".","..") or component.endswith((".", " ")) or
                PureWindowsPath(component).is_reserved() or
                any(c in component for c in ':<>|?*"') or
                any(ord(c)<32 for c in component)):
            raise RuntimeError("Unsafe Windows path component: "+repr(component))
    return p

def existing(path):
    """Return whether leaf exists, validating all existing ancestors first."""
    p=lexical(path)
    for q in (*reversed(p.parents),p):
        try:
            info=q.lstat()
        except FileNotFoundError:
            return False
        if info.st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT:
            raise RuntimeError("Reparse point refused: "+q.name)
        if q!=p:
            if not stat.S_ISDIR(info.st_mode):
                raise RuntimeError("Non-directory ancestor: "+q.name)
        elif not (stat.S_ISDIR(info.st_mode) or stat.S_ISREG(info.st_mode)):
            raise RuntimeError("Unsupported filesystem object: "+q.name)
        elif stat.S_ISREG(info.st_mode) and info.st_nlink!=1:
            raise RuntimeError("Multiply linked file refused: "+q.name)
    return True

def mkdir(path):
    p=lexical(path)
    existing(p)
    p.mkdir(parents=True,exist_ok=True)
    if not existing(p) or not p.is_dir():
        raise RuntimeError("Directory verification failed")
    return p
