"""ExtensionOps bootstrap CLI (Windows prototype)."""
from pathlib import Path
import argparse
import os
import shutil
import signal
import subprocess
import sys

# Installed payloads are verified against their receipt before every run.
# Bytecode written beside the sources would make the release unverifiable,
# so this launcher and every Python child run bytecode-free.
sys.dont_write_bytecode = True
ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT / "src/extensionops"))
import release_route  # noqa: E402

release_route.require_admitted(ROOT)
COMMANDS = {
    "bridge": ROOT / "src/extensionops/bridge.py",
    "doctor": ROOT / "src/extensionops/doctor.py",
    "stage": ROOT / "src/extensionops/stage.py",
    "deploy": ROOT / "src/extensionops/transaction.py",
    "mcp": ROOT / "src/extensionops/mcp_adapter.py",
    "application": ROOT / "src/extensionops/application.py",
    "migration": ROOT / "src/extensionops/migration_cli.py",
    "adoption": ROOT / "src/extensionops/adoption_cli.py",
    "isolated": ROOT / "src/browsers/edge-isolated.cjs",
}

def command(name, args):
    """Exact child argv and environment for one CLI command."""
    # Also inherited by anything the node adapter or its children start.
    env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
    if name == "isolated":
        executable = shutil.which("node")
        return ([executable, str(COMMANDS[name]), *args] if executable else None), env
    return [sys.executable, "-B", str(COMMANDS[name]), *args], env

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=COMMANDS)
    parser.add_argument("args", nargs=argparse.REMAINDER)
    args = parser.parse_args()
    argv, env = command(args.command, args.args)
    if argv is None:
        parser.error("Node.js is required for the isolated adapter")
    # Ctrl+C reaches the command module too; it decides and runs its own
    # cleanup. This wrapper must not kill it mid-operation.
    previous = signal.signal(signal.SIGINT, lambda *_: None)
    try:
        return subprocess.call(argv, env=env)
    finally:
        signal.signal(signal.SIGINT, previous)

if __name__ == "__main__":
    sys.exit(main())
