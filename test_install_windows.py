"""Installer path safety tests, no account or network operations."""
from pathlib import Path
import tempfile,unittest
from install_windows import target_for,InstallError
class InstallTests(unittest.TestCase):
    def test_never_overwrite_or_install_inside_bundle(self):
        with tempfile.TemporaryDirectory() as d:
            p=Path(d).resolve();root=p/"bundle";root.mkdir()
            for t in (root,root/"child",p):
                with self.subTest(t=t),self.assertRaises(InstallError):target_for(root,t)
            dst=p/"new path";self.assertEqual(target_for(root,dst),dst)
            dst.mkdir()
            with self.assertRaises(InstallError):target_for(root,dst)
    def test_missing_parent(self):
        with tempfile.TemporaryDirectory() as d:
            p=Path(d).resolve();root=p/"bundle";root.mkdir()
            with self.assertRaises(InstallError):target_for(root,p/"absent"/"child")
if __name__=="__main__":unittest.main()
