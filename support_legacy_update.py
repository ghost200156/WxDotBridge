"""One-time maintenance of the original v0.9.1 ABI-1 bootstrap.

Use the existing, authenticated GitHub CLI for public release metadata/assets.
No application credential or proxy setting is read, written, or stored here.
The original updater verifies repository/digest/signature and owns every
version pointer, queue lock, WPF probe and rollback. No bootstrap replacement.
"""
from __future__ import annotations
import argparse
import importlib
import json
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import hashlib

REPO = "ghost200156/WxDotBridge"
REPO_ID = 1513595932
ASSET = "WxDotBridge-desktop.zip"
BOOT = "9dd7d91f10efa6f91d1660bfcd158dcda2a6aacd5a4cf9d966e11b4141417442"
ENGINES = frozenset({
    "6788b5df5e7f4952970abc93208c7bcccf2c3a4516c78a741a053f59a898a416", # v0.9.1 fresh
    "44b80b14c78b93ca9f9a918d5a18e19145bf468dc2200acc03f5e213d3674e59", # official v0.8 -> v0.9.1 migration
})

class MaintenanceError(RuntimeError):
    pass

def clean(p):
    p = Path(p)
    if not p.is_absolute() or p.resolve() != p or any(
        q.exists() and getattr(q.lstat(), "st_file_attributes", 0) & 1024
        for q in (p, *p.parents)):
        raise MaintenanceError("redirected/different installation")
    return p

def verified_bootstrap(home):
    home = clean(home)
    def filehash(name):
        return hashlib.sha256(clean(home/name).read_bytes()).hexdigest()
    if filehash("desktop_boot.py") != BOOT or filehash("update_engine.py") not in ENGINES:
        raise MaintenanceError("unsupported bootstrap; no changes")
    if (home/"WXD_UPGRADE_IN_PROGRESS.json").exists():
        raise MaintenanceError("incomplete earlier migration; no changes")
    # Use precisely the verified original local entry and updater, not any
    # module in this development checkout. No bootstrap source is rewritten.
    if "update_engine" in sys.modules or "desktop_boot" in sys.modules:
        raise MaintenanceError("unexpected preloaded bootstrap; no changes")
    sys.path.insert(0,str(home))
    u = importlib.import_module("update_engine")
    boot = importlib.import_module("desktop_boot")
    if Path(u.__file__).resolve()!=home/"update_engine.py" or boot.HOME!=home or \
       u.REPO!=REPO or u.REPO_ID!=REPO_ID or u.ABI!=1 or u.ASSET!=ASSET:
        raise MaintenanceError("unexpected bootstrap identity; no changes")
    return u,boot

class Github:
    def __init__(self,u,expected):
        self.u,self.expected = u,expected
        found=shutil.which("gh.exe") or shutil.which("gh")
        if not found:raise MaintenanceError("GitHub CLI missing; no changes")
        self.gh=str(Path(found).resolve())
        self.release=None

    def run(self,args):
        # Fixed GitHub.com host and exact approved public repo. Do not expose
        # auth status, token, environment, command stderr, or response bodies.
        try:
            r=subprocess.run([self.gh,*args],stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,stdin=subprocess.DEVNULL,timeout=60,check=True)
        except (subprocess.SubprocessError,OSError):
            raise MaintenanceError("official GitHub CLI request failed; no changes") from None
        return r.stdout

    def __call__(self, endpoint, binary=False):
        if not binary and endpoint in ("","/releases/latest"):
            raw=self.run(["api","--hostname","github.com","repos/"+REPO+endpoint])
            data=self.u.decoded(raw)
            if endpoint=="/releases/latest":
                if data.get("tag_name")!="v"+self.expected:
                    raise MaintenanceError("latest release changed; no changes")
                self.release=data
            return data
        if not binary or re.fullmatch(r"/releases/assets/[1-9][0-9]*",endpoint) is None or self.release is None:
            raise MaintenanceError("unexpected request; no changes")
        assets=[a for a in self.release.get("assets",[]) if a.get("name")==ASSET]
        if len(assets)!=1 or endpoint!="/releases/assets/"+str(assets[0].get("id")):
            raise MaintenanceError("asset metadata changed; no changes")
        # gh downloads the named asset from the exact already verified tag in
        # this repo. The original package validator compares this data against
        # GitHub's independently obtained asset size/digest and publisher sig.
        with tempfile.TemporaryDirectory(prefix="wxd-public-asset-") as d:
            self.run(["release","download","v"+self.expected,"--repo","github.com/"+REPO,
                      "--pattern",ASSET,"--dir",d])
            asset=Path(d)/ASSET
            if not asset.is_file() or asset.stat().st_size>self.u.CAP:
                raise MaintenanceError("invalid asset; no changes")
            return asset.read_bytes()

def stage(home,u,expected,get):
    current=u.current(home)
    u.verify_current(home,current)
    # The original downloader owns verification and the atomic pending write.
    # Getter checks exactly the intended official latest release.
    status,version=u.download(home,get)
    if status=="pending":
        a=u.asset_from(u.read(home/u.CACHE/"pending.json",{}))
        if version!=expected or a.version!=expected:
            raise MaintenanceError("candidate changed; do not activate")
        u.payload(home,a)
    return status,version

def activate(home,u,boot,expected,get):
    # With a live or starting GUI, refuse even to open its queue. The existing
    # lock additionally rejects a CLI listener and all nonfinal job phases.
    with boot.guard(home) as clear:
        if not clear:return "desktop_busy",u.current(home).get("version",u.BASE_VERSION)
        before=u.current(home)
        u.verify_current(home,before)
        candidate=u.read(home/u.CACHE/"pending.json",{})
        if not candidate or u.asset_from(candidate).version!=expected:
            raise MaintenanceError("expected update not staged; no changes")
        # No implicit permission: old activate requires automatic opt-in OR
        # a consent record tied to the exact staged digest. It always fetches
        # live official metadata again, verifies bytes, waits for the idle lock,
        # loads WPF, then switches the pointer. No replacement of the root.
        result=u.activate(home,boot.probe,get=get)
        after=u.current(home)
        if result=="installed":
            try:
                if after!=candidate:raise MaintenanceError("unexpected candidate")
                u.verify_current(home,after)
            except Exception:
                u.rollback(home)
                raise MaintenanceError("activation verification failed; rolled back") from None
        elif after!=before:
            raise MaintenanceError("version pointer changed unexpectedly; stop")
        return result,after.get("version",u.BASE_VERSION)

def main():
    p=argparse.ArgumentParser()
    p.add_argument("--home",type=Path,required=True)
    p.add_argument("--expect",required=True)
    p.add_argument("action",choices=("stage","activate"))
    a=p.parse_args()
    try:
        home=clean(a.home)
        u,boot=verified_bootstrap(home)
        u.semver(a.expect)
        get=Github(u,a.expect)
        result=stage(home,u,a.expect,get) if a.action=="stage" else activate(home,u,boot,a.expect,get)
        print("result",result[0],"version",result[1])
        return 0 if result[0] in ("pending","installed","latest") else 3
    except MaintenanceError as e:
        print("maintenance refused:",str(e))
        return 2
    except Exception as e:
        # Only predefined error classes, no credentials/paths/response text.
        print("maintenance refused:",type(e).__name__)
        return 2

if __name__=="__main__":raise SystemExit(main())
