"""No sockets, no account access; verify only synthetic signals and the read boundary."""
import json,queue,unittest
from types import SimpleNamespace
from unittest.mock import patch,Mock
from pathlib import Path
import native_desktop as nd, task_metrics as tm
class MeasurementTests(unittest.TestCase):
    def test_per_stage_independent_counts_threshold_and_coverage(self):
        rows=[dict(phase="done",mail_ms=i,reply_ms=i,return_ms=i,total_ms=i*3) for i in range(1,21)]
        rows[0]["mail_ms"]=None
        rows.extend([dict(phase="mailed",total_ms=0),dict(phase="done",source="notice-v1",total_ms=1)])
        stats=tm.stage_stats(rows)
        self.assertEqual(stats["total_ms"],{"n":20,"p50":30,"p95":57})
        self.assertEqual(stats["mail_ms"],{"n":19,"p50":11,"p95":None})
        self.assertEqual(stats["return_ms"]["p95"],19)
        self.assertEqual(tm.stage_stats([{}]*100+rows)["total_ms"]["n"],0)
    def test_idle_intervals_and_sleep_gap(self):
        s=tm.ProcessSampler()
        for x in [(0,0,True),(.5,.25,True),(2,1,True),(4,2,False),(6,3,True),(100,4,True)]:
            s.observe(*x)
        self.assertIsNone(s.cpu)
        self.assertEqual((s.idle_wall,s.idle_cpu,s.idle_n),(2,1,1))
        report=tm.performance_summary(tm.stage_stats([]),s,None,{"route_changes":"demo-secret"})
        self.assertNotIn("demo-secret",report);self.assertIn("50.0%",report)
        self.assertIn("工作集 —",report);self.assertEqual(report.count("P95 —"),4)
    def test_scoped_reads_do_not_read_history_or_emit_report_for_hidden_pages(self):
        client=nd.Session(Path.cwd()/"not-a-real-fixture")
        snapshot=nd.ui.demo_snapshot();snapshot["counts"]={}
        with patch.object(client.updates,"begin"),patch.object(nd,"check_location"),patch.object(nd.backend,"snapshot",return_value=snapshot),patch.object(nd.backend,"recent_tasks") as tasks,patch.object(nd,"process_working_set") as rss,patch.object(nd.Path,"exists",return_value=True):
            tasks.return_value=[]
            for page in ("connections","settings","hidden"):
                result=json.loads(client.read(page+"|all"))
                self.assertEqual((result["rows"],result["copyText"],result["performance_summary"]),([],"",""))
            rss.assert_not_called();tasks.assert_not_called()
            client.read("jobs|pending");tasks.assert_called_once_with(client.base,"pending");rss.assert_not_called()
            client.read("home|all");tasks.assert_called_with(client.base,"all",limit=3)
            rss.return_value=10485760
            result=json.loads(client.read("diagnostics|all"))
            self.assertIn("10.0 MiB",result["copyText"])
            for v in (snapshot["dot"],snapshot["owner"]):
                self.assertNotIn(v,result["copyText"])
            with self.assertRaises(ValueError):client.read("bad|all")
    def test_retry_does_not_create_worker_and_uses_bounded_queue(self):
        client=nd.Session(Path.cwd()/"not-a-real-fixture")
        rid="c"*32
        client.command("retry_queued",rid)
        self.assertTrue(client.retry_requests.empty())
        client.running=True;client.active="run"
        client.command("retry_queued","invalid")
        self.assertTrue(client.retry_requests.empty())
        client.command("retry_queued",rid);client.command("retry_queued","d"*32)
        self.assertEqual(client.retry_requests.get_nowait(),rid)
        self.assertTrue(client.retry_requests.empty());self.assertIsNone(client.worker)
        client.cancel.set();client.command("retry_queued",rid);self.assertTrue(client.retry_requests.empty())
if __name__=="__main__":unittest.main()
