"""Bounded JSONL manager session and cleanup helpers for browser acceptance.

The caller retains ownership before launching, and removes only a fresh
fixture whose manager acknowledged verified shutdown and exited normally.
"""
import json
import queue
import shutil
import subprocess
import threading
import time

# CDP close (12s) + root exit (8s) + owned-process drain (20s)
# + ten seconds for acknowledgement, lease release and process cleanup.
BROWSER_SHUTDOWN_TIMEOUT = 50
RESTART_ENROLLMENT_TIMEOUT = 90

def require(condition,message):
    if not condition:raise RuntimeError(message)

class Session:
    def __init__(self,command,env,*,timeout=45,shutdown_timeout=BROWSER_SHUTDOWN_TIMEOUT):
        self.command=command;self.env=env;self.timeout=timeout;self.shutdown_timeout=shutdown_timeout
        self.process=None;self.q=queue.Queue();self.log={"commands":[]}
        self.shutdown_verified=False
    def launch(self):
        require(self.process is None,"Manager already launched")
        self.process=subprocess.Popen(self.command,stdin=subprocess.PIPE,stdout=subprocess.PIPE,
            text=True,encoding="utf8",creationflags=subprocess.CREATE_NO_WINDOW,env=self.env)
        def read():
            try:
                for line in self.process.stdout:
                    try:self.q.put(json.loads(line))
                    except ValueError:self.q.put({"malformed":True})
            finally:self.q.put(None)
        threading.Thread(target=read,daemon=True).start()
        row=self.receive()
        self.log["ready"]=row
        require(isinstance(row,dict) and row.get("ready") is True
                and type(row.get("pid")) is int and row["pid"]>0,
                "Invalid manager readiness")
        return self
    def receive(self,timeout=None):
        try:row=self.q.get(timeout=self.timeout if timeout is None else timeout)
        except queue.Empty:raise RuntimeError("Manager response timed out")
        require(isinstance(row,dict) and not row.get("malformed"),"Manager exited or emitted invalid JSON")
        return row
    def cmd(self,action,ok=True,**args):
        require(self.process is not None and self.process.poll() is None,"Manager unavailable")
        self.process.stdin.write(json.dumps({"action":action,**args})+"\n");self.process.stdin.flush()
        row=self.receive(timeout=max(self.timeout,RESTART_ENROLLMENT_TIMEOUT) if action=="enroll-restart-verified" else self.timeout)
        self.log["commands"].append({"action":action,"ok":row.get("ok"),"result":row})
        require(row.get("ok") is ok,f"Unexpected manager response for {action}: {row}")
        if ok:require(row.get("action")==action,f"Wrong response action for {action}")
        return row
    def close(self):
        if self.shutdown_verified:return
        if self.process is None:
            self.shutdown_verified=True;return
        errors=[];receipt=None;deadline=time.monotonic()+self.shutdown_timeout
        try:
            if self.process.poll() is None:
                self.process.stdin.write('{"action":"close"}\n');self.process.stdin.flush()
            # A startup timeout may leave a late readiness or command reply.
            # Only the close receipt can establish graceful shutdown.
            while time.monotonic()<deadline:
                try:row=self.q.get(timeout=max(.01,deadline-time.monotonic()))
                except queue.Empty:break
                if row is None:break
                if isinstance(row,dict) and row.get("action")=="close":
                    receipt=row;break
            self.log["commands"].append({"action":"close","ok":receipt and receipt.get("ok"),"result":receipt})
            require(receipt and receipt.get("ok") is True and receipt.get("shutdown_verified") is True,
                    "Manager shutdown receipt missing or unsuccessful")
        except Exception as exc:errors.append(str(exc))
        finally:
            # Always close stdin and wait, even if response parsing/checks fail.
            try:self.process.stdin.close()
            except Exception as exc:errors.append(str(exc))
            try:
                code=self.process.wait(timeout=max(.1,deadline-time.monotonic()))
                require(code==0,f"Manager exited with code {code}")
            except Exception as exc:errors.append(str(exc))
            if self.process.poll() is not None and self.process.stdout:
                self.process.stdout.close()
        if errors:raise RuntimeError("; ".join(errors))
        self.shutdown_verified=True

def cleanup_fixture(root,safe_to_remove,evidence,operations=(),*,remove=shutil.rmtree):
    """Record all cleanup errors without replacing the original test error."""
    errors=[]
    for operation in operations:
        try:operation()
        except Exception as exc:errors.append(str(exc))
    try:
        if safe_to_remove():
            require(not list((root/"runtime"/"edge-extension-profiles").glob("*.lock")),
                    "Browser profile lease retained")
            remove(root)
        else:errors.append("Browser shutdown unverified")
    except Exception as exc:errors.append(str(exc))
    evidence["cleanup"]=not root.exists() and not errors
    if errors:evidence["cleanupErrors"]=errors
    if root.exists():evidence["retainedRoot"]=str(root)
