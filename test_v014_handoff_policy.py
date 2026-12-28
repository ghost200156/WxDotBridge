"""Unit checks for policy + transport. All HTTP, GH and process launches are simulated."""
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch
import update_manager as m
import update_engine as u
from release_identity import pub
from test_updates import Fake, TEST_KEY

class HandoffPolicy(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home=Path(tmp.name).resolve()
        for patcher in (patch.object(u,"PUBLISHER_KEY",pub(TEST_KEY)),patch.object(u,"BASE_VERSION","0.9.1")):
            patcher.start();self.addCleanup(patcher.stop)
        self.api=Fake(self.home,"0.14.1")
        self.manager=m.Manager(self.home,lambda:None)
    def stage(self):
        with patch.object(m,"github",self.api):
            self.manager.work("check_update")

    def test_download_not_consent_but_once_or_autogrant(self):
        self.stage();self.assertFalse(self.manager.install_requested())
        self.manager.work("request_update");self.assertTrue(self.manager.install_requested())
        self.manager.work("toggle_updates");self.assertTrue(self.manager.install_requested())
        self.manager.work("toggle_updates");self.assertFalse(self.manager.install_requested())

    def test_handoff_one_spawn_in_process_no_second_concurrent_check(self):
        self.stage();self.manager.work("request_update")
        with patch.object(m,"spawn_handoff",return_value=True) as spawn:
            self.assertTrue(self.manager.handoff_if_idle(True))
            self.assertFalse(self.manager.handoff_if_idle(True))
            self.manager.begin("check_update")
            spawn.assert_called_once_with(self.home,True)
        self.assertFalse(self.manager.busy)

    def test_worker_launch_error_stays_in_ui_and_backs_off(self):
        self.stage();self.manager.work("request_update")
        with patch.object(m,"spawn_handoff",side_effect=OSError):
            self.assertFalse(self.manager.handoff_if_idle(False))
        self.assertFalse(self.manager.install_requested())
        self.assertIn("五分钟",self.manager.view()["update_status"])

    def test_retired_pending_uses_official_current_metadata_and_rechecks_zip(self):
        self.stage();(self.home/u.CACHE/"pending.json").unlink()
        get=Mock(side_effect=self.api)
        self.assertEqual(m.download_verified(self.home,get),("pending","0.14.1"))
        self.assertEqual([c.args for c in get.call_args_list],[("",),("/releases/latest",)])
        (self.home/u.CACHE/"pending.json").unlink()
        asset=u.inspect_release(self.api)
        (self.home/u.CACHE/(asset.digest+".zip")).write_bytes(b"bad")
        get.reset_mock();self.assertEqual(m.download_verified(self.home,get),("pending","0.14.1"))
        self.assertEqual(get.call_args_list[-1].args,("/releases/assets/123",True))

    def test_deferred_retries_once_at_deadline_not_after_six_hours(self):
        self.manager.window.clock=lambda:3000
        self.manager.window.state=("",0,2900)
        j={"phase":"deferred","until":2999,"reason":"github_rate_limited"}
        with patch.object(m,"_install_record",return_value=j):
            self.assertTrue(self.manager._deferred_check_due())
            self.manager.window.checked()
            self.assertFalse(self.manager._deferred_check_due())
            self.manager.window.state=("",0,2900)
            j["until"]=3100;self.assertFalse(self.manager._deferred_check_due())
            self.manager.pending="0.14.1";j["until"]=2999
            self.assertFalse(self.manager._deferred_check_due())

    def test_api_fallback_only_for_quota_not_arbitrary_http(self):
        for code in ("github_http","github_unavailable","github_forbidden"):
            with self.subTest(code=code),patch.object(m,"github",side_effect=m.FetchError(code,123)),patch.object(m,"_system_gh") as finder:
                with self.assertRaisesRegex(m.FetchError,code): m.official_get()("")
                finder.assert_not_called()

    def test_quota_fallback_gh_only_uses_official_asset_and_keeps_real_validators(self):
        gh=Mock(side_effect=lambda _exe,endpoint,binary,_limit:self.api(endpoint,binary))
        with patch.object(m,"github",side_effect=m.FetchError("github_rate_limited",300)) as anon,patch.object(m,"_system_gh",return_value=Path("gh.exe")),patch.object(m,"_gh_read",gh):
            fetch=m.official_get()
            with self.assertRaisesRegex(u.UpdateError,"origin"): fetch("/releases/assets/9",True)
            result=m.download_verified(self.home,fetch)
            self.assertEqual(result,("pending","0.14.1"))
            self.assertEqual(anon.call_count,1)
            self.assertEqual([x.args[1] for x in gh.call_args_list],["","/releases/latest","/releases/assets/123"])
            with self.assertRaisesRegex(u.UpdateError,"origin"): fetch("/releases/assets/9",True)
            u.payload(self.home,u.asset_from(u.read(self.home/u.CACHE/"pending.json",{})))

    def test_fallback_does_not_hide_quota_or_allow_cross_repo(self):
        with patch.object(m,"github",side_effect=m.FetchError("github_rate_limited",333)),patch.object(m,"_system_gh",return_value=Path("gh.exe")),patch.object(m,"_gh_read",side_effect=OSError()):
            with self.assertRaisesRegex(m.FetchError,"github_rate_limited") as ctx:m.official_get()("")
            self.assertEqual(ctx.exception.retry_after,333)
        with patch.object(m,"github",side_effect=m.FetchError("github_rate_limited",333)),patch.object(m,"_system_gh",return_value=Path("gh.exe")),patch.object(m,"_gh_read",return_value={"id":13,"private":False,"full_name":u.REPO}):
            with self.assertRaisesRegex(u.UpdateError,"origin"):u.inspect_release(m.official_get())
if __name__=="__main__":unittest.main()
