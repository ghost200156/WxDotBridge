"""Build bounded release archive from explicit desktop runtime files; no local settings."""
import argparse,io,json,zipfile
from pathlib import Path
import update_engine as u
def build(root,version,signer):
    u.semver(version)
    files={p:u.clean(root/p).read_bytes() for p in sorted(u.FILES)}
    manifest=dict(abi=u.ABI,repo_id=u.REPO_ID,version=version,files={p:u.sha(b) for p,b in files.items()})
    raw=json.dumps(manifest,sort_keys=True).encode("utf8");sig=signer.sign(raw)
    out=io.BytesIO()
    with zipfile.ZipFile(out,"w") as z:
        for name,data in [*files.items(),("manifest.json",raw),("manifest.sig",sig)]:
            zi=zipfile.ZipInfo(name,(2020,1,1,0,0,0));zi.compress_type=zipfile.ZIP_DEFLATED;z.writestr(zi,data)
    blob=out.getvalue()
    u.package(blob,u.Asset(version,1,len(blob),u.sha(blob)))
    return blob
if __name__=="__main__":
    p=argparse.ArgumentParser();p.add_argument("version");a=p.parse_args()
    from release_identity import key
    root=Path(__file__).resolve().parent;b=build(root,a.version,key())
    path=root/"dist"/u.ASSET;u.write(path,b)
    print(a.version,len(b),u.sha(b))
