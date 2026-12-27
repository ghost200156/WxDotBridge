"""Rehearse v0.9.0 -> local signed payload (or published latest) with invented state only."""
import argparse, hashlib, io, json, os, sqlite3, subprocess, sys, tempfile
from contextlib import closing
from pathlib import Path
import update_engine as u
BASES={"0.12.0":"4a36123e987d8155fb2eb50add12e68d575a6b8e","0.11.0":"6d704da3c339061276078fe418f3233ae5f3ca26","0.10.0":"85bdc78cbad22ac449ba7d8906ec49033c3d1a3a","0.9.0":"4e768486e47cf07e1eede915c986c5952939a0d4","0.9.1":"b9f4ee4f19e91ecf7c7c1db99340ff8653acf4cc"}
CHILD=r'''
import contextlib,json,sqlite3,sys
from pathlib import Path
import update_engine as old,desktop_boot as boot
home=Path.cwd().resolve()
base=sys.argv[3]
assert boot.HOME==home and old.BASE_VERSION==base
db=home/"private-state"/"state.db";db.parent.mkdir()
with contextlib.closing(sqlite3.connect(db)) as con:
    con.executescript("CREATE TABLE jobs(phase TEXT); INSERT INTO jobs VALUES('mailed');CREATE TABLE meta(k,v);INSERT INTO meta VALUES('cursor','fixture-only');")
online=sys.argv[1]=="online"
if online:get=old.github;expected=sys.argv[2]
else:
    m=json.loads((home/"mock-release.json").read_text());expected=m["tag_name"][1:]
    def get(endpoint,binary=False):
        if not endpoint:return {"full_name":old.REPO,"private":False,"id":old.REPO_ID}
        if endpoint=="/releases/latest":return m
        assert endpoint=="/releases/assets/1" and binary
        return (home/"signed-input.zip").read_bytes()
previous=base
if (home/"prior-signed.zip").is_file():
    # A previously installed signed slot, rather than a fresh current-version root.
    b=(home/"prior-signed.zip").read_bytes()
    assert old.sha(b)=="9b0ac8338ff8ec54756865b8dbec80e965abf81a1e71039b72b76628cbb39047"
    m0={"draft":False,"prerelease":False,"tag_name":"v0.12.0","assets":[{"name":old.ASSET,"state":"uploaded","id":2,"size":len(b),"digest":"sha256:"+old.sha(b)}]}
    def prior(endpoint,binary=False):
        if not endpoint:return {"full_name":old.REPO,"private":False,"id":old.REPO_ID}
        if endpoint=="/releases/latest":return m0
        assert endpoint=="/releases/assets/2" and binary
        return b
    with contextlib.closing(sqlite3.connect(db)) as con:con.execute("UPDATE jobs SET phase='done'");con.commit()
    assert old.download(home,prior)==("pending","0.12.0")
    old.request_once(home)
    assert old.activate(home,boot.probe,prior)=="installed"
    assert old.verify_current(home,old.current(home))!=home
    previous="0.12.0"
    with contextlib.closing(sqlite3.connect(db)) as con:con.execute("UPDATE jobs SET phase='mailed'");con.commit()
assert old.download(home,get)==("pending",expected)
# User consent for one downloaded digest only; automatic updates stay OFF throughout.
old.request_once(home)
before=db.read_bytes()
assert old.activate(home,boot.probe,get)=="busy" and old.current(home).get("version",base)==previous and db.read_bytes()==before
with contextlib.closing(sqlite3.connect(db)) as con:
    con.executescript("UPDATE jobs SET phase='wx_unknown'; UPDATE meta SET v='after-queue';")
before=db.read_bytes()
with boot.guard(home) as first,boot.guard(home) as second:
    assert first and not second
    assert old.activate(home,boot.probe,get)=="installed" and db.read_bytes()==before
assert not old.opt_in(home)
target=old.verify_current(home,old.current(home));assert target!=home and old.home_for(target)==home
nd=boot.use(target);assert nd.HOME==home and nd.ROOT==target and nd.Session().base==home/"private-state"
# Smoke-test the selected WPF assembly using synthetic demo state, never the live transport.
sys.argv=["native_desktop.py","--smoke-test"]
assert nd.main()==0
assert old.rollback(home)==previous and db.read_bytes()==before
assert old.verify_current(home,old.current(home))==(home if previous==base else old.slot(home,old.asset_from(old.current(home))))
print("PASS original",base,"bootstrap; initial version",previous,"->",expected,"->",previous,"rollback; pending queue deferred; instance guard; unchanged synthetic DB/cursor; real signed slot and WPF entry")
'''
def main():
    p=argparse.ArgumentParser();p.add_argument("--github",action="store_true");p.add_argument("--base",choices=BASES,default="0.9.1");p.add_argument("--prior-v012",type=Path,help="signed v0.12.0 ZIP to pre-install on a legacy base (offline only)");args=p.parse_args()
    if args.prior_v012 and (args.github or u.semver(args.base)>=u.semver("0.12.0")):p.error("choose an older --base and omit --github")
    root=Path(__file__).resolve().parent
    with tempfile.TemporaryDirectory(prefix=".verify-release-",dir=root) as d:
        dest=Path(d)
        if args.prior_v012:(dest/"prior-signed.zip").write_bytes(args.prior_v012.read_bytes())
        for name in ("desktop_boot.py","update_engine.py"):
            source=subprocess.check_output(["git","show",BASES[args.base]+":"+name],cwd=root)
            (dest/name).write_bytes(source)
        if not args.github:
            b=(root/"dist"/u.ASSET).read_bytes()
            expected=u.BASE_VERSION
            meta={"tag_name":"v"+expected,"draft":False,"prerelease":False,
                  "assets":[{"name":u.ASSET,"state":"uploaded","id":1,"size":len(b),"digest":"sha256:"+u.sha(b)}]}
            (dest/"mock-release.json").write_text(json.dumps(meta));(dest/"signed-input.zip").write_bytes(b)
        (dest/"rehearse.py").write_text(CHILD,encoding="utf8")
        return subprocess.run([sys.executable,"-B","-E","-X","utf8",str(dest/"rehearse.py"),"online" if args.github else "offline",u.BASE_VERSION,args.base],cwd=dest,timeout=150).returncode
if __name__=="__main__":raise SystemExit(main())
