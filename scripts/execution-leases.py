"""Cooperative Windows execution leases for versioned installations.

The existing running.json name is retained as a directory so earlier
installers fail closed while any new-style execution record exists.
"""
import errno
import json
import msvcrt
import os
import re
import time
import uuid
from contextlib import contextmanager

TOKEN=re.compile(r"[a-f0-9]{32}")

def marker(root):
    return root/"running.json"

def inspect(root,wp,*,detail=False):
    """Called under the installation metadata lock. Never delete evidence."""
    p=marker(root)
    if not wp.existing(p):
        return {"active":0,"uncertain":0,"legacy":False}
    if not p.is_dir():
        return {"active":0,"uncertain":1,"legacy":True}
    active=uncertain=0
    adoption_active=False
    entries=list(p.iterdir())
    if not entries:return {"active":0,"uncertain":1,"legacy":False}
    for f in entries:
        if not TOKEN.fullmatch(f.name) or not wp.existing(f) or not f.is_file():
            raise RuntimeError("Unknown execution lease entry; reconcile before mutation")
        with f.open("r+b",buffering=0) as handle:
            # Byte zero is locked for the entire launcher lifetime. Read
            # immutable metadata from offset one, outside that lock.
            handle.seek(1)
            try:r=json.loads(handle.read(4097))
            except (ValueError,UnicodeError):r=None
            if (not isinstance(r,dict) or set(r)!={"token","schema","version","generation","command","owner_pid"}
                    or r.get("token")!=f.name or type(r.get("schema")) is not int or r["schema"]!=2
                    or not isinstance(r.get("version"),str) or type(r.get("generation")) is not int
                    or r["generation"]<1 or type(r.get("owner_pid")) is not int or r["owner_pid"]<=0
                    or r.get("command") not in ("bridge","stage","deploy","mcp","isolated","application","migration","adoption")):
                uncertain+=1
                continue
            handle.seek(0)
            try:msvcrt.locking(handle.fileno(),msvcrt.LK_NBLCK,1)
            except OSError as exc:
                if exc.errno not in (errno.EACCES,errno.EDEADLK):raise
                active+=1
                adoption_active=adoption_active or r["command"]=="adoption"
            else:
                msvcrt.locking(handle.fileno(),msvcrt.LK_UNLCK,1)
                uncertain+=1
    result={"active":active,"uncertain":uncertain,"legacy":False}
    if detail:result["adoption_active"]=adoption_active
    return result

def records(root,wp):
    """Per-record view for explicit reconciliation, under the metadata lock.

    active: the launcher still holds byte zero. uncertain: a valid record
    whose launcher released it without completing. malformed: anything else.
    """
    p=marker(root)
    if not wp.existing(p):return []
    if not p.is_dir():return [{"state":"malformed","path":p,"record":None}]
    out=[]
    for f in p.iterdir():
        if not TOKEN.fullmatch(f.name) or not wp.existing(f) or not f.is_file():
            out.append({"state":"malformed","path":f,"record":None});continue
        with f.open("r+b",buffering=0) as handle:
            handle.seek(1)
            try:r=json.loads(handle.read(4097))
            except (ValueError,UnicodeError):r=None
            if (not isinstance(r,dict) or set(r)!={"token","schema","version","generation","command","owner_pid"}
                    or r.get("token")!=f.name or type(r.get("schema")) is not int or r["schema"]!=2
                    or not isinstance(r.get("version"),str) or type(r.get("generation")) is not int
                    or type(r.get("owner_pid")) is not int or r["owner_pid"]<=0
                    or r.get("command") not in ("bridge","stage","deploy","mcp","isolated","application","migration","adoption")):
                out.append({"state":"malformed","path":f,"record":r});continue
            handle.seek(0)
            try:msvcrt.locking(handle.fileno(),msvcrt.LK_NBLCK,1)
            except OSError as exc:
                if exc.errno not in (errno.EACCES,errno.EDEADLK):raise
                state="active"
            else:
                msvcrt.locking(handle.fileno(),msvcrt.LK_UNLCK,1)
                state="uncertain"
        # FILETIME of record creation bounds the owner process creation time.
        created=int((f.stat().st_birthtime+11644473600)*10_000_000)
        out.append({"state":state,"path":f,"record":r,"created_filetime":created})
    return out

@contextmanager
def metadata_lock(root,locked,timeout=10):
    """Bounded retry of acquisition only, not of the guarded operation."""
    deadline=time.monotonic()+timeout
    while True:
        cm=locked(root)
        try:cm.__enter__()
        except RuntimeError as exc:
            if str(exc)!="Installation in use" or time.monotonic()>=deadline:raise
            time.sleep(.05)
        else:break
    try:yield
    finally:cm.__exit__(None,None,None)

@contextmanager
def execution(root,wp,locked,prepare,*,exclusive=False):
    """Publish durable per-run intent before dispatch and retain uncertainty."""
    handle=None
    with metadata_lock(root,locked):
        state=inspect(root,wp,detail=True)
        if state["uncertain"]:raise RuntimeError("Interrupted execution; reconcile before mutation")
        if state.get("adoption_active") or exclusive and state["active"]:raise RuntimeError("Exclusive adoption execution busy")
        value,intent=prepare()
        directory=marker(root)
        new_directory=not wp.existing(directory)
        wp.mkdir(directory)
        token=uuid.uuid4().hex
        record=directory/token
        intent=dict(intent,schema=2,token=token,owner_pid=os.getpid())
        try:
            handle=record.open("x+b",buffering=0)
            handle.write(b"\0"+json.dumps(intent,sort_keys=True).encode("utf8"))
            os.fsync(handle.fileno())
            handle.seek(0)
            msvcrt.locking(handle.fileno(),msvcrt.LK_NBLCK,1)
        except BaseException as original:
            # Dispatch has not happened. Remove only the record we created,
            # under the metadata lock. Preserve anything of uncertain ownership.
            try:
                if handle is not None:
                    handle.close()
                    record.unlink()
                if new_directory and not any(directory.iterdir()):directory.rmdir()
            except Exception as cleanup:
                original.add_note("Incomplete lease setup cleanup: "+str(cleanup))
            raise
    completed=False
    try:
        yield (value,token) if exclusive else value
        completed=True
    finally:
        # A crashed/failed launcher leaves its record. Never infer that an
        # unleased record means a surviving subprocess has exited.
        try:
            if completed:
                with metadata_lock(root,locked):
                    handle.seek(1)
                    if json.loads(handle.read(4097))!=intent:
                        raise RuntimeError("Execution lease changed unexpectedly")
                    handle.close()
                    record.unlink()
                    if not any(directory.iterdir()):directory.rmdir()
        finally:
            if not handle.closed:handle.close()
