"""Updater tests only use isolated temporary synthetic directories."""
import os,pathlib,tempfile,unittest
from unittest.mock import patch
import upgrade_v03 as u

class UpdateTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory(dir=".")
        self.addCleanup(self.tmp.cleanup)
        root=pathlib.Path(self.tmp.name).resolve()
        self.src=root/"release";self.dst=root/"existing"
        self.src.mkdir();self.dst.mkdir()
        (self.dst/"private-state").mkdir();(self.dst/"private-state"/"state.db").write_bytes(b"synthetic-immutable-state")
        (self.dst/"private-state"/"instance.lock").write_bytes(b"0")
        (self.dst/".venv").mkdir();(self.dst/".venv"/"fake.txt").write_bytes(b"synthetic-python")
        for name,data in {"bridge.py":b"old-bridge","desktop.py":b"old-desktop","DESKTOP.cmd":b"old-launch"}.items():
            (self.dst/name).write_bytes(data)
        self.old={name:u.sha(self.dst/name) for name in ("bridge.py","desktop.py","DESKTOP.cmd")}
        for name,data in {"bridge.py":b"new-bridge","desktop.py":b"new-desktop","DESKTOP.cmd":b"new-launch","relay_runtime.py":b"new-module"}.items():
            (self.src/name).write_bytes(data)
        self.new={name:u.sha(self.src/name) for name in ("bridge.py","desktop.py","DESKTOP.cmd","relay_runtime.py")}
    def test_upgrade_backup_preserves_state_and_venv(self):
        self.assertEqual(u.preflight(self.src,self.dst,self.old,self.new),"ready")
        backup=u.apply_release(self.src,self.dst,self.old,self.new)
        self.assertEqual(set(p.name for p in backup.iterdir()),set(self.old))
        for name,sha in self.old.items():self.assertEqual(u.sha(backup/name),sha)
        for name,sha in self.new.items():self.assertEqual(u.sha(self.dst/name),sha)
        self.assertEqual((self.dst/"private-state"/"state.db").read_bytes(),b"synthetic-immutable-state")
        self.assertEqual((self.dst/".venv"/"fake.txt").read_bytes(),b"synthetic-python")
        self.assertFalse((self.dst/u.MARKER).exists())
        self.assertIsNone(u.apply_release(self.src,self.dst,self.old,self.new))
    def test_source_changed_or_new_conflict_refused(self):
        (self.dst/"desktop.py").write_bytes(b"user-local-change")
        with self.assertRaisesRegex(u.UpdateError,"source_hash_changed"):
            u.apply_release(self.src,self.dst,self.old,self.new)
        self.assertEqual((self.dst/"desktop.py").read_bytes(),b"user-local-change")
        (self.dst/"desktop.py").write_bytes(b"old-desktop")
        (self.dst/"relay_runtime.py").write_bytes(b"user-local-new-file")
        with self.assertRaisesRegex(u.UpdateError,"new_file_conflict"):
            u.apply_release(self.src,self.dst,self.old,self.new)
        self.assertEqual((self.dst/"relay_runtime.py").read_bytes(),b"user-local-new-file")
    def test_partial_failure_rolls_back_exact_sources(self):
        original=os.replace;calls=[]
        def broken(src,dest):
            calls.append((src,dest))
            if len(calls)==2:raise OSError("synthetic source replacement failure")
            return original(src,dest)
        with patch("upgrade_v03.os.replace",side_effect=broken):
            with self.assertRaises(OSError):u.apply_release(self.src,self.dst,self.old,self.new)
        for name,digest in self.old.items():self.assertEqual(u.sha(self.dst/name),digest)
        self.assertFalse((self.dst/"relay_runtime.py").exists())
        self.assertFalse((self.dst/u.MARKER).exists())
    def test_interrupted_marker_refuses_update(self):
        (self.dst/u.MARKER).write_text("synthetic previous crash",encoding="utf8")
        with self.assertRaisesRegex(u.UpdateError,"interrupted_upgrade"):
            u.preflight(self.src,self.dst,self.old,self.new)
    @unittest.skipUnless(os.name=="nt","Windows lock/mutex")
    def test_existing_desktop_mutex_and_cli_lock_refuse(self):
        import msvcrt
        with u.exclusive_install(self.dst):
            with self.assertRaisesRegex(u.UpdateError,"close_existing_desktop_first"):
                with u.exclusive_install(self.dst):pass
        with (self.dst/"private-state"/"instance.lock").open("r+b") as f:
            msvcrt.locking(f.fileno(),msvcrt.LK_NBLCK,1)
            try:
                with self.assertRaisesRegex(u.UpdateError,"stop_existing_listener_first"):
                    with u.exclusive_install(self.dst):pass
            finally:f.seek(0);msvcrt.locking(f.fileno(),msvcrt.LK_UNLCK,1)
