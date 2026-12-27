"""Exercise first-time retrofit on an invented v0.8 tree. No production, Gmail or WeChat calls."""
from pathlib import Path
import contextlib,hashlib,sqlite3,subprocess,sys,tempfile
from unittest.mock import patch
import first_upgrade as f
import update_engine as u
from desktop_boot import guard
def main():
    root=Path(__file__).resolve().parent;blob=root/"dist"/u.ASSET
    b=blob.read_bytes();u.package(b,f.PIN)
    with tempfile.TemporaryDirectory(prefix=".v08-example-",dir=root) as tmp:
        h=Path(tmp);p=h/"native_desktop.py";old=subprocess.check_output(["git","show","v0.8.0:native_desktop.py"],cwd=root)
        # Build an actual untouched old WPF fallback from the original tagged sources, no live installation.
        native_sources=sorted({n for n in u.FILES if not n.startswith("app/") and n!="update_manager.py"})
        wpf=["Desktop/"+n for n in ("WxDotBridge.csproj","Launcher.cs","State.cs","Shell.xaml","Shell.xaml.cs","Scenery.xaml",
            "Scenery.xaml.cs","Theme.xaml","app.manifest","bridge.ico","Audit.cs","Prompts.cs")]
        for n in native_sources+wpf:
            dst=h/n;dst.parent.mkdir(exist_ok=True,parents=True);dst.write_bytes(subprocess.check_output(["git","show","v0.8.0:"+n],cwd=root))
        subprocess.run(["dotnet","publish",str(h/"Desktop"/"WxDotBridge.csproj"),"-c","Release","-o",str(h/"app"),"--nologo"],cwd=h,check=True,timeout=90)
        assert p.read_bytes()==old
        state=h/"private-state";state.mkdir();(state/"instance.lock").write_bytes(b"0")
        (state/"config.json").write_text('{"synthetic_only":true}')
        db=state/"state.db"
        with contextlib.closing(sqlite3.connect(db)) as con:con.executescript("CREATE TABLE jobs(phase TEXT);INSERT INTO jobs VALUES('mailed');CREATE TABLE meta(k,v);INSERT INTO meta VALUES('cursor','fixture');")
        def go(apply):return f.run(h,blob,apply,sys.executable)
        before=db.read_bytes();go(False);assert p.read_bytes()==old and not (h/u.CACHE).exists() and db.read_bytes()==before
        for mutex in (True,False):
            ctx=guard(h) if mutex else contextlib.nullcontext()
            with ctx:
                try:go(True)
                except u.UpdateError as exc:assert str(exc)==("desktop_still_open" if mutex else "listener_or_queue_busy")
                else:raise AssertionError("busy install")
        assert p.read_bytes()==old and db.read_bytes()==before
        with contextlib.closing(sqlite3.connect(db)) as con:con.executescript("UPDATE jobs SET phase='wx_unknown'; UPDATE meta SET v='fixture-next';")
        before=db.read_bytes();go(True)
        assert p.read_bytes()==f.SHIM+old and u.current(h)==u.meta(f.PIN) and db.read_bytes()==before
        # Launch precisely the stable native_desktop.py path used by previous logon shortcuts, in offline smoke mode.
        cmd=[sys.executable,"-B","-E",str(p),"--smoke-test"]
        subprocess.run(cmd,cwd=h,timeout=60,check=True)
        assert db.read_bytes()==before
        subprocess.run([sys.executable,"-B","-E",str(h/"desktop_boot.py"),"--rollback"],cwd=h,timeout=15,check=True)
        assert not u.current(h) and db.read_bytes()==before
        subprocess.run(cmd,cwd=h,timeout=60,check=True)  # recovered original v0.8 WPF and stable entry
        assert db.read_bytes()==before
        assert f.SHIM+old==p.read_bytes() and f.OLD==u.sha((h/u.CACHE/"v08-source-backup.py").read_bytes())
    print("PASS stock v0.8 stable entry, no-op check, open desktop/busy queue refusal, signed v0.9.1 WPF boot, code-only rollback; synthetic state byte-identical")
if __name__=="__main__":main()
