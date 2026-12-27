"""Stable Windows desktop update bootstrap ABI 1. Does not request WeChat/mail access."""
from __future__ import annotations
import contextlib, hashlib, io, json, os, re, sqlite3, stat, subprocess, sys, tempfile, threading, zipfile
from dataclasses import dataclass
from pathlib import Path

REPO="ghost200156/WxDotBridge"
REPO_ID=1513595932
ASSET="WxDotBridge-desktop.zip"
BASE_VERSION="0.13.0"
CAP=24*1024*1024
PUBLISHER_KEY="e55c6c604d765c58545a68c5cddfd89c74019a412c69e192ab31cbc1bb6987c5"
ABI=1
FILES=frozenset("""native_desktop.py native_demo.py desktop_backend.py desktop_state.py desktop_dialogs.py
desktop_views.py desktop_tray.py bridge.py core.py mail.py appmail.py weixin.py relay_runtime.py gmail_net.py
local_diagnostics.py task_metrics.py update_manager.py app/WxDotBridge.dll app/WxDotBridge.deps.json app/WxDotBridge.runtimeconfig.json
DESKTOP_GUIDE.md""".split())
CACHE=".wx-update"
class UpdateError(Exception): pass
def fail(code):raise UpdateError(code)
def semver(v):
    if not isinstance(v,str) or not re.fullmatch(r"(?:0|[1-9][0-9]{0,3})(?:\.(?:0|[1-9][0-9]{0,3})){2}",v):fail("version")
    return tuple(map(int,v.split(".")))
def sha(data):return hashlib.sha256(data).hexdigest()
def unique(pairs):
    out={}
    for k,v in pairs:
        if k in out:fail("duplicate")
        out[k]=v
    return out
def decoded(raw):
    if len(raw)>131072:fail("metadata")
    return json.loads(raw,object_pairs_hook=unique)
def clean(p):
    if p.resolve()!=p.absolute():fail("redirect")
    if any(q.exists() and getattr(q.lstat(),"st_file_attributes",0)&1024 for q in (p,*p.parents)):fail("redirect")
    return p
def write(p,raw):
    clean(p);p.parent.mkdir(parents=True,exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=p.parent,delete=False) as f:
        tmp=Path(f.name)
        try:f.write(raw);f.flush();os.fsync(f.fileno())
        except BaseException:tmp.unlink(missing_ok=True);raise
    try:os.replace(tmp,p)
    finally:tmp.unlink(missing_ok=True)
def put(p,obj):write(p,json.dumps(obj,ensure_ascii=True,sort_keys=True).encode())
def read(p,default):
    clean(p)
    if not p.is_file():return default
    with p.open("rb") as f:return decoded(f.read(131073))
def home_for(code):
    return code.parents[2] if code.parent.name=="slots" and code.parent.parent.name==CACHE else code
def opt_in(home):return read(home/CACHE/"policy.json",{}).get("automatic") is True
def set_policy(home,enabled):
    if type(enabled) is not bool:fail("policy")
    put(home/CACHE/"policy.json",{"automatic":enabled})
    if not enabled:clean(home/CACHE/"once.json").unlink(missing_ok=True)
def request_once(home):
    raw=read(home/CACHE/"pending.json",{})
    if not raw:fail("no_pending")
    a=asset_from(raw);put(home/CACHE/"once.json",{"digest":a.digest})
@dataclass(frozen=True)
class Asset:
    version:str
    asset_id:int
    size:int
    digest:str
# Load only the trusted base helper under a separate identity. Importing
# update_manager by its public name here would pin the root UI helper in
# sys.modules before desktop_boot chooses a verified slot.
_bootstrap_helpers=None
def _bootstrap_update_helpers():
    global _bootstrap_helpers
    if _bootstrap_helpers is None:
        import importlib.util
        path=clean(Path(__file__).absolute().parent/"update_manager.py")
        spec=importlib.util.spec_from_file_location("_wxd_bootstrap_update_helpers",path)
        module=importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        _bootstrap_helpers=module
    return _bootstrap_helpers
def github(endpoint,binary=False):
    return _bootstrap_update_helpers().github(endpoint,binary)
def inspect_release(get=github):
    r=get("")
    if r.get("full_name")!=REPO or r.get("id")!=REPO_ID or r.get("private") is not False:fail("origin")
    rel=get("/releases/latest")
    if rel.get("draft") is not False or rel.get("prerelease") is not False:fail("unstable")
    tag=rel.get("tag_name","")
    if not tag.startswith("v"):fail("version")
    v=tag[1:];semver(v)
    assets=[a for a in rel.get("assets",[]) if a.get("name")==ASSET]
    if len(assets)!=1:fail("asset")
    a=assets[0];aid=a.get("id");size=a.get("size");digest=a.get("digest","")
    if type(aid) is not int or aid<1 or type(size) is not int or not 0<size<=CAP or a.get("state")!="uploaded":fail("asset")
    if not isinstance(digest,str) or re.fullmatch(r"sha256:[0-9a-f]{64}",digest) is None:fail("digest")
    return Asset(v,aid,size,digest[7:])
def package(blob,asset):
    if len(blob)!=asset.size or len(blob)>CAP or sha(blob)!=asset.digest:fail("digest")
    with zipfile.ZipFile(io.BytesIO(blob)) as z:
        infos=z.infolist()
        if len(infos)!=len(FILES)+2 or {i.filename for i in infos}!=FILES|{"manifest.json","manifest.sig"}:fail("paths")
        if sum(i.file_size for i in infos)>CAP or any(i.flag_bits&1 or i.file_size>12*1024*1024 or
            stat.S_ISLNK(i.external_attr>>16) for i in infos):fail("size")
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
        from cryptography.exceptions import InvalidSignature
        raw=z.read("manifest.json");signature=z.read("manifest.sig")
        try:Ed25519PublicKey.from_public_bytes(bytes.fromhex(PUBLISHER_KEY)).verify(signature,raw)
        except (ValueError,InvalidSignature):fail("signature")
        manifest=decoded(raw)
        if set(manifest)!={"abi","repo_id","version","files"} or manifest["abi"]!=ABI or manifest["repo_id"]!=REPO_ID or manifest["version"]!=asset.version:fail("manifest")
        if set(manifest["files"])!=FILES:fail("paths")
        data={k:z.read(k) for k in FILES}
        if any(sha(v)!=manifest["files"][k] for k,v in data.items()):fail("file_digest")
    return data
def meta(asset):return dict(version=asset.version,asset_id=asset.asset_id,size=asset.size,digest=asset.digest)
def asset_from(d):
    a=Asset(**d);semver(a.version)
    if type(a.size) is not int or not 0<a.size<=CAP or type(a.asset_id) is not int or a.asset_id<=0 or not re.fullmatch("[0-9a-f]{64}",a.digest):fail("metadata")
    return a
def current(home):
    ptr=read(home/CACHE/"current.json",{})
    return ptr.get("current") or {}
def download(home,get=None):
    helper=_bootstrap_update_helpers()
    if get is not None:return helper.download_verified(home,get)
    window=helper.CheckWindow(home)
    try:result=helper.download_verified(home,window.guard(github))
    except helper.FetchError:raise
    except UpdateError as exc:window.block(str(exc));raise
    except Exception:window.block("release_invalid");raise
    window.checked()
    return result
def slot(home,a):return clean(home/CACHE/"slots"/a.digest)
def payload(home,a):
    p=clean(home/CACHE/(a.digest+".zip"))
    if p.stat().st_size!=a.size:fail("size")
    return package(p.read_bytes(),a)
def verify_slot(dst,data):
    clean(dst)
    if {p.relative_to(dst).as_posix() for p in dst.rglob("*") if not p.is_dir()}!=set(data):fail("slot_files")
    for name,b in data.items():
        p=clean(dst/name)
        if p.stat().st_size!=len(b) or sha(p.read_bytes())!=sha(b):fail("slot_digest")
def materialize(home,a,data):
    target=slot(home,a)
    if target.exists():verify_slot(target,data);return target
    target.parent.mkdir(parents=True,exist_ok=True)
    with tempfile.TemporaryDirectory(dir=target.parent) as tmp:
        root=Path(tmp)/"payload";root.mkdir()
        for name,raw in data.items():write(root/name,raw)
        verify_slot(root,data);root.rename(target)
    return target
def verify_current(home,metadata):
    if not metadata:return home
    a=asset_from(metadata);target=slot(home,a);verify_slot(target,payload(home,a));return target
@contextlib.contextmanager
def idle(home):
    # Read only phase counts; nonfinal/unknown work cannot be replayed. Never restore a DB.
    base=clean(home/"private-state")
    if not base.exists():yield True;return
    import msvcrt
    lk=clean(base/"instance.lock")
    with lk.open("a+b") as f:
        if f.tell()==0:f.write(b"0");f.flush()
        f.seek(0)
        try:msvcrt.locking(f.fileno(),msvcrt.LK_NBLCK,1)
        except OSError:yield False;return
        try:
            db=clean(base/"state.db")
            if db.exists():
                with contextlib.closing(sqlite3.connect(db.as_uri()+"?mode=ro",uri=True,timeout=.2)) as con:
                    if con.execute("SELECT 1 FROM jobs WHERE phase NOT IN ('done','cancelled','expired','disabled','mail_unknown','wx_unknown','wx_accepted_unconfirmed') LIMIT 1").fetchone():
                        yield False;return
            yield True
        finally:f.seek(0);msvcrt.locking(f.fileno(),msvcrt.LK_UNLCK,1)
def activate(home,probe,get=None,lock=idle):
    cache=clean(home/CACHE);record=read(cache/"pending.json",{})
    if not record:return "off"
    a=asset_from(record)
    if not opt_in(home) and read(cache/"once.json",{}).get("digest")!=a.digest:return "off"
    if semver(a.version)<=semver(current(home).get("version",BASE_VERSION)):return "latest"
    with lock(home) as ok:
        if not ok:return "busy"
        window=None
        if get is None:
            helper=_bootstrap_update_helpers()
            window=helper.CheckWindow(home)
            try:
                if inspect_release(window.guard(github))!=a:
                    put(cache/"blocked-pending.json",meta(a));fail("stale_asset")
            except helper.FetchError:raise
            except UpdateError as exc:window.block(str(exc));raise
            except Exception:window.block("release_invalid");raise
        elif inspect_release(get)!=a:fail("stale_asset")
        target=materialize(home,a,payload(home,a))
        if not probe(target):fail("probe")
        prev=current(home)
        put(cache/"current.json",{"current":meta(a),"previous":prev})
        (cache/"pending.json").unlink(missing_ok=True)
        (cache/"once.json").unlink(missing_ok=True)
        # A marker is merely presentation state; only the fresh matching
        # metadata and verified payload above can authorize activation.
        (cache/"blocked-pending.json").unlink(missing_ok=True)
        if window:window.checked()
        return "installed"
def rollback(home):
    cache=clean(home/CACHE);ptr=read(cache/"current.json",{})
    prev=ptr.get("previous") or {}
    try:verify_current(home,prev)
    except Exception:prev={}
    put(cache/"current.json",{"current":prev,"previous":{}})
    set_policy(home,False)
    return prev.get("version",BASE_VERSION)
