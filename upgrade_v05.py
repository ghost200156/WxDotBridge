"""Opt-in local source upgrader. No network, no auth/state migration, no auto run."""
from __future__ import annotations
import argparse, contextlib, datetime, hashlib, json, os, pathlib, re, shutil, tempfile, uuid

HERE=pathlib.Path(__file__).resolve().parent
TARGET=pathlib.Path(r".\example-legacy-install")
SAFE_NAME=re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,100}\.(?:py|md|cmd|json|txt)")
HEX=re.compile(r"[0-9a-f]{64}")
MARKER="WXD_UPGRADE_IN_PROGRESS.json"

class UpdateError(Exception):pass

def linked(path):
    try:return path.is_symlink() or bool(getattr(path.lstat(),"st_file_attributes",0)&0x400)
    except OSError:return True
def present(path):
    # Broken links/junctions are still occupied paths, never blank destinations.
    return os.path.lexists(path)
def plain(path):
    return present(path) and path.is_file() and not linked(path)
def clean_dir(path):
    if not path.is_dir():raise UpdateError("directory_missing")
    for p in (path,*path.parents):
        if linked(p):raise UpdateError("linked_directory_refused")
    return path.resolve()
def sha(path):
    with path.open("rb") as f:return hashlib.file_digest(f,"sha256").hexdigest()
def check_map(value):
    if not isinstance(value,dict) or not value or len(value)>100:raise UpdateError("bad_manifest")
    for name,digest in value.items():
        if not isinstance(name,str) or not SAFE_NAME.fullmatch(name) or name in (MARKER,"private-state","config.json","client_secret.json","state.db") or not isinstance(digest,str) or not HEX.fullmatch(digest):
            raise UpdateError("unsafe_manifest_entry")
    return value
def manifest(source):
    path=source/"SOURCE_MANIFEST.json"
    if not plain(path) or path.stat().st_size>100_000:raise UpdateError("manifest_missing")
    try:
        m=json.loads(path.read_text(encoding="utf-8-sig"))
        if m.get("version")!="0.5.0":raise UpdateError("unexpected_release")
        new=check_map(m["files"])
        bases=m["bases"]
        if not isinstance(bases,dict) or set(bases)!={"legacy","v0.3.0","v0.4.0"}:raise UpdateError("bad_upgrade_bases")
        old_maps={k:check_map(v) for k,v in bases.items()}
        if any(not set(v)<=set(new) for v in old_maps.values()):raise UpdateError("source_removal_refused")
        return old_maps,new
    except (ValueError,KeyError,TypeError):raise UpdateError("bad_manifest") from None

def require_hash(path,digest):
    if not plain(path) or sha(path)!=digest:raise UpdateError("source_hash_changed")

def preflight(source,target,old,new):
    source,target=clean_dir(source),clean_dir(target)
    if source==target or source.is_relative_to(target) or target.is_relative_to(source):
        raise UpdateError("source_target_overlap")
    if present(target/MARKER):raise UpdateError("interrupted_upgrade_check_backup")
    for name,digest in new.items():require_hash(source/name,digest)
    if all(plain(target/name) and sha(target/name)==digest for name,digest in new.items()):
        return "already_current"
    for name,digest in old.items():require_hash(target/name,digest)
    for name in set(new)-set(old):
        if present(target/name):raise UpdateError("new_file_conflict")
    return "ready"

def select_base(source,target,bases,new):
    # Exact full source profile. Prior releases are optional, not prerequisites.
    source,target=clean_dir(source),clean_dir(target)
    if source==target or source.is_relative_to(target) or target.is_relative_to(source):
        raise UpdateError("source_target_overlap")
    if present(target/MARKER):raise UpdateError("interrupted_upgrade_check_backup")
    for name,digest in new.items():require_hash(source/name,digest)
    if all(plain(target/name) and sha(target/name)==digest for name,digest in new.items()):
        return None
    candidates=[]
    for label,old in bases.items():
        if all(plain(target/name) and sha(target/name)==digest for name,digest in old.items()) and all(not present(target/name) for name in set(new)-set(old)):
            candidates.append(label)
    if len(candidates)!=1:raise UpdateError("source_hash_or_new_file_conflict")
    return candidates[0]


@contextlib.contextmanager
def exclusive_install(target):
    # Protect the existing desktop single-instance mutex and the CLI's exact
    # lock file. The SQLite database and all credential contents remain unopened.
    import msvcrt,win32api,win32event,winerror
    name="Local\\WxDotBridgeDesktop-"+hashlib.sha256(str(target.resolve()).lower().encode()).hexdigest()[:16]
    mutex=win32event.CreateMutex(None,False,name)
    if win32api.GetLastError()==winerror.ERROR_ALREADY_EXISTS:
        mutex.Close();raise UpdateError("close_existing_desktop_first")
    lockfile=target/"private-state"/"instance.lock"
    try:
        if not plain(lockfile) or lockfile.stat().st_size<1:
            # Do not create/change a production auth or state directory.
            raise UpdateError("existing_connector_lock_not_verifiable")
        clean_dir(lockfile.parent)
        with lockfile.open("r+b") as f:
            try:msvcrt.locking(f.fileno(),msvcrt.LK_NBLCK,1)
            except OSError:raise UpdateError("stop_existing_listener_first") from None
            try:yield
            finally:
                f.seek(0);msvcrt.locking(f.fileno(),msvcrt.LK_UNLCK,1)
    finally:mutex.Close()

def prepared_copy(source,folder,name,digest):
    # Prepare and flush the new file before replacing an old source.
    fd,tmp=tempfile.mkstemp(prefix=".wxd-v05-",suffix=".tmp",dir=folder)
    p=pathlib.Path(tmp)
    try:
        with os.fdopen(fd,"wb") as out,source.open("rb") as inp:
            shutil.copyfileobj(inp,out,128*1024);out.flush();os.fsync(out.fileno())
        require_hash(p,digest)
        return p
    except BaseException:
        p.unlink(missing_ok=True);raise

def publish_marker(plan,payload):
    """Flush a complete marker before publishing it atomically, without overwrite.

    Power/process loss while writing the temporary file cannot expose a torn
    recovery marker. No source destination has changed before publication.
    An interrupted publish after the atomic rename is recognized by bytes.
    """
    fd,name=tempfile.mkstemp(prefix=".wxd-v05-marker-",suffix=".tmp",dir=plan.parent)
    tmp=pathlib.Path(name)
    try:
        with os.fdopen(fd,"wb") as f:
            f.write(payload);f.flush();os.fsync(f.fileno())
        if not plain(tmp) or tmp.stat().st_size!=len(payload) or tmp.read_bytes()!=payload:
            raise UpdateError("marker_verification_failed")
        if os.name=="nt":
            # On Windows os.rename raises FileExistsError if destination exists.
            os.rename(tmp,plan)
        else:
            os.link(tmp,plan)
    finally:
        tmp.unlink(missing_ok=True)

def apply_release(source,target,old,new,base_version):
    # Called only under exclusive_install. Each backup is source-only.
    source,target=clean_dir(source),clean_dir(target)
    if preflight(source,target,old,new)=="already_current":return None
    suffix=datetime.datetime.now().strftime("%Y%m%d-%H%M%S")+"-"+uuid.uuid4().hex[:6]
    backup=target.parent/(target.name+"-source-backup-"+suffix)
    backup.mkdir(exist_ok=False)
    for name,digest in old.items():
        require_hash(target/name,digest)
        tmp=prepared_copy(target/name,backup,name,digest)
        try:os.replace(tmp,backup/name)
        finally:tmp.unlink(missing_ok=True)
        require_hash(backup/name,digest)
    # Full reversible source backup exists even if another write fails.
    plan=target/MARKER
    changed=[];prepared={};marker_owned=False;marker_bytes=None
    try:
        for name,digest in new.items():
            if name not in old or old[name]!=digest:
                prepared[name]=prepared_copy(source/name,target,name,digest)
        marker_bytes=json.dumps({"version":"0.5.0","source_backup":backup.name,"base_version":base_version,"manifest_sha256":sha(source/"SOURCE_MANIFEST.json"),"files_to_replace":sorted(prepared)},ensure_ascii=True,sort_keys=True).encode("utf8")
        publish_marker(plan,marker_bytes)
        marker_owned=True
        # Source files are replaced only while both locks are held. Install
        # launchers first; new launchers refuse to run if a crash leaves marker.
        order=sorted(prepared,key=lambda n:(0 if n.endswith(".cmd") else 1,n))
        for name in order:
            dest=target/name
            if name in old:require_hash(dest,old[name])
            elif present(dest):raise UpdateError("new_file_conflict")
            os.replace(prepared[name],dest)
            changed.append(name)
            require_hash(dest,new[name])
        for name,digest in new.items():require_hash(target/name,digest)
        plan.unlink()
        return backup
    except BaseException:
        incomplete=False
        # Recover by hash, not merely the in-memory list of successful calls.
        # A replacement can finish immediately before interruption/exception;
        # scan every planned destination before clearing the crash marker.
        # Publication might complete just before an interrupt; only an
        # exact marker belonging to this operation is eligible for rollback.
        if not marker_owned and marker_bytes is not None and plain(plan):
            try:marker_owned=plan.stat().st_size==len(marker_bytes) and plan.read_bytes()==marker_bytes
            except OSError:marker_owned=False
        if marker_owned:
            for name in reversed(sorted(prepared)):
                dest=target/name
                try:
                    if name in old and plain(dest) and sha(dest)==old[name]:
                        continue
                    if name not in old and not present(dest):
                        continue
                    require_hash(dest,new[name])
                    if name in old:
                        rollback=prepared_copy(backup/name,target,name,old[name])
                        try:os.replace(rollback,dest)
                        finally:rollback.unlink(missing_ok=True)
                        require_hash(dest,old[name])
                    else:
                        # Only the exact file this installer just created.
                        dest.unlink()
                except Exception:incomplete=True
            if not incomplete and present(plan):plan.unlink()
        if incomplete:raise UpdateError("rollback_incomplete_keep_backup") from None
        raise
    finally:
        for tmp in prepared.values():tmp.unlink(missing_ok=True)

def recover_interrupted(source,target,bases,new):
    """Restore only source files from the verified marker's exact backup.

    Never open, copy or roll back the authorization/task database or virtual
    environment. Recovery is repeatable if interrupted again.
    """
    source,target=clean_dir(source),clean_dir(target)
    if source==target or source.is_relative_to(target) or target.is_relative_to(source):
        raise UpdateError("source_target_overlap")
    plan=target/MARKER
    if not plain(plan) or plan.stat().st_size>16384:raise UpdateError("recovery_marker_missing_or_unverified")
    marker_hash=sha(plan)
    try:
        info=json.loads(plan.read_text(encoding="utf-8"))
        if info.get("version")!="0.5.0" or info.get("manifest_sha256")!=sha(source/"SOURCE_MANIFEST.json"):
            raise UpdateError("recovery_release_mismatch")
        old=bases[info["base_version"]]
        bname=info["source_backup"]
        if not isinstance(bname,str) or not re.fullmatch(re.escape(target.name)+r"-source-backup-[0-9]{8}-[0-9]{6}-[0-9a-f]{6}",bname):
            raise UpdateError("recovery_backup_unverified")
        backup=clean_dir(target.parent/bname)
        if backup.parent!=target.parent.resolve():raise UpdateError("recovery_backup_unverified")
        changed={n for n,d in new.items() if n not in old or old[n]!=d}
        planned=info["files_to_replace"]
        if not isinstance(planned,list) or len(planned)!=len(changed) or set(planned)!=changed:
            raise UpdateError("recovery_plan_mismatch")
    except (KeyError,TypeError,ValueError):raise UpdateError("bad_recovery_marker") from None
    for name,digest in new.items():require_hash(source/name,digest)
    for name,digest in old.items():require_hash(backup/name,digest)
    # Preflight EVERY destination before restoring anything. Never overwrite a
    # user's change made since upgrade (or an unexpected symbolic link).
    for name,digest in new.items():
        dest=target/name
        if present(dest):
            if not plain(dest) or sha(dest) not in {digest,old.get(name)}:raise UpdateError("recovery_user_change_refused")
        elif name in old and name not in changed:
            raise UpdateError("recovery_unmodified_source_missing")
    for name in sorted(changed):
        dest=target/name
        if name in old:
            if plain(dest) and sha(dest)==old[name]:continue
            if present(dest):require_hash(dest,new[name])
            tmp=prepared_copy(backup/name,target,name,old[name])
            try:os.replace(tmp,dest)
            finally:tmp.unlink(missing_ok=True)
            require_hash(dest,old[name])
        elif present(dest):
            require_hash(dest,new[name]);dest.unlink()
    for name,digest in old.items():require_hash(target/name,digest)
    if any(present(target/name) for name in set(new)-set(old)):raise UpdateError("recovery_incomplete")
    if sha(plan)!=marker_hash:raise UpdateError("recovery_marker_changed")
    plan.unlink()
    return backup


def main():
    p=argparse.ArgumentParser(description="WxDotBridge 0.5 source-only upgrade")
    group=p.add_mutually_exclusive_group()
    group.add_argument("--check",action="store_true",help="read-only source hash preflight")
    group.add_argument("--recover",action="store_true",help="source-only recovery from interrupted v0.5 update")
    opts=p.parse_args()
    try:
        source,target=clean_dir(HERE),clean_dir(TARGET)
        bases,new=manifest(source)
        if opts.recover:
            print("仅从经过哈希验证的本次源码备份恢复，不恢复数据库、游标或凭据。")
            if input("确认已退出旧窗口后输入 RESTORE：").strip()!="RESTORE":
                print("已取消，不作修改。");return
            with exclusive_install(target):
                backup=recover_interrupted(source,target,bases,new)
            print("原源码已恢复并校验；私人状态未改变。备份：",backup);return
        selected=select_base(source,target,bases,new)
        if selected is None:print("已经是这个版本，无需更新。");return
        print("已匹配可升级的旧源码版本：",selected)
        if opts.check:
            print("源码校验通过。真正升级前仍需正常关闭旧桌面与命令行。");return
        print("仅升级已校验的源码、说明、测试与启动器，保留 D 盘原 .venv、private-state。")
        print("请先正常关闭旧窗口和监听。升级不自动启动，不发送邮件。")
        if input("确认后输入 UPGRADE：").strip()!="UPGRADE":
            print("已取消，不作修改。");return
        with exclusive_install(target):
            # Re-evaluate under lock; no assumptions carried over from the
            # user's check/confirmation delay.
            locked=select_base(source,target,bases,new)
            if locked!=selected:raise UpdateError("source_changed_during_confirmation")
            backup=apply_release(source,target,bases[selected],new,selected)
        print("已升级，源码校验通过。没有启动监听。")
        if backup is not None:print("旧源码备份目录：",backup)
        print("准备使用时双击原项目的 DESKTOP.cmd，再自行点击开始监听。")
    except UpdateError as exc:
        print("升级已阻止："+str(exc)+"。原授权与状态不会被迁移。请查看升级指南。")
        raise SystemExit(2)
    except KeyboardInterrupt:
        print("已中断；若存在升级标记，请保留源码备份并按指南恢复。")
        raise SystemExit(2)
    except Exception as exc:
        print("升级未完成："+type(exc).__name__+"。若存在升级标记，请检查源码备份。")
        raise SystemExit(2)
if __name__=="__main__":main()
