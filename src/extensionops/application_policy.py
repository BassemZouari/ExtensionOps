"""Conservative artifact-declared application storage compatibility.

Declarations are reviewed application claims, not inferred runtime guarantees.
Ordinary staging does not implement a storage migration.
"""
import re
import bridge as b
import windows_paths as wp

NAME="extensionops-lifecycle.json"
FORMAT=re.compile(r"[a-zA-Z0-9._-]{1,80}")

def read(folder):
    p=folder/NAME
    if not wp.existing(p):return None
    obj=b.read(p)
    b.require(isinstance(obj,dict) and set(obj)=={"schema","storage_format","activation"} and
              type(obj["schema"]) is int and obj["schema"]==1 and
              isinstance(obj["storage_format"],str) and FORMAT.fullmatch(obj["storage_format"]) and
              obj["activation"] in ("ordinary","migration"),"Invalid application lifecycle declaration")
    return obj

def ordinary(old,new):
    candidate=read(new)
    previous=read(old) if old is not None else None
    b.require(candidate is None or candidate["activation"]=="ordinary",
              "Application migration requires coordinated activation; ordinary stage refused")
    if previous is not None:
        b.require(candidate is not None and previous["storage_format"]==candidate["storage_format"],
                  "Application storage compatibility unknown or changed; ordinary stage refused")
    # A declaration on an initial/previously undeclared artifact is a project
    # assertion that this update retains compatibility with its predecessor.
    return candidate

def rollback(old,new):
    a=read(old);c=read(new)
    b.require(c is None or c["activation"]=="ordinary","Incompatible application rollback refused")
    if a is not None or c is not None:
        b.require(a is not None and c is not None and a["storage_format"]==c["storage_format"],
                  "Incompatible application rollback refused")
