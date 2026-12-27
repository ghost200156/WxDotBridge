"""Install a prebuilt WxDotBridge bundle into a NEW local per-user directory."""
import argparse, hashlib, json, os, re, shutil, stat, struct, subprocess, sys
from pathlib import Path

ROOT=Path(__file__).resolve().parent
EXTRA={"desktop_boot.py","update_engine.py","DESKTOP.cmd","WPF_DEMO.cmd",
       "CREATE_SHORTCUT.cmd","create_shortcut.py","README.md","WINDOWS_INSTALL.md",
       "GOOGLE_SETUP.md","APP_PASSWORD_SETUP.md","OPTIONAL_CHANNELS.md","UPDATE.md",
       "app/WxDotBridge.exe"}
class InstallError(RuntimeError):pass

def sha(p):
    with p.open("rb") as f:return hashlib.file_digest(f,"sha256").hexdigest()

def clean(p):
    if not p.is_absolute() or p.resolve()!=p or any(
        q.exists() and getattr(q.lstat(),"st_file_attributes",0)&1024 for q in (p,*p.parents)):
        raise InstallError("redirected path is not supported")
    return p

def target_for(root,target):
    target=clean(Path(target).absolute())
    if target==root or target.is_relative_to(root) or root.is_relative_to(target) or os.path.lexists(target):
        raise InstallError("target must be a new directory, outside the bundle")
    if not target.parent.is_dir() or not target.name or any(x in str(target) for x in "\n\r"):
        raise InstallError("choose a new folder inside an existing local directory")
    if os.name=="nt" and not re.fullmatch(r"[A-Za-z]:",target.drive):
        raise InstallError("use a local drive letter")
    return target

def preflight():
    if os.name!="nt" or sys.version_info[:2]!=(3,13) or struct.calcsize("P")!=8:
        raise InstallError("Python 3.13 Windows x64 required: https://www.python.org/downloads/ ; use x64 installer with Python launcher")
    dotnet=Path(os.environ.get("ProgramFiles",r"C:\Program Files"))/"dotnet"/"dotnet.exe"
    if not dotnet.exists():
        raise InstallError(".NET Desktop Runtime 10 x64 required: https://dotnet.microsoft.com/download/dotnet/10.0")
    output=subprocess.check_output([str(dotnet),"--list-runtimes"],text=True,timeout=20)
    if not re.search(r"^Microsoft\.WindowsDesktop\.App 10\.",output,re.M):
        raise InstallError(".NET Desktop Runtime 10 x64 required: https://dotnet.microsoft.com/download/dotnet/10.0")

def planned(root):
    import update_engine as u
    # Runtime files are restricted to the same explicit allowlist as signed updates.
    sources=u.FILES|EXTRA
    wheels=root/"wheelhouse"
    hashes=json.loads((root/"bundle-files.json").read_text(encoding="utf8"))
    if not isinstance(hashes,dict):raise InstallError("invalid bundle manifest")
    wheel_files={p.relative_to(root).as_posix() for p in wheels.iterdir() if p.is_file() and p.suffix==".whl"}
    expected=sources|wheel_files|{"requirements-offline.txt","signed-runtime.zip"}
    if set(hashes)!=expected or not wheel_files:raise InstallError("incomplete bundle")
    for n,h in hashes.items():
        p=clean(root/n)
        if not p.is_file() or not re.fullmatch(r"[a-f0-9]{64}",h) or sha(p)!=h:
            raise InstallError("damaged bundle file: "+n)
    return sorted(sources)

def run(argv,env=None,timeout=240):
    subprocess.run([str(x) for x in argv],check=True,timeout=timeout,env=env,stdin=subprocess.DEVNULL)

def install(root,target,smoke=False):
    root=clean(root);target=target_for(root,target)
    preflight()
    sources=planned(root)
    target.mkdir()
    marker=target/"WXD_UPGRADE_IN_PROGRESS.json"
    marker.write_text('{"installation":"incomplete"}',encoding="utf8")
    for n in sources:
        dst=target/n;dst.parent.mkdir(exist_ok=True,parents=True)
        shutil.copyfile(root/n,dst)
    # Do not use copied venvs; Windows venv paths are not portable.
    run([sys.executable,"-E","-m","venv",target/".venv"])
    py=target/".venv"/"Scripts"/"python.exe"
    env={k:v for k,v in os.environ.items() if not k.upper().startswith(("PIP_","PYTHON"))}
    env["PIP_CONFIG_FILE"]=os.devnull
    run([py,"-E","-m","pip","--isolated","--disable-pip-version-check","install",
         "--no-cache-dir","--no-index","--only-binary=:all:","--require-hashes",
         "--find-links",root/"wheelhouse","-r",root/"requirements-offline.txt"],env)
    run([py,"-E","-m","pip","--isolated","--disable-pip-version-check","check"],env)
    # Validate existing publisher trust root and exact installed runtime bytes.
    verification="""from pathlib import Path
import sys
root=Path(sys.argv[1])
sys.path.insert(0,str(root))
import update_engine as u
blob=Path(sys.argv[2]).read_bytes()
data=u.package(blob,u.Asset(u.BASE_VERSION,1,len(blob),u.sha(blob)))
assert all((root/name).read_bytes()==raw for name,raw in data.items())
import win32api,win32crypt,requests,cryptography
import native_desktop
native_desktop.load_ui()
"""
    run([py,"-E","-B","-c",verification,target,root/"signed-runtime.zip"])
    marker.unlink()
    if smoke:
        # DESKTOP.cmd refuses to start with the incomplete marker present.
        # If the requested offline launch fails, restore that gate rather than
        # leave a failed installation looking ready for a live listener.
        try:
            subprocess.run([os.environ.get("ComSpec","cmd.exe"),"/d","/c","DESKTOP.cmd","--smoke-test"],
                           cwd=target,check=True,timeout=240,stdin=subprocess.DEVNULL)
        except BaseException:
            marker.write_text('{"installation":"smoke-test-incomplete"}',encoding="utf8")
            raise
    return target

def main():
    p=argparse.ArgumentParser();p.add_argument("--target");p.add_argument("--smoke-test",action="store_true");a=p.parse_args()
    default=Path(os.environ.get("LOCALAPPDATA",str(Path.home())))/"WxDotBridge"
    if not a.target:
        print("微信桥 Windows 安装\n需要已安装 Python 3.13 x64 与 .NET 10 Desktop Runtime x64。\n不联网，不迁移已有数据，不自动启动或开启监听。")
        chosen=input(f"新安装目录（默认 {default}；可输入 D 盘完整新目录，或输入 Q 退出）: ").strip()
        if chosen.lower()=="q":return 0
        target=Path(chosen.strip('"')) if chosen else default
    else:target=Path(a.target)
    try:
        path=install(ROOT,target,a.smoke_test)
    except (OSError,ValueError,InstallError,subprocess.SubprocessError) as e:
        print("安装未完成：",type(e).__name__,str(e) if isinstance(e,InstallError) else "请检查依赖、文件完整性和目录权限。")
        print("不会覆盖已有目录；如已产生新目录，可在检查后自行删除并重试。不要运行未完成的目录。")
        return 1
    print(f"安装成功：{path}\n双击其中 DESKTOP.cmd 开始连接设置；或 WPF_DEMO.cmd 离线试用。")
    return 0
if __name__=="__main__":raise SystemExit(main())
