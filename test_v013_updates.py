"""Isolated regression tests. Fake HTTP responses and synthetic temporary roots only."""
import contextlib
import io
import sys
import tempfile
import unittest
import urllib.error
from datetime import datetime, timezone
from email.message import Message
from email.utils import format_datetime
from pathlib import Path
from unittest.mock import Mock, patch

import update_engine as u
import update_manager as m
from test_updates import Fake, TEST_KEY
from release_identity import pub


def response_error(code, headers=None):
    msg = Message()
    for k, v in (headers or {}).items():
        msg[k] = str(v)
    return urllib.error.HTTPError("https://api.github.com/repos/" + u.REPO, code, "fixture", msg, io.BytesIO())


class Counted:
    def __init__(self, fake):
        self.fake = fake
        self.calls = []

    def __call__(self, endpoint, binary=False):
        self.calls.append((endpoint, binary))
        return self.fake(endpoint, binary)


class UpdaterRegressionTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name).resolve()
        for p in (patch.object(u, "BASE_VERSION", "0.9.1"),
                  patch.object(u, "PUBLISHER_KEY", pub(TEST_KEY))):
            p.start()
            self.addCleanup(p.stop)
        self.fake = Fake(self.home, "0.13.0")

    def fetch_error(self, code, headers=None):
        opener = Mock()
        opener.open.side_effect = response_error(code, headers)
        with patch.object(m.urllib.request, "build_opener", return_value=opener):
            with self.assertRaises(m.FetchError) as result:
                m.github("")
        return result.exception

    def test_rate_limit_primary_vs_forbidden_vs_http(self):
        self.assertEqual(str(self.fetch_error(403)), "github_forbidden")
        self.assertEqual(str(self.fetch_error(403, {"X-RateLimit-Remaining":"3"})), "github_forbidden")
        with patch.object(m.time, "time", return_value=1000):
            err = self.fetch_error(403, {"X-RateLimit-Remaining":"0", "X-RateLimit-Reset":"1180"})
            self.assertEqual(str(err), "github_rate_limited")
            self.assertEqual(err.retry_after, 182)
        self.assertEqual(str(self.fetch_error(404)), "github_http")

    def test_rate_limit_secondary_retry_header_numeric_date_bad_bounded(self):
        with patch.object(m.time, "time", return_value=1000):
            err = self.fetch_error(429, {"Retry-After":"900"})
            self.assertEqual(str(err), "github_rate_limited")
            self.assertEqual(err.retry_after, 902)
            date = format_datetime(datetime.fromtimestamp(1300, timezone.utc), usegmt=True)
            err = self.fetch_error(403, {"Retry-After":date})
            self.assertEqual(str(err), "github_rate_limited")
            self.assertEqual(err.retry_after, 302)
            for hint in ("-5", "nan", "bad", "99999999999999999999999999999"):
                self.assertEqual(self.fetch_error(429, {"Retry-After":hint}).retry_after, 60)
            self.assertEqual(self.fetch_error(429, {"Retry-After":"9999999999"}).retry_after, m.MAX_RETRY)

    def test_transport_offline_and_invalid_endpoint(self):
        opener = Mock()
        opener.open.side_effect = OSError("fixture")
        with patch.object(m.urllib.request, "build_opener", return_value=opener):
            with self.assertRaisesRegex(m.FetchError, "github_unavailable"):
                m.github("")
            with self.assertRaisesRegex(u.UpdateError, "origin"):
                m.github("/different")
        self.assertEqual(opener.open.call_count, 1)

    def test_persisted_backoff_suppresses_all_requests_and_expires(self):
        clock = Mock(return_value=1000)
        window = m.CheckWindow(self.home, clock)
        get = Mock(side_effect=m.FetchError("github_rate_limited", 120))
        with self.assertRaisesRegex(m.FetchError, "github_rate_limited"):
            window.guard(get)("")
        self.assertEqual(window.remaining(), 120)
        clock.return_value=1005
        after = m.CheckWindow(self.home, clock)
        self.assertEqual(after.remaining(), 115)
        with self.assertRaisesRegex(m.FetchError, "github_rate_limited"):
            after.guard(get)("/releases/latest")
        self.assertEqual(get.call_count, 1)
        clock.return_value=1120
        get.side_effect=None
        after.guard(get)("")
        self.assertEqual(get.call_count, 2)
        after.checked()
        self.assertEqual(m.CheckWindow(self.home, clock).remaining(), 0)
        self.assertTrue(m.CheckWindow(self.home, clock).recently_checked(m.AUTO_INTERVAL))

    def test_clock_rollback_and_invalid_backoff_record_bounded(self):
        clock=Mock(return_value=1000)
        window=m.CheckWindow(self.home,clock)
        window.block("signature")
        clock.return_value=900
        self.assertEqual(m.CheckWindow(self.home,clock).remaining(),m.ERROR_DELAY["signature"])
        u.put(self.home/u.CACHE/m.CHECK_STATE,dict(reason="github_rate_limited",observed=900,delay=10**10,last_checked=0))
        self.assertEqual(m.CheckWindow(self.home,clock).remaining(),0)

    def test_manager_rate_limit_truthful_and_no_repeated_thread(self):
        u.set_policy(self.home, True)
        manager=m.Manager(self.home,Mock())
        with patch.object(m,"_system_gh",return_value=None), patch.object(m,"github",side_effect=m.FetchError("github_rate_limited",300)) as get:
            manager.work("check_update")
            state=manager.view()
            self.assertFalse(state["update_busy"])
            self.assertIn("尚未确认最新版本", state["update_status"])
            self.assertIn("限制匿名 API", state["update_status"])
            self.assertGreater(state["update_retry_seconds"],0)
            # The check both manual and from polling cannot create another request.
            manager.begin("check_update")
            manager.begin("check_update",auto=True)
            restarted=m.Manager(self.home,Mock())
            restarted.begin("check_update")
            self.assertEqual(get.call_count,1)
            self.assertIn("尚未确认最新版本",restarted.view()["update_status"])

    def test_manager_invalid_origin_throttles_automatic_polling(self):
        u.set_policy(self.home,True)
        manager=m.Manager(self.home,Mock())
        self.fake.changed=True
        gh=Counted(self.fake)
        with patch.object(m,"github",gh):
            manager.work("check_update")
            manager.begin("check_update",auto=True)
        self.assertEqual(gh.calls,[("",False)])
        self.assertGreater(manager.view()["update_retry_seconds"],0)
        self.assertIn("身份不匹配",manager.view()["update_status"])

    def test_pending_reuse_only_after_fresh_origin_and_asset(self):
        gh=Counted(self.fake)
        self.assertEqual(u.download(self.home, gh), ("pending","0.13.0"))
        self.assertEqual(gh.calls,[("",False),("/releases/latest",False),("/releases/assets/123",True)])
        gh.calls.clear()
        self.assertEqual(u.download(self.home,gh),("pending","0.13.0"))
        self.assertEqual(gh.calls,[("",False),("/releases/latest",False)])
        gh.calls.clear()
        self.fake.changed=True
        with self.assertRaisesRegex(u.UpdateError,"origin"):
            u.download(self.home,gh)
        self.assertEqual(gh.calls,[("",False)])

    def test_damaged_pending_redownload_preserves_policy_and_version(self):
        gh=Counted(self.fake)
        u.download(self.home,gh)
        a=u.inspect_release(gh)
        (self.home/u.CACHE/(a.digest+".zip")).write_bytes(b"invalid")
        u.set_policy(self.home,True)
        self.assertTrue(m.Manager(self.home,Mock()).view()["update_enabled"])
        self.assertEqual(m.Manager(self.home,Mock()).view()["app_version"],"0.9.1")
        self.assertEqual(m.Manager(self.home,Mock()).view()["update_pending"],"")
        gh.calls.clear()
        self.assertEqual(u.download(self.home,gh),("pending","0.13.0"))
        self.assertEqual(len(gh.calls),3)
        self.assertEqual(m.Manager(self.home,Mock()).view()["update_pending"],"0.13.0")

    def test_retracted_candidate_clears_pointer_and_consent_not_zip(self):
        u.download(self.home,self.fake)
        a=u.inspect_release(self.fake)
        u.request_once(self.home)
        self.fake.version="0.9.1"
        self.assertEqual(u.download(self.home,self.fake),("latest","0.9.1"))
        for name in ("pending.json","once.json"):
            self.assertFalse((self.home/u.CACHE/name).exists())
        self.assertTrue((self.home/u.CACHE/(a.digest+".zip")).exists())
        self.assertEqual(m.Manager(self.home,Mock()).view()["update_pending"],"")

    def test_same_version_remap_blocked_persistent_but_recovery_allowed(self):
        u.download(self.home,self.fake)
        a=u.inspect_release(self.fake)
        u.request_once(self.home)
        changed=Fake(self.home,"0.13.0")
        changed.digest="sha256:"+"0"*64
        gh=Counted(changed)
        with self.assertRaisesRegex(u.UpdateError,"stale_asset"):
            u.download(self.home,gh)
        self.assertEqual(len(gh.calls),2)
        self.assertEqual(u.read(self.home/u.CACHE/"pending.json",{}),u.meta(a))
        self.assertEqual(u.read(self.home/u.CACHE/"once.json",{}),{"digest":a.digest})
        self.assertEqual(m.Manager(self.home,Mock()).view()["update_pending"],"")
        self.assertEqual(u.download(self.home,self.fake),("pending","0.13.0"))
        self.assertEqual(m.Manager(self.home,Mock()).view()["update_pending"],"0.13.0")

    def test_bootstrap_activation_rate_limit_preserves_pointer_and_consent(self):
        a=u.inspect_release(self.fake)
        u.download(self.home,self.fake)
        u.request_once(self.home)
        helper=u._bootstrap_update_helpers()
        @contextlib.contextmanager
        def idle(_):
            yield True
        get=Mock(side_effect=helper.FetchError("github_rate_limited",120))
        with patch.object(u,"github",get):
            for i in range(2):
                with self.assertRaisesRegex(u.UpdateError,"github_rate_limited"):
                    u.activate(self.home,lambda p:True,lock=idle)
            self.assertEqual(get.call_count,1)
        self.assertFalse(u.current(self.home))
        self.assertEqual(u.read(self.home/u.CACHE/"pending.json",{}),u.meta(a))
        self.assertEqual(u.read(self.home/u.CACHE/"once.json",{}),{"digest":a.digest})
        self.assertGreater(m.Manager(self.home,Mock()).view()["update_retry_seconds"],0)

    def test_bootstrap_metadata_mismatch_hides_candidate_across_restart(self):
        u.download(self.home,self.fake)
        a=u.inspect_release(self.fake)
        u.request_once(self.home)
        self.fake.digest="sha256:"+"0"*64
        @contextlib.contextmanager
        def idle(_):
            yield True
        with patch.object(u,"github",Counted(self.fake)):
            with self.assertRaisesRegex(u.UpdateError,"stale_asset"):
                u.activate(self.home,lambda p:True,lock=idle)
        self.assertFalse(u.current(self.home))
        self.assertEqual(u.read(self.home/u.CACHE/"pending.json",{}),u.meta(a))
        self.assertEqual(u.read(self.home/u.CACHE/"once.json",{}),{"digest":a.digest})
        self.assertEqual(m.Manager(self.home,Mock()).view()["update_pending"],"")

    def test_bootstrap_helper_is_not_public_ui_module(self):
        helper=u._bootstrap_update_helpers()
        self.assertIsNot(helper,m)
        self.assertIs(sys.modules.get("update_manager"),m)
        self.assertEqual(helper.__name__,"_wxd_bootstrap_update_helpers")

    def test_signed_slot_calls_legacy_validators_not_legacy_download(self):
        # ABI1 bootstrap already imported its own engine; this module must
        # not depend on new helpers in update_engine or on its old download.
        manager=m.Manager(self.home,Mock())
        gh=Counted(self.fake)
        with patch.object(u,"download",side_effect=AssertionError("old downloader not used")), patch.object(m,"github",gh):
            manager.work("check_update")
        self.assertEqual(manager.view()["update_pending"],"0.13.0")
        self.assertEqual(len(gh.calls),3)
        self.assertGreater(manager.view()["update_retry_seconds"],0)


if __name__=="__main__":
    unittest.main()
