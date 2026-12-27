"""Stable desktop entry; source is selected before importing any transport module."""
import contextlib, hashlib, os, subprocess, sys
from pathlib import Path
import update_engine as u
HOME=Path(__file__).resolve().parent
def probe(target):
    args=[sys.executable,"-E","-B",str(HOME/"desktop_boot.py"),"--probe-slot",target.name]
    try:return subprocess.run(args,cwd=HOME,stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,timeout=25,creationflags=subprocess.CREATE_NO_WINDOW).returncode==0
    except (OSError,subprocess.TimeoutExpired):return False
def use(target):
    sys.path.insert(0,str(target))
    import native_desktop as nd
    if Path(nd.__file__).resolve().parent!=target:u.fail("module_origin")
    return nd
def desktop_guard_name(home):
    return "Local\\WxDotBridgeDesktop-"+hashlib.sha256(str(home).lower().encode()).hexdigest()[:16]
@contextlib.contextmanager
def guard(home):
    # Bootstrap holds the guard across release selection and the entire desktop lifetime.
    import win32api,win32event,winerror
    name=desktop_guard_name(home)
    handle=win32event.CreateMutex(None,False,name+"-BootABI1")
    try:
        if win32api.GetLastError()==winerror.ERROR_ALREADY_EXISTS:yield False;return
        old=win32event.CreateMutex(None,False,name)
        try:already=win32api.GetLastError()==winerror.ERROR_ALREADY_EXISTS
        finally:old.Close()
        yield not already
    finally:handle.Close()
def main():
    args=sys.argv[1:]
    if args[:1]==["--probe-slot"]:
        if len(args)!=2 or len(args[1])!=64 or any(c not in "0123456789abcdef" for c in args[1]):return 2
        target=u.clean(HOME/u.CACHE/"slots"/args[1])
        nd=use(target)
        from appmail import AppMail
        from relay_runtime import __name__ as runtime
        from weixin import __name__ as transport
        nd.load_ui()
        return 0
    if args in (["--smoke-test"],["--demo"]):
        target=u.verify_current(HOME,u.current(HOME));return use(target).main()
    with guard(HOME) as ok:
        if not ok:return 1
        try:
            if args==["--rollback"]:
                with u.idle(HOME) as ready:
                    if not ready:return 3
                    u.rollback(HOME);return 0
            if args not in ([],["--start-listener"],["--start-listener","--enable-natural-chat"]):return 2
            try:u.activate(HOME,probe)
            except Exception:
                # Offline/denied/invalid package: retain last known-good build.
                pass
            try:target=u.verify_current(HOME,u.current(HOME))
            except Exception:
                u.rollback(HOME)
                target=u.verify_current(HOME,u.current(HOME))
            try:return use(target).main()
            except Exception:
                # Never rerun a failed live action. Only select previous source for NEXT start.
                if target!=HOME:u.rollback(HOME)
                raise
        except (OSError,ValueError,u.UpdateError):return 2
if __name__=="__main__":raise SystemExit(main())
