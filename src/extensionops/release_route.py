"""Refuse unsupported entry into an installed release payload.

An installed payload (ROOT/releases/VERSION with its installed.json receipt)
runs only through its installation's installer, which verifies the payload,
selects the runtime state root and records an execution lease. Running or
importing payload files directly bypasses all three; on 2026-12-01 such a run
wrote bytecode into a production release and made it unverifiable.

This is a misuse guard for cooperative callers, not a security boundary.
Source checkouts and extracted archives have no receipt and are unaffected.
"""
import json
import os
from pathlib import Path
import sys

ADMITTED = "EXTENSIONOPS_ADMITTED_RELEASE"


def installed_payload(payload):
    payload = Path(payload)
    return (payload / "installed.json").is_file() and payload.parent.name.casefold() == "releases"


def same(a, b):
    try:
        return os.path.normcase(str(Path(a).resolve())) == os.path.normcase(str(Path(b).resolve()))
    except (OSError, ValueError):
        return False


def refusal(payload):
    root = Path(payload).parent.parent
    return ("Installed release files run only through the installer. Use: python -B "
            + str(root / "extensionops.py") + " <command> ... "
            "(or the active release's scripts\\install-release.py --root " + str(root) + " run <command> ...). "
            "For tests or fixtures, extract the release archive to your own directory.")


def launched_by_installer(payload, parent=None):
    """Installers before 0.2.0-rc.9 do not set the admission variable, but
    their `run` holds an execution lease (ROOT/running.json/TOKEN) recording
    their own PID and the payload version for the whole run. A direct child of
    such an installer is admitted. Byte zero of each record is the owner's
    lock, so the record is read from offset one."""
    if parent is None:
        try:
            parent = os.getppid()
        except OSError:
            return False
    try:
        records = sorted((Path(payload).parent.parent / "running.json").iterdir())[:64]
    except OSError:
        return False
    for record in records:
        try:
            with record.open("rb") as handle:
                handle.seek(1)
                value = json.loads(handle.read(4097))
        except (OSError, ValueError):
            continue
        if isinstance(value, dict) and value.get("owner_pid") == parent and value.get("version") == Path(payload).name:
            return True
    return False


def admitted(payload, environ=None, main=None, parent=None):
    """True when entry into this payload is supported."""
    payload = Path(payload)
    if not installed_payload(payload):
        return True
    environ = os.environ if environ is None else environ
    value = environ.get(ADMITTED)
    if value and same(value, payload):
        return True
    if main is None:
        main = getattr(sys.modules.get("__main__"), "__file__", None)
    # The installer is the supported entry point; it admits its children.
    if main and same(main, payload / "scripts" / "install-release.py"):
        return True
    return launched_by_installer(payload, parent)


def require_admitted(payload):
    if not admitted(payload):
        print(json.dumps({"ok": False, "error": refusal(payload)}), flush=True)
        raise SystemExit(2)
    if installed_payload(payload):
        # Children of an admitted entry (modules, the Node adapter) inherit it.
        os.environ[ADMITTED] = str(Path(payload))
