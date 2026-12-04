"""Create a deterministic source release ZIP from an exact committed Git tree."""
import argparse
import hashlib
import io
import json
from pathlib import Path, PurePosixPath
import re
import subprocess
import sys
import zipfile

ROOT=Path(__file__).resolve().parents[1]
TOP={"README.md","LICENSE","SECURITY.md","CONTRIBUTING.md","ROADMAP.md",
     "CHANGELOG.md","extensionops.py",".gitignore",".gitattributes"}
PREFIXES=("src/","docs/","scripts/","tests/",".github/workflows/")
EXTENSIONS={".py",".ps1",".js",".cjs",".cs",".md",".yml",".yaml",".json",".txt"}
def git(*args):
    return subprocess.check_output(["git","-C",str(ROOT),*args],timeout=60)
def allowed(name):
    p=PurePosixPath(name)
    return (not p.is_absolute() and ".." not in p.parts and "\\" not in name and
            (name in TOP or (name.startswith(PREFIXES) and p.suffix in EXTENSIONS)) and
            not any(part in ("__pycache__","channels","deployments","build","dist","local-state",".env") for part in p.parts))
def build(commit,version):
    if not re.fullmatch(r"[a-f0-9]{40}",commit) or not re.fullmatch(r"\d+\.\d+\.\d+(?:-[a-z0-9.]+)?",version):
        raise RuntimeError("Exact commit and version required")
    if git("rev-parse",commit+"^{commit}").decode().strip()!=commit:
        raise RuntimeError("Commit identity mismatch")
    rows=git("ls-tree","-rz",commit).split(b"\0")
    files={}
    for row in rows:
        if not row:continue
        meta,name=row.split(b"\t",1)
        mode,kind,oid=meta.decode("ascii").split()
        name=name.decode("utf8")
        if mode!="100644" and mode!="100755":raise RuntimeError("Non-regular tracked entry: "+name)
        if kind!="blob" or not allowed(name):raise RuntimeError("Unapproved tracked entry: "+name)
        files[name]=git("cat-file","blob",oid)
    hashes={name:hashlib.sha256(data).hexdigest() for name,data in sorted(files.items())}
    files["RELEASE-MANIFEST.json"]=(json.dumps({"version":version,"commit":commit,"files":hashes},sort_keys=True,indent=2)+"\n").encode()
    output=io.BytesIO()
    with zipfile.ZipFile(output,"w",compression=zipfile.ZIP_STORED) as archive:
        for name,data in sorted(files.items()):
            item=zipfile.ZipInfo("ExtensionOps-"+version+"/"+name,(1980,1,1,0,0,0))
            item.create_system=3
            item.external_attr=0o100644<<16
            item.compress_type=zipfile.ZIP_STORED
            archive.writestr(item,data)
    return output.getvalue()
def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--commit",required=True)
    p.add_argument("--version",required=True)
    a=p.parse_args()
    data=build(a.commit,a.version)
    dest=ROOT/"build"/("ExtensionOps-"+a.version+"-source.zip")
    dest.parent.mkdir(exist_ok=True)
    # Never overwrite a different artifact bearing the same release name.
    if dest.exists():
        if dest.read_bytes()!=data:raise RuntimeError("Version artifact collision")
    else:
        with dest.open("xb") as f:f.write(data)
    sha=hashlib.sha256(data).hexdigest()
    checksum=dest.with_suffix(".zip.sha256")
    expected=sha+"  "+dest.name+"\n"
    if checksum.exists():
        if checksum.read_text(encoding="ascii")!=expected:raise RuntimeError("Checksum collision")
    else:checksum.write_text(expected,encoding="ascii",newline="\n")
    print(json.dumps({"version":a.version,"commit":a.commit,"sha256":sha,"bytes":len(data),"archive":str(dest)}))
    return 0
if __name__=="__main__":
    sys.exit(main())
