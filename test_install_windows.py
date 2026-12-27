"""Installer path safety tests, no account or network operations."""
from pathlib import Path
import tempfile,unittest,subprocess
from unittest.mock import patch
import install_windows as installer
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
    def test_failed_optional_desktop_launch_keeps_incomplete_gate(self):
        with tempfile.TemporaryDirectory() as tmp:
            base=Path(tmp).resolve();bundle=base/"bundle";bundle.mkdir();dst=base/"new install"
            def fail_launch(argv,**kwargs):
                self.assertEqual(kwargs["cwd"],dst)
                self.assertEqual(argv[-2:],["DESKTOP.cmd","--smoke-test"])
                self.assertFalse((dst/"WXD_UPGRADE_IN_PROGRESS.json").exists())
                raise subprocess.CalledProcessError(1,argv)
            with patch.object(installer,"preflight"),patch.object(installer,"planned",return_value=[]), \
                 patch.object(installer,"run"),patch.object(subprocess,"run",side_effect=fail_launch):
                with self.assertRaises(subprocess.CalledProcessError):installer.install(bundle,dst,smoke=True)
                self.assertTrue((dst/"WXD_UPGRADE_IN_PROGRESS.json").is_file())
                with self.assertRaises(InstallError):installer.install(bundle,dst)
if __name__=="__main__":unittest.main()
