"""Independent subprocess E2E: actual WPF -> verified handoff -> restart.

Test-only temporary bootstrap uses a generated Ed25519 key and local synthetic
official responses. Never copies private-state or credentials, uses no live
network, and never touches/terminates a process outside the isolated fixture.
"""
import argparse,contextlib,ctypes,hashlib,importlib.util,json,os
from pathlib import Path
import shutil,subprocess,sys,tempfile,time
from ctypes import wintypes
from unittest.mock import patch
import update_engine as u
from package_release import build
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives import serialization

ROOT=Path(__file__).resolve().parent
OLD_COMMIT="b9f4ee4f19e91ecf7c7c1db99340ff8653acf4cc"
OLD_BOOT_SHA="9dd7d91f10efa6f91d1660bfcd158dcda2a6aacd5a4cf9d966e11b4141417442"
OLD_UPDATE_SHA="6788b5df5e7f4952970abc93208c7bcccf2c3a4516c78a741a053f59a898a416"

FIXTURE_TRANSPORT=r'''
# Independent QA archive only: all requests come from fixed fixture files.
import socket as _fixture_socket
def _fixture_forbidden(*a,**k):
    raise AssertionError("QA prohibits all real network")
_fixture_socket.socket.connect=_fixture_forbidden
_fixture_socket.getaddrinfo=_fixture_forbidden
def _fixture_fetch(endpoint,binary=False):
    home=u.home_for(__import__("pathlib").Path(__file__).resolve().parent)
    fixture=home/"fixture-network"
    if endpoint=="" and not binary:
        return dict(id=u.REPO_ID,private=False,full_name=u.REPO)
    if endpoint=="/releases/latest" and not binary:
        return __import__("json").loads((fixture/"release.json").read_text("utf8"))
    if endpoint=="/releases/assets/42" and binary:
        return (fixture/"candidate.zip").read_bytes()
    raise AssertionError("unexpected fixture endpoint")
github=_fixture_fetch
def official_get():
    return _fixture_fetch
'''

FIXTURE_LISTENER=r'''
# Test-only in synthetic signed artifacts, not in production code.
def _qa_listener(action,*,emit,cancel,base,drain=None,drained=None,**kwargs):
    assert action=="run" and drain is not None
    with exclusive(base):
        emit("running",True)
        while not cancel.wait(.025):
            if drain.is_set():
                drained.set()
                return
            if (base.parent/"fixture-network"/"shutdown").exists():
                return
backend.action=_qa_listener
_qa_read=Session.read
def _qa_session_read(self,category):
    value=_qa_read(self,category)
    if (self.base.parent/"fixture-network"/"shutdown").exists() and not self.active and self.window is not None:
        import System
        self.window.Dispatcher.BeginInvoke(System.Action(self.window.Close))
    return value
Session.read=_qa_session_read
'''

def sha(data):return hashlib.sha256(data).hexdigest()
def wait_until(predicate,seconds=60):
    deadline=time.monotonic()+seconds
    while time.monotonic()<deadline:
        val=predicate()
        if val:return val
        time.sleep(.20)
    raise AssertionError("timeout waiting for fixture state")

def close_fixture_window(pid,*,children=False):
    """Graceful WM_CLOSE only, to a verified live PID from this test subprocess."""
    user=ctypes.windll.user32
    found=[]
    cb_type=ctypes.WINFUNCTYPE(wintypes.BOOL,wintypes.HWND,wintypes.LPARAM)
    @cb_type
    def visit(hwnd,unused):
        owner=wintypes.DWORD()
        user.GetWindowThreadProcessId(hwnd,ctypes.byref(owner))
        from update_manager import _spawned_pid
        if (owner.value==pid or (children and _spawned_pid(owner.value,pid))) and user.IsWindowVisible(hwnd) and user.GetWindow(hwnd,4)==0:
            found.append(hwnd)
        return True
    user.EnumWindows(visit,0)
    for hwnd in found:
        user.PostMessageW(hwnd,0x10,0,0)
    return bool(found)

def process_exited(pid):
    k=ctypes.WinDLL("kernel32",use_last_error=True)
    k.OpenProcess.argtypes=[wintypes.DWORD,wintypes.BOOL,wintypes.DWORD]
    k.OpenProcess.restype=wintypes.HANDLE
    k.WaitForSingleObject.argtypes=[wintypes.HANDLE,wintypes.DWORD]
    k.CloseHandle.argtypes=[wintypes.HANDLE]
    p=k.OpenProcess(0x100000,False,pid)
    if not p:return ctypes.get_last_error()==87
    try:return k.WaitForSingleObject(p,0)==0
    finally:k.CloseHandle(p)

def run(venv,active=False):
    # A clean fixture home whose only .venv material is the development runtime.
    # The source venv cannot be read from the real installation.
    home=Path(tempfile.mkdtemp(prefix="wxd-v014-e2e-")).resolve()
    active_pids=set()
    try:
        shutil.copytree(venv,home/".venv",ignore=shutil.ignore_patterns("__pycache__"))
        for file,expected in (("desktop_boot.py",OLD_BOOT_SHA),("update_engine.py",OLD_UPDATE_SHA)):
            raw=subprocess.check_output(["git","show",OLD_COMMIT+":"+file],cwd=ROOT)
            assert sha(raw)==expected,(file,"source changed")
            (home/file).write_bytes(raw)
        signer=Ed25519PrivateKey.generate()
        pub=signer.public_key().public_bytes(serialization.Encoding.Raw,serialization.PublicFormat.Raw).hex()
        # Only the disposable fixture bootstrap accepts this generated key.
        raw=(home/"update_engine.py").read_bytes()
        assert raw.count(u.PUBLISHER_KEY.encode())==1
        (home/"update_engine.py").write_bytes(raw.replace(u.PUBLISHER_KEY.encode(),pub.encode(),1))
        fixture=home/"fixture-network";fixture.mkdir()
        src=home/"fixture-source"
        for file in u.FILES:
            dst=src/file;dst.parent.mkdir(parents=True,exist_ok=True)
            shutil.copyfile(ROOT/file,dst)
        signed=src/"update_manager.py"
        with signed.open("a",encoding="utf8") as stream:stream.write(FIXTURE_TRANSPORT)
        if active:
            with (src/"native_desktop.py").open("a",encoding="utf8") as stream:stream.write(FIXTURE_LISTENER)
        # Entire archive uses the real production file allowlist and manifest rules.
        with patch.object(u,"PUBLISHER_KEY",pub):
            first=build(src,"0.14.0",signer)
            candidate=build(src,"0.14.1",signer)
            a=u.Asset("0.14.0",41,len(first),u.sha(first))
            u.write(home/u.CACHE/(a.digest+".zip"),first)
            slot=u.materialize(home,a,u.payload(home,a))
            u.put(home/u.CACHE/"current.json",dict(current=u.meta(a),previous={}))
            u.verify_current(home,u.current(home))
        (fixture/"candidate.zip").write_bytes(candidate)
        meta=dict(tag_name="v0.14.1",draft=False,prerelease=False,
                  assets=[dict(name=u.ASSET,state="uploaded",id=42,size=len(candidate),digest="sha256:"+u.sha(candidate))])
        (fixture/"release.json").write_text(json.dumps(meta),encoding="utf8")
        # Isolated synthetic private-state: only encrypted test values; verify
        # actual DB bytes and cursor untouched across both real WPF processes.
        import desktop_backend as backend
        from bridge import exclusive,dpapi
        base=home/"private-state";base.mkdir()
        cfg=base/"config.json"
        cfg.write_text(json.dumps({"owner_email":"fixture@gmail.com","dot_email":"sample@fixture.dotmail.com"}),encoding="utf8")
        with exclusive(base):
            db=backend.Store(base/"state.db",*dpapi())
            with db.tx():
                db.put("cursor","fixture-cursor")
                db.put("mail_transport","app-password")
                db.put("gmail_app_password","SYNTHETIC")
                db.put("wx_binding","SYNTHETIC")
                db.put("chat_policy","natural")
                db.put("enabled","yes")
                db.c.execute("INSERT INTO jobs(rid,dedup,created,phase) VALUES(?,?,?,?)",("a"*32,"fixture-unknown",1000,"mail_unknown"))
            db.c.close()
        before=(base/"state.db").read_bytes();config_before=cfg.read_bytes()
        # Root original bootstrap does not see a pending candidate on first open.
        # Signed running slot fetches it after its own WPF state reads.
        u.set_policy(home,True)
        py=home/".venv"/"Scripts"/"pythonw.exe"
        p=subprocess.Popen([str(py),"-E","-B",str(home/"desktop_boot.py")]+(["--start-listener"] if active else []),
                           cwd=home,stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,
                           stderr=subprocess.DEVNULL,creationflags=subprocess.CREATE_NO_WINDOW)
        active_pids.add(p.pid)
        def installed():
            j=u.read(home/u.CACHE/"install-journal.json",{})
            if type(j.get("pid")) is int:active_pids.add(j["pid"])
            phase=j.get("phase")
            if phase in ("failed","deferred","rollback","unverified"):raise AssertionError((phase,j.get("reason")))
            return j if phase=="healthy" else None
        journal=wait_until(installed,90)
        assert p.wait(5)==0 and u.current(home)["version"]=="0.14.1"
        assert journal["pid"]!=p.pid and journal["pid"] in active_pids
        assert not process_exited(journal["pid"])
        ack=u.read(home/u.CACHE/"install-health.json",{})
        from update_manager import _spawned_pid
        assert _spawned_pid(ack.get("pid"),journal["pid"])
        active_pids.add(ack["pid"])
        assert not (home/u.CACHE/"pending.json").exists()
        assert (base/"state.db").read_bytes()==before and cfg.read_bytes()==config_before
        assert ack.get("listening") is active # Restore only the prior running state.
        assert journal["resume"] is active
        assert backend.busy(base) is active # Actual old listener lock released, new listener owns it iff resumed.
        with patch.object(u,"PUBLISHER_KEY",pub):
            u.verify_current(home,u.current(home))
        print(f"PASS actual old bootstrap + real WPF automatic download, graceful exit, detached worker and restart-ready ACK; listening={active}, listener_lock={backend.busy(base)}, DB/config bytes unchanged. Test-only release key and local HTTP fixture.",flush=True)
    finally:
        # Never kill a process; close only our exact known test windows.
        if active and (home/"fixture-network").is_dir():
            (home/"fixture-network"/"shutdown").write_text("fixture-only",encoding="utf8")
            time.sleep(1.2)
        for pid in active_pids:
            if process_exited(pid):continue
            close_fixture_window(pid,children=True)
        deadline=time.monotonic()+12
        while time.monotonic()<deadline and any(not process_exited(pid) for pid in active_pids):
            time.sleep(.2)
        if all(process_exited(pid) for pid in active_pids):
            shutil.rmtree(home)
        else:
            print("Fixture window remains; not killing it or deleting its isolated directory.",flush=True)

if __name__=="__main__":
    p=argparse.ArgumentParser()
    p.add_argument("--dev-venv",required=True,type=Path)
    p.add_argument("--active","--resume",action="store_true",help="simulate a listener with real lock; all network replaced")
    args=p.parse_args()
    run(args.dev_venv.resolve(),args.active)
