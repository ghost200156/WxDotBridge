"""Multi-base upgrade and interrupted recovery. All paths synthetic."""
import hashlib,json,os,pathlib,tempfile,unittest
from unittest.mock import patch
import upgrade_v04 as u

def h(data):return hashlib.sha256(data).hexdigest()
class UpdateV04(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory(dir=".")
        self.addCleanup(self.tmp.cleanup)
        root=pathlib.Path(self.tmp.name).resolve()
        self.src=root/"release";self.dst=root/"live-fixture";self.src.mkdir();self.dst.mkdir()
        self.legacy={"bridge.py":b"legacy","desktop.py":b"legacy-ui","DESKTOP.cmd":b"legacy-launch"}
        self.v03={"bridge.py":b"v03","desktop.py":b"v03-ui","DESKTOP.cmd":b"v03-launch","relay_runtime.py":b"v03-runtime"}
        self.v04={"bridge.py":b"v04","desktop.py":b"v04-ui","DESKTOP.cmd":b"v04-launch","relay_runtime.py":b"v04-runtime","task_metrics.py":b"v04-metrics"}
        self.bases={"legacy":{k:h(v) for k,v in self.legacy.items()},"v0.3.0":{k:h(v) for k,v in self.v03.items()}}
        self.new={k:h(v) for k,v in self.v04.items()}
        for name,data in self.v04.items():(self.src/name).write_bytes(data)
        (self.src/"SOURCE_MANIFEST.json").write_text(json.dumps({"version":"0.4.0","bases":self.bases,"files":self.new}),encoding="utf8")
        (self.dst/"private-state").mkdir();(self.dst/"private-state"/"state.db").write_bytes(b"synthetic-exact-state")
        (self.dst/"private-state"/"instance.lock").write_bytes(b"0")
        (self.dst/".venv").mkdir();(self.dst/".venv"/"fixture.txt").write_bytes(b"synthetic-venv")
        self.profile(self.legacy)
    def profile(self,data):
        for name,body in data.items():(self.dst/name).write_bytes(body)
    def assert_private(self):
        self.assertEqual((self.dst/"private-state"/"state.db").read_bytes(),b"synthetic-exact-state")
        self.assertEqual((self.dst/".venv"/"fixture.txt").read_bytes(),b"synthetic-venv")
    def check(self,files):
        for n,v in files.items():self.assertEqual((self.dst/n).read_bytes(),v)
    def test_direct_legacy_upgrade_no_v03_required(self):
        self.assertEqual(u.manifest(self.src),(self.bases,self.new))
        self.assertEqual(u.select_base(self.src,self.dst,self.bases,self.new),"legacy")
        backup=u.apply_release(self.src,self.dst,self.bases["legacy"],self.new,"legacy")
        self.check(self.v04);self.assert_private()
        self.assertEqual(set(p.name for p in backup.iterdir()),set(self.legacy))
        self.assertIsNone(u.select_base(self.src,self.dst,self.bases,self.new))
    def test_v03_upgrade_and_mixed_source_refusal(self):
        self.profile(self.v03)
        self.assertEqual(u.select_base(self.src,self.dst,self.bases,self.new),"v0.3.0")
        (self.dst/"desktop.py").write_bytes(b"user-edited")
        with self.assertRaisesRegex(u.UpdateError,"source_hash_or_new_file_conflict"):
            u.select_base(self.src,self.dst,self.bases,self.new)
        self.assertEqual((self.dst/"desktop.py").read_bytes(),b"user-edited")
        self.profile(self.v03)
        u.apply_release(self.src,self.dst,self.bases["v0.3.0"],self.new,"v0.3.0")
        self.check(self.v04);self.assert_private()
    def test_replace_succeeds_before_interrupt_still_rolls_back(self):
        real=os.replace
        calls=[]
        def replace_then_interrupt(src,dest):
            calls.append((src,dest));real(src,dest)
            if len(calls)==1:raise KeyboardInterrupt()
        with patch("upgrade_v04.os.replace",side_effect=replace_then_interrupt):
            with self.assertRaises(KeyboardInterrupt):u.apply_release(self.src,self.dst,self.bases["legacy"],self.new,"legacy")
        self.check(self.legacy);self.assert_private()
        self.assertFalse((self.dst/"relay_runtime.py").exists())
        self.assertFalse((self.dst/u.MARKER).exists())
    def interrupted(self):
        backup=self.dst.parent/(self.dst.name+"-source-backup-20261227-123456-abcdef")
        backup.mkdir()
        for n,b in self.legacy.items():(backup/n).write_bytes(b)
        # Synthetic mid-install state: one old source replaced, one new source added.
        (self.dst/"bridge.py").write_bytes(self.v04["bridge.py"])
        (self.dst/"task_metrics.py").write_bytes(self.v04["task_metrics.py"])
        changed=[n for n,d in self.new.items() if n not in self.bases["legacy"] or self.bases["legacy"][n]!=d]
        info={"version":"0.4.0","base_version":"legacy","source_backup":backup.name,
              "manifest_sha256":u.sha(self.src/"SOURCE_MANIFEST.json"),"files_to_replace":changed}
        (self.dst/u.MARKER).write_text(json.dumps(info),encoding="utf8")
        return backup
    def test_recover_interrupted_source_only(self):
        backup=self.interrupted()
        self.assertEqual(u.recover_interrupted(self.src,self.dst,self.bases,self.new),backup)
        self.check(self.legacy);self.assert_private()
        self.assertFalse((self.dst/"task_metrics.py").exists())
        self.assertFalse((self.dst/u.MARKER).exists())
    def test_recover_refuses_user_edit_before_any_changes(self):
        self.interrupted()
        (self.dst/"desktop.py").write_bytes(b"new-local-work")
        with self.assertRaisesRegex(u.UpdateError,"recovery_user_change_refused"):
            u.recover_interrupted(self.src,self.dst,self.bases,self.new)
        self.assertEqual((self.dst/"desktop.py").read_bytes(),b"new-local-work")
        self.assertEqual((self.dst/"bridge.py").read_bytes(),self.v04["bridge.py"])
        self.assertTrue((self.dst/u.MARKER).exists());self.assert_private()
    def test_broken_link_new_filename_is_conflict(self):
        link=self.dst/"task_metrics.py"
        # Simulate a broken link: lexists is true but normal exists/is_file false.
        # Preflight must not choose legacy just because that path cannot resolve.
        original=u.present
        with patch("upgrade_v04.present",side_effect=lambda p:True if p==link else original(p)):
            with self.assertRaisesRegex(u.UpdateError,"source_hash_or_new_file_conflict"):
                u.select_base(self.src,self.dst,self.bases,self.new)
