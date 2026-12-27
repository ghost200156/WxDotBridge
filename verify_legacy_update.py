"""Independent, credential-free QA for the one-time legacy maintenance helper."""
import argparse,sys,subprocess,tempfile,json,socket,sqlite3,hashlib,msvcrt
from pathlib import Path
from contextlib import closing
from unittest.mock import patch,Mock
import support_legacy_update as h
R=Path(__file__).resolve().parent
BASE="b9f4ee4f19e91ecf7c7c1db99340ff8653acf4cc"
p=argparse.ArgumentParser()
p.add_argument("--prior",type=Path,required=True,help="official signed v0.12.0 update ZIP")
p.add_argument("--candidate",type=Path,required=True,help="official signed v0.13.0 update ZIP")
p.add_argument("--migrated",action="store_true",help="rehearse official v0.8 first-upgrade bootstrap")
args=p.parse_args()
OLD,NEW=args.prior.resolve(),args.candidate.resolve()
assert OLD.is_file() and NEW.is_file()
assert hashlib.sha256(OLD.read_bytes()).hexdigest()=="9b0ac8338ff8ec54756865b8dbec80e965abf81a1e71039b72b76628cbb39047"
assert hashlib.sha256(NEW.read_bytes()).hexdigest()=="9522f0d953874f5adc7f0d637f256d5e4679c95ca97a9d262f9f6c170695c690"
def no_network(*a,**k):raise AssertionError("real network forbidden")
socket.socket.connect=no_network;socket.getaddrinfo=no_network
def check_raises(fn,kind):
    try:fn()
    except kind:return
    else:raise AssertionError("expected refusal")
with tempfile.TemporaryDirectory(dir=R,prefix=".qa-legacy-helper-") as tmp:
    home=Path(tmp)
    for name in ("desktop_boot.py","update_engine.py"):
        raw=subprocess.check_output(["git","show",BASE+":"+name],cwd=R)
        if args.migrated and name=="update_engine.py":raw=raw.replace(b'BASE_VERSION="0.9.1"',b'BASE_VERSION="0.8.0"',1)
        (home/name).write_bytes(raw)
    originals={name:(home/name).read_bytes() for name in ("desktop_boot.py","update_engine.py")}
    assert hashlib.sha256(originals["desktop_boot.py"]).hexdigest()==h.BOOT
    assert hashlib.sha256(originals["update_engine.py"]).hexdigest() in h.ENGINES
    u,boot=h.verified_bootstrap(home)
    assert Path(u.__file__).parent==home and boot.HOME==home and u.BASE_VERSION==("0.8.0" if args.migrated else "0.9.1")
    def metadata(version,path,aid):
        raw=path.read_bytes()
        return {"tag_name":"v"+version,"draft":False,"prerelease":False,
                "assets":[{"name":u.ASSET,"state":"uploaded","id":aid,"size":len(raw),"digest":"sha256:"+u.sha(raw)}]}
    old_meta=metadata("0.12.0",OLD,11)
    new_meta=metadata("0.13.0",NEW,12)
    repo=dict(id=u.REPO_ID,private=False,full_name=u.REPO)
    def get_prior(endpoint,binary=False):
        if endpoint=="":return repo
        if endpoint=="/releases/latest":return old_meta
        assert endpoint=="/releases/assets/11" and binary
        return OLD.read_bytes()
    assert u.download(home,get_prior)==("pending","0.12.0")
    u.request_once(home)
    assert u.activate(home,boot.probe,get_prior)=="installed"
    prior=u.current(home)
    assert prior["version"]=="0.12.0"
    u.verify_current(home,prior)
    print("PASS verified original old root, signed prior slot and actual WPF probe")
    db=home/"private-state"/"state.db";db.parent.mkdir(exist_ok=True)
    with closing(sqlite3.connect(db)) as con:
        con.executescript("CREATE TABLE jobs(phase TEXT); INSERT INTO jobs VALUES('mailed');CREATE TABLE meta(k,v);INSERT INTO meta VALUES('cursor','synthetic-only');")
    calls=[]
    class FakeGithub(h.Github):
        def __init__(self,expected,meta):
            self.u,self.expected,self.release=u,expected,None
            self.meta=meta
        def run(self,args):
            calls.append(tuple(args))
            if args[:3]==["api","--hostname","github.com"]:
                assert len(args)==4 and args[3] in ("repos/"+h.REPO,"repos/"+h.REPO+"/releases/latest")
                return json.dumps(repo if args[3]=="repos/"+h.REPO else self.meta).encode()
            assert args[:8]==["release","download","v"+self.expected,"--repo","github.com/"+h.REPO,"--pattern",h.ASSET,"--dir"]
            assert len(args)==9
            path=Path(args[8])/h.ASSET
            path.write_bytes(NEW.read_bytes())
            return b""
    bad=FakeGithub("0.13.0",old_meta)
    check_raises(lambda:h.stage(home,u,"0.13.0",bad),h.MaintenanceError)
    assert not (home/u.CACHE/"pending.json").exists() and u.current(home)==prior
    print("PASS unexpected latest tag refused before asset or pointer writes")
    good=FakeGithub("0.13.0",new_meta)
    before=db.read_bytes()
    assert h.stage(home,u,"0.13.0",good)==("pending","0.13.0")
    candidate=u.read(home/u.CACHE/"pending.json",{})
    staged=(home/u.CACHE/"pending.json").read_bytes()
    assert candidate["version"]=="0.13.0" and u.current(home)==prior and db.read_bytes()==before
    assert len([c for c in calls if c[0]=="release"])==1
    assert h.activate(home,u,boot,"0.13.0",good)==("off","0.12.0")
    assert (home/u.CACHE/"pending.json").read_bytes()==staged and u.current(home)==prior
    print("PASS signed stage does not activate or silently authorize")
    u.request_once(home)
    once=(home/u.CACHE/"once.json").read_bytes()
    called=len(calls)
    with boot.guard(home) as clear:
        assert clear
        assert h.activate(home,u,boot,"0.13.0",good)==("desktop_busy","0.12.0")
    assert len(calls)==called
    assert h.activate(home,u,boot,"0.13.0",good)==("busy","0.12.0")
    assert len(calls)==called
    assert (home/u.CACHE/"pending.json").read_bytes()==staged
    assert (home/u.CACHE/"once.json").read_bytes()==once
    assert u.current(home)==prior and db.read_bytes()==before
    print("PASS held GUI mutex and unfinished queue leave candidate, consent and DB untouched")
    with closing(sqlite3.connect(db)) as con:con.execute("UPDATE jobs SET phase='wx_unknown'");con.commit()
    before=db.read_bytes()
    lk=db.parent/"instance.lock"
    with lk.open("a+b") as f:
        if f.tell()==0:f.write(b"0");f.flush()
        f.seek(0);msvcrt.locking(f.fileno(),msvcrt.LK_NBLCK,1)
        try:assert h.activate(home,u,boot,"0.13.0",good)==("busy","0.12.0")
        finally:f.seek(0);msvcrt.locking(f.fileno(),msvcrt.LK_UNLCK,1)
    assert len(calls)==called and u.current(home)==prior and db.read_bytes()==before
    assert (home/u.CACHE/"pending.json").read_bytes()==staged and (home/u.CACHE/"once.json").read_bytes()==once
    print("PASS held CLI listener byte lock prevents activation and HTTP")
    check_raises(lambda:h.activate(home,u,boot,"0.14.0",good),h.MaintenanceError)
    assert len(calls)==called
    bad_meta=json.loads(json.dumps(new_meta));bad_meta["assets"][0]["id"]=99
    stale=FakeGithub("0.13.0",bad_meta)
    check_raises(lambda:h.activate(home,u,boot,"0.13.0",stale),u.UpdateError)
    assert (home/u.CACHE/"pending.json").read_bytes()==staged and (home/u.CACHE/"once.json").read_bytes()==once
    assert u.current(home)==prior and db.read_bytes()==before
    print("PASS wrong expected version and mismatched official asset id refused")
    assert h.activate(home,u,boot,"0.13.0",good)==("installed","0.13.0")
    assert u.current(home)==candidate and db.read_bytes()==before
    assert not (home/u.CACHE/"pending.json").exists() and not (home/u.CACHE/"once.json").exists()
    assert not u.opt_in(home)
    target=u.verify_current(home,candidate)
    assert target!=home and u.sha((target/"update_manager.py").read_bytes())==u.sha(u.payload(home,u.asset_from(candidate))["update_manager.py"])
    assert all((home/name).read_bytes()==b for name,b in originals.items())
    with boot.guard(home) as ok:
        assert ok
        with u.idle(home) as idle:
            assert idle and u.rollback(home)=="0.12.0"
    assert u.current(home)==prior and db.read_bytes()==before
    assert boot.probe(u.verify_current(home,prior))
    assert all((home/name).read_bytes()==b for name,b in originals.items())
    print("PASS actual original WPF probe, signed v0.13 activation & verified v0.12 rollback/probe; original root bytes and DB untouched")
    # Actual CLI invocation contract without process/network. Never ask gh for auth/status/token.
    g=object.__new__(h.Github);g.gh="fixture-gh.exe"
    with patch.object(h.subprocess,"run",return_value=Mock(stdout=b"{}",returncode=0)) as s:
        assert g.run(["api","--hostname","github.com","repos/"+h.REPO])==b"{}"
        a,k=s.call_args
        assert a[0]==["fixture-gh.exe","api","--hostname","github.com","repos/"+h.REPO]
        assert k["stderr"]==subprocess.DEVNULL and k["stdin"]==subprocess.DEVNULL and k["check"]
        assert "env" not in k and "shell" not in k
    with patch.object(h.subprocess,"run",side_effect=subprocess.CalledProcessError(1,["fixture-gh"],stderr=b"fixture-sensitive-response")):
        try:g.run(["api","--hostname","github.com","repos/"+h.REPO])
        except h.MaintenanceError as e:assert str(e)=="official GitHub CLI request failed; no changes"
        else:raise AssertionError()
    print("PASS exact gh hostname/repo/tag/asset invocation and fixed redacted errors, no token commands")
print("ALL independent maintenance QA PASS")
