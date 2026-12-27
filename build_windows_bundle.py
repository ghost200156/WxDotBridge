"""Release builder for the prebuilt WPF + local wheel installation archive."""
import argparse, hashlib, json, re, zipfile
from pathlib import Path
import update_engine as u
from install_windows import EXTRA,sha,clean

def build(root,wheel_dir,signed,output):
    names=u.FILES|EXTRA
    payload=u.package(signed.read_bytes(),u.Asset(u.BASE_VERSION,1,signed.stat().st_size,sha(signed)))
    assert all((root/n).read_bytes()==data for n,data in payload.items()),"runtime differs"
    entries={n:clean(root/n).read_bytes() for n in names}
    entries["signed-runtime.zip"]=signed.read_bytes()
    locks=[]
    packages=set()
    for wheel in sorted(wheel_dir.glob("*.whl")):
        if not re.fullmatch(r"[A-Za-z0-9_.+-]+\.whl",wheel.name):raise ValueError("wheel name")
        project,version,*_=wheel.name.split("-")
        if project.lower() in packages:raise ValueError("duplicate wheel")
        packages.add(project.lower())
        with zipfile.ZipFile(wheel) as z:
            assert any(re.search(r"(?i)(?:license|copying|notice)",n) for n in z.namelist()),"wheel licensing info missing: "+wheel.name
        entries["wheelhouse/"+wheel.name]=wheel.read_bytes()
        locks.append(f"{project.replace('_','-')}=={version} --hash=sha256:{sha(wheel)}")
    if not packages:raise ValueError("wheelhouse missing")
    entries["requirements-offline.txt"]=("\n".join(locks)+"\n").encode("ascii")
    manifest={n:hashlib.sha256(data).hexdigest() for n,data in sorted(entries.items())}
    entries["bundle-files.json"]=json.dumps(manifest,sort_keys=True,indent=2).encode("utf8")
    for n in ("INSTALL.cmd","install_windows.py"):entries[n]=(root/n).read_bytes()
    output.parent.mkdir(exist_ok=True,parents=True)
    with zipfile.ZipFile(output,"x") as z:
        for n,data in sorted(entries.items()):
            i=zipfile.ZipInfo(n,(2020,1,1,0,0,0));i.compress_type=zipfile.ZIP_DEFLATED;z.writestr(i,data)
    print(output,output.stat().st_size,sha(output))
if __name__=="__main__":
    p=argparse.ArgumentParser();p.add_argument("--wheels",default=".installer-wheels");p.add_argument("--signed",default="dist/WxDotBridge-desktop.zip");p.add_argument("--output",default="dist/WxDotBridge-Windows-x64.zip");a=p.parse_args()
    root=Path(__file__).resolve().parent
    build(root,root/a.wheels,root/a.signed,root/a.output)
