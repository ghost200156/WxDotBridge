"""Entire release cycle with synthetic GitHub responses. Never accesses real mail or WeChat."""
import contextlib,io,json,os,sqlite3,tempfile,unittest,zipfile
from pathlib import Path
from unittest.mock import patch
import update_engine as u
from package_release import build
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from release_identity import pub
TEST_KEY=Ed25519PrivateKey.generate()
class Fake:
    def __init__(self,home,version="0.9.1"):
        for n in u.FILES:
            p=home/n;p.parent.mkdir(exist_ok=True);p.write_bytes(("fixture:"+n).encode())
        self.version=version;self.blob=build(home,version,TEST_KEY);self.changed=False;self.private=False;self.draft=False;self.digest=None
    def __call__(self,endpoint,binary=False):
        if endpoint=="":return dict(id=1 if self.changed else u.REPO_ID,private=self.private,full_name=u.REPO)
        if endpoint=="/releases/latest":return dict(draft=self.draft,prerelease=False,tag_name="v"+self.version,assets=[dict(name=u.ASSET,id=123,state="uploaded",size=len(self.blob),digest=self.digest if self.digest is not None else "sha256:"+u.sha(self.blob))])
        assert endpoint=="/releases/assets/123" and binary
        return self.blob
class UpdateTests(unittest.TestCase):
    def setUp(self):
        basever=patch.object(u,"BASE_VERSION","0.9.0");basever.start();self.addCleanup(basever.stop)
        signer=patch.object(u,"PUBLISHER_KEY",pub(TEST_KEY));signer.start();self.addCleanup(signer.stop)
        tmp=tempfile.TemporaryDirectory();self.addCleanup(tmp.cleanup);self.home=Path(tmp.name).resolve();self.gh=Fake(self.home)
    def pending(self):
        self.assertEqual(u.download(self.home,self.gh),("pending",self.gh.version))
    def act(self,probe=lambda _:True):
        return u.activate(self.home,probe,self.gh)
    def test_starts_off_download_not_install(self):
        self.pending();self.assertFalse(u.opt_in(self.home));self.assertEqual(self.act(),"off");self.assertFalse(u.current(self.home))
    def test_single_release_consent_does_not_enable_future(self):
        self.pending();u.request_once(self.home);self.assertEqual(self.act(),"installed");self.assertFalse(u.opt_in(self.home))
        self.assertEqual(u.home_for(u.verify_current(self.home,u.current(self.home))),self.home)
        self.assertFalse((self.home/u.CACHE/"once.json").exists())
    def test_new_pending_invalidates_single_release_grant(self):
        self.pending();u.request_once(self.home);self.gh=Fake(self.home,"0.9.2");self.pending();self.assertEqual(self.act(),"off")
    def test_corruption_rejected(self):
        self.pending();u.set_policy(self.home,True);a=u.inspect_release(self.gh);(self.home/u.CACHE/(a.digest+".zip")).write_bytes(b"x")
        with self.assertRaises(u.UpdateError):self.act()
        self.assertEqual(u.current(self.home),{})
    def test_private_and_id_and_draft(self):
        for attr,value in [("private",True),("changed",True),("draft",True),("digest","")]:
            with self.subTest(attr=attr):
                old=getattr(self.gh,attr);setattr(self.gh,attr,value)
                with self.assertRaises(u.UpdateError):u.download(self.home,self.gh)
                setattr(self.gh,attr,old)
    def test_foreign_signature_rejected_despite_valid_source_digest(self):
        gh=self.gh
        with patch.object(u,"PUBLISHER_KEY",pub(Ed25519PrivateKey.generate())):
            with self.assertRaisesRegex(u.UpdateError,"signature"):u.download(self.home,gh)
    def test_traversal_duplicate_unknown_files_blocked(self):
        for name in ("../private-state/config.json","app/../app/WxDotBridge.dll","bad.py","/tmp/c","a:b","App/WxDotBridge.dll"):
            out=io.BytesIO(self.gh.blob)
            with zipfile.ZipFile(out,"a") as z:z.writestr(name,"x")
            b=out.getvalue()
            with self.assertRaises(u.UpdateError):u.package(b,u.Asset(self.gh.version,1,len(b),u.sha(b)))
    def test_manifest_internals_validated(self):
        z0=zipfile.ZipFile(io.BytesIO(self.gh.blob));self.addCleanup(z0.close)
        out=io.BytesIO()
        with zipfile.ZipFile(out,"w") as z:
            for n in z0.namelist():z.writestr(n,b"edited" if n=="core.py" else z0.read(n))
        b=out.getvalue()
        with self.assertRaisesRegex(u.UpdateError,"file_digest"):u.package(b,u.Asset(self.gh.version,1,len(b),u.sha(b)))
    def test_offline_keeps_last_and_pending(self):
        self.pending();u.set_policy(self.home,True)
        with self.assertRaises(OSError):u.activate(self.home,lambda p:True,lambda *a:(_ for _ in ()).throw(OSError()))
        self.assertFalse(u.current(self.home));self.assertTrue((self.home/u.CACHE/"pending.json").is_file())
    def test_probe_failure_no_pointer(self):
        self.pending();u.set_policy(self.home,True)
        with self.assertRaisesRegex(u.UpdateError,"probe"):self.act(lambda p:False)
        self.assertFalse(u.current(self.home))
    def test_semver_not_lexicographic(self):
        self.assertGreater(u.semver("0.10.0"),u.semver("0.9.9"))
        for bad in ["v0.9.1","../n","1.00.1","0.9.1-beta","1.2.3+build"]:
            with self.assertRaises(u.UpdateError):u.semver(bad)
    def test_no_reinstall_or_downgrade(self):
        for version in ("0.8.9","0.9.0"):
            gh=Fake(self.home,version);self.assertEqual(u.download(self.home,gh),("ahead" if version=="0.8.9" else "latest","0.9.0"))
    @unittest.skipUnless(os.name=="nt","Windows file locking")
    def test_busy_listener_queue_singleton_rollback_preserves_live_state(self):
        from bridge import exclusive
        from desktop_boot import guard
        home=self.home;state=home/"private-state";state.mkdir()
        d=state/"state.db"
        with contextlib.closing(sqlite3.connect(d)) as con:
            con.executescript("CREATE TABLE jobs(phase TEXT);INSERT INTO jobs VALUES('queued');CREATE TABLE meta(k,v);INSERT INTO meta VALUES('cursor','old_cursor');")
        self.pending();u.set_policy(home,True)
        with exclusive(state):self.assertEqual(self.act(),"busy")
        with guard(home) as first,guard(home) as second:self.assertTrue(first);self.assertFalse(second)
        self.assertEqual(self.act(),"busy")
        with contextlib.closing(sqlite3.connect(d)) as con:con.executescript("UPDATE jobs SET phase='wx_unknown';UPDATE meta SET v='next_cursor';")
        before=d.read_bytes();self.assertEqual(self.act(),"installed");self.assertEqual(d.read_bytes(),before)
        self.gh=Fake(home,"0.9.2");self.pending();self.assertEqual(self.act(),"installed")
        self.assertEqual(u.rollback(home),"0.9.1");self.assertEqual(d.read_bytes(),before);self.assertFalse(u.opt_in(home))
        self.assertEqual(u.current(home)["version"],"0.9.1")
    def test_unlisted_slot_file_rejected(self):
        self.pending();u.set_policy(self.home,True);self.act()
        a=u.asset_from(u.current(self.home));(u.slot(self.home,a)/"extra.py").write_text("")
        with self.assertRaises(u.UpdateError):u.verify_current(self.home,u.current(self.home))
    def test_pack_does_not_include_local_files(self):
        (self.home/"access_token.txt").write_text("fake-only")
        self.assertNotIn("access_token.txt",zipfile.ZipFile(io.BytesIO(build(self.home,self.gh.version,TEST_KEY))).namelist())
