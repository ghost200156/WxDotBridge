"""Manual one-time v0.8 -> signed desktop slots, preserving the existing installation and state."""
import argparse,contextlib,os,subprocess,sys
from pathlib import Path
import update_engine as u
PIN=u.Asset("0.9.1",951600476,207259,"7f598e9e08ca4c04bef0dfc70b672e759713ab8fd5b12e8a3fc5e6ab9f935139")
OLD="4fe68491a4e0242961063ef8c01ba39a8fe2cd15d91a420637a801a1ba0a3959"
BOOTSTRAP={"desktop_boot.py":"9dd7d91f10efa6f91d1660bfcd158dcda2a6aacd5a4cf9d966e11b4141417442","update_engine.py":"6788b5df5e7f4952970abc93208c7bcccf2c3a4516c78a741a053f59a898a416"}
SHIM=b'if __name__=="__main__":\n    from desktop_boot import main as boot\n    raise SystemExit(boot())\n'
def checked(n,raw,digest):
    if u.sha(raw)!=digest:u.fail("unknown_source:"+n)
    return raw
def bootfiles():
    root=Path(__file__).resolve().parent
    out={}
    for n,d in BOOTSTRAP.items():
        raw=(root/n).read_bytes()
        if u.sha(raw)!=d:
            raw=subprocess.check_output(["git","show","b9f4ee4f19e91ecf7c7c1db99340ff8653acf4cc:"+n],cwd=root)
        checked(n,raw,d)
        if n=="update_engine.py":raw=raw.replace(b'BASE_VERSION="0.9.1"',b'BASE_VERSION="0.8.0"',1)
        out[n]=raw
    return out
def bundle(local):
    if local:
        if local.stat().st_size!=PIN.size:u.fail("invalid_size")
        b=local.read_bytes()
    else:
        r=u.github("")
        if r.get("full_name")!=u.REPO or r.get("id")!=u.REPO_ID or r.get("private") is not False:u.fail("origin")
        b=u.github("/releases/assets/"+str(PIN.asset_id),True)
    return b,u.package(b,PIN)
@contextlib.contextmanager
def both_guards(home):
    # Reserve both the original WPF instance name and the new bootstrap guard.
    import win32api,win32event,winerror
    from desktop_boot import desktop_guard_name
    handles=[]
    try:
        for name in (desktop_guard_name(home)+"-BootABI1",desktop_guard_name(home)):
            h=win32event.CreateMutex(None,False,name);handles.append(h)
            if win32api.GetLastError()==winerror.ERROR_ALREADY_EXISTS:u.fail("desktop_still_open")
        yield
    finally:
        for h in reversed(handles):h.Close()
def local_v08(home):
    home=u.clean(home);base=u.clean(home/"private-state")
    if not all(u.clean(base/x).is_file() for x in ("config.json","state.db","instance.lock")):u.fail("expected_existing_installation")
    if (home/"WXD_UPGRADE_IN_PROGRESS.json").exists():u.fail("legacy_migration_pending")
    path=u.clean(home/"native_desktop.py");entry=path.read_bytes()
    raw=entry[len(SHIM):] if entry.startswith(SHIM) else entry
    checked("v0.8 native entry",raw,OLD)
    return path,raw
def run(home,local,apply,python=None):
    home=u.clean(Path(home).absolute())
    if home==Path(__file__).resolve().parent:u.fail("not_a_v08_target")
    entry,original=local_v08(home);files=bootfiles();blob,data=bundle(local)
    py=Path(python) if python else u.clean(home/".venv"/"Scripts"/"python.exe")
    subprocess.run([str(py),"-E","-B","-c","import win32api, pythonnet; from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey"],cwd=home,check=True,timeout=20,creationflags=subprocess.CREATE_NO_WINDOW)
    cache=u.clean(home/u.CACHE)
    if cache.exists():
        marker=u.clean(cache/"v08-source-backup.py")
        if not marker.is_file() or u.sha(marker.read_bytes())!=OLD:u.fail("unrecognized_update_cache")
        pointer=u.current(home)
        if pointer and pointer!=u.meta(PIN):u.fail("another_release_selected")
    for n,raw in files.items():
        p=u.clean(home/n)
        if p.exists() and p.read_bytes()!=raw:u.fail("existing_bootstrap_conflict:"+n)
    if not apply:
        print("CHECK OK: exact v0.8 source, signed v0.9.1 package, existing state path and interpreter. No changes; no idle claim.")
        return
    with both_guards(home),u.idle(home) as ready:
        if not ready:u.fail("listener_or_queue_busy")
        entry,original=local_v08(home)
        def immutable(p,raw):
            p=u.clean(p)
            if p.exists():
                if p.read_bytes()!=raw:u.fail("existing_file_conflict")
            else:u.write(p,raw)
        immutable(cache/"v08-source-backup.py",original)
        for n,raw in files.items():immutable(home/n,raw)
        immutable(cache/(PIN.digest+".zip"),blob);target=u.materialize(home,PIN,data)
        subprocess.run([str(py),"-E","-B",str(home/"desktop_boot.py"),"--probe-slot",target.name],cwd=home,check=True,timeout=35,creationflags=subprocess.CREATE_NO_WINDOW)
        # If interrupted before the final atomic rename, the unmodified v0.8 entry still opens directly.
        # Existing main() below the shim remains importable as the bootstrap's genuine v0.8 fallback.
        u.put(cache/"current.json",{"current":u.meta(PIN),"previous":{}})
        if not entry.read_bytes().startswith(SHIM):u.write(entry,SHIM+original)
    print("MIGRATED: old startup target and private-state retained. Open the normal shortcut once. No listener started.")
def main():
    p=argparse.ArgumentParser();p.add_argument("--target",type=Path,required=True)
    p.add_argument("--package",type=Path,help="optional local signed v0.9.1 release ZIP")
    mode=p.add_mutually_exclusive_group(required=True);mode.add_argument("--check",action="store_true");mode.add_argument("--apply",action="store_true")
    a=p.parse_args()
    try:run(a.target,a.package,a.apply)
    except (OSError,ValueError,u.UpdateError,subprocess.SubprocessError) as e:
        code=str(e) if isinstance(e,u.UpdateError) else type(e).__name__
        print("NOT MIGRATED:",code,file=sys.stderr);return 2
    return 0
if __name__=="__main__":raise SystemExit(main())
