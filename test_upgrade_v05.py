"""v0.5 installer crash-boundary and three-base compatibility fixtures."""
import hashlib,json,os,pathlib,tempfile,unittest
from unittest.mock import patch
import upgrade_v05 as u

def h(b):return hashlib.sha256(b).hexdigest()

class UpgradeV05(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory(dir=".")
        self.addCleanup(self.tmp.cleanup)
        root=pathlib.Path(self.tmp.name).resolve()
        self.src=root/"release";self.src.mkdir()
        self.dst=root/"older";self.dst.mkdir()
        self.contents={
          "legacy":{"bridge.py":b"legacy", "DESKTOP.cmd":b"old-launch"},
          "v0.3.0":{"bridge.py":b"v03", "DESKTOP.cmd":b"v03-launch", "relay_runtime.py":b"v03-runtime"},
          "v0.4.0":{"bridge.py":b"v04", "DESKTOP.cmd":b"v04-launch", "relay_runtime.py":b"v04-runtime","task_metrics.py":b"v04-metrics"},
          "v0.5.0":{"bridge.py":b"v05", "DESKTOP.cmd":b"v05-launch", "relay_runtime.py":b"v05-runtime","task_metrics.py":b"v05-metrics","test_fragment_v05.py":b"new-test"},
        }
        self.bases={name:{k:h(v) for k,v in d.items()} for name,d in self.contents.items() if name!="v0.5.0"}
        self.new={k:h(v) for k,v in self.contents["v0.5.0"].items()}
        for n,b in self.contents["v0.5.0"].items():(self.src/n).write_bytes(b)
        m={"version":"0.5.0","bases":self.bases,"files":self.new}
        (self.src/"SOURCE_MANIFEST.json").write_text(json.dumps(m),encoding="utf8")
        (self.dst/"private-state").mkdir()
        (self.dst/"private-state"/"state.db").write_bytes(b"state-sentinel")
        (self.dst/"private-state"/"config.json").write_bytes(b"auth-sentinel")
        (self.dst/".venv").mkdir()
        (self.dst/".venv"/"fixture.txt").write_bytes(b"venv-sentinel")
    def profile(self,name):
        for n,b in self.contents[name].items():(self.dst/n).write_bytes(b)
    def check(self,name):
        for n,b in self.contents[name].items():self.assertEqual((self.dst/n).read_bytes(),b)
        for n in set(self.new)-set(self.contents[name]):self.assertFalse((self.dst/n).exists())
        self.assertEqual((self.dst/"private-state"/"state.db").read_bytes(),b"state-sentinel")
        self.assertEqual((self.dst/"private-state"/"config.json").read_bytes(),b"auth-sentinel")
        self.assertEqual((self.dst/".venv"/"fixture.txt").read_bytes(),b"venv-sentinel")
    def apply(self,name):
        return u.apply_release(self.src,self.dst,self.bases[name],self.new,name)
    def test_v04_direct(self):
        self.profile("v0.4.0")
        self.assertEqual(u.manifest(self.src),(self.bases,self.new))
        self.assertEqual(u.select_base(self.src,self.dst,self.bases,self.new),"v0.4.0")
        backup=self.apply("v0.4.0")
        self.assertEqual(set(x.name for x in backup.iterdir()),set(self.bases["v0.4.0"]))
        self.check("v0.5.0")
        self.assertIsNone(u.select_base(self.src,self.dst,self.bases,self.new))
    def test_legacy_direct(self):
        self.profile("legacy")
        self.assertEqual(u.select_base(self.src,self.dst,self.bases,self.new),"legacy")
        self.apply("legacy");self.check("v0.5.0")
    def test_v03_direct(self):
        self.profile("v0.3.0")
        self.assertEqual(u.select_base(self.src,self.dst,self.bases,self.new),"v0.3.0")
        self.apply("v0.3.0");self.check("v0.5.0")
    def test_local_change_refused(self):
        self.profile("v0.4.0")
        (self.dst/"bridge.py").write_bytes(b"edited")
        with self.assertRaises(u.UpdateError):u.select_base(self.src,self.dst,self.bases,self.new)
        self.assertEqual((self.dst/"bridge.py").read_bytes(),b"edited")
    def test_atomic_marker_pre_publish_failure(self):
        self.profile("v0.4.0")
        with patch("upgrade_v05.publish_marker",side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):self.apply("v0.4.0")
        self.check("v0.4.0")
        self.assertFalse((self.dst/u.MARKER).exists())
    def test_marker_atomic_publication(self):
        plan=self.dst/u.MARKER
        payload=b'{"valid":"complete"}'
        method="rename" if os.name=="nt" else "link"
        real=getattr(os,method)
        def verify_then_publish(src,dst):
            self.assertFalse(pathlib.Path(dst).exists())
            self.assertEqual(pathlib.Path(src).read_bytes(),payload)
            return real(src,dst)
        with patch.object(u.os,method,side_effect=verify_then_publish):
            u.publish_marker(plan,payload)
        self.assertEqual(plan.read_bytes(),payload)
        with self.assertRaises(FileExistsError):u.publish_marker(plan,b"unrelated")
        self.assertEqual(plan.read_bytes(),payload)
    def test_interrupt_after_atomic_marker_publication(self):
        self.profile("legacy")
        real=u.publish_marker
        def publish_then_interrupt(*args):
            real(*args);raise KeyboardInterrupt()
        with patch("upgrade_v05.publish_marker",side_effect=publish_then_interrupt):
            with self.assertRaises(KeyboardInterrupt):self.apply("legacy")
        self.check("legacy")
        self.assertFalse((self.dst/u.MARKER).exists())
    def test_replace_then_interrupt_restores_exact_sources(self):
        self.profile("v0.4.0")
        real=os.replace;failed=False
        def replace_then_interrupt(src,dst):
            nonlocal failed
            real(src,dst)
            if not failed and pathlib.Path(dst).parent==self.dst:
                self.assertTrue((self.dst/u.MARKER).is_file())
                failed=True;raise KeyboardInterrupt()
        with patch("upgrade_v05.os.replace",side_effect=replace_then_interrupt):
            with self.assertRaises(KeyboardInterrupt):self.apply("v0.4.0")
        self.assertTrue(failed);self.check("v0.4.0")
        self.assertFalse((self.dst/u.MARKER).exists())
    def test_recover_mixed_interrupted_source_only(self):
        self.profile("v0.4.0")
        backup=self.dst.parent/(self.dst.name+"-source-backup-20261227-123456-abc123")
        backup.mkdir()
        for n,b in self.contents["v0.4.0"].items():(backup/n).write_bytes(b)
        (self.dst/"bridge.py").write_bytes(self.contents["v0.5.0"]["bridge.py"])
        (self.dst/"test_fragment_v05.py").write_bytes(self.contents["v0.5.0"]["test_fragment_v05.py"])
        changed=[n for n,d in self.new.items() if self.bases["v0.4.0"].get(n)!=d]
        info={"version":"0.5.0","base_version":"v0.4.0","source_backup":backup.name,
            "manifest_sha256":u.sha(self.src/"SOURCE_MANIFEST.json"),"files_to_replace":changed}
        u.publish_marker(self.dst/u.MARKER,json.dumps(info).encode())
        self.assertEqual(u.recover_interrupted(self.src,self.dst,self.bases,self.new),backup)
        self.check("v0.4.0")
        self.assertFalse((self.dst/u.MARKER).exists())
