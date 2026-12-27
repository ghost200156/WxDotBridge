import contextlib, io, struct, tempfile, unittest, zlib
from pathlib import Path
from email.message import EmailMessage
from email import policy
from unittest.mock import patch
from core import Store, BridgeError, process
from demo import DemoMail,DemoWx,NOW,event
from mail import _plain_reply
from task_metrics import duration_stats
from gmail_net import Route,route_observation
import native_desktop as nd

def red_pixel():
    def chunk(tag,data):return struct.pack("!I",len(data))+tag+data+struct.pack("!I",zlib.crc32(tag+data))
    return b"\x89PNG\r\n\x1a\n"+chunk(b"IHDR",struct.pack("!2I5B",1,1,8,2,0,0,0))+chunk(b"IDAT",zlib.compress(b"\0\xff\0\0"))+chunk(b"IEND",b"")
class SignalTests(unittest.TestCase):
    def test_confirmed_observations_not_estimates(self):
        rows=[{"phase":"done","total_ms":n} for n in range(1,21)]
        self.assertEqual(duration_stats(rows),{"n":20,"p50":10,"p95":19})
        self.assertEqual(duration_stats(rows[:19])["p95"],None)
        self.assertEqual(duration_stats([{"phase":"wx_unknown","total_ms":-1},{"phase":"done","total_ms":None}]),{"n":0,"p50":None,"p95":None})
    def test_route_change_same_type_not_logged_as_address(self):
        with patch("gmail_net.route_for",return_value=Route("http","127.0.0.1",3455)):r=route_observation()
        with patch("gmail_net.route_for",return_value=Route("http","127.0.0.1",3456)):s=route_observation()
        self.assertEqual(r[0],s[0]);self.assertNotEqual(r[1],s[1]);self.assertIsInstance(r[1],int)
    def test_queued_receipt_is_local_once(self):
        with tempfile.TemporaryDirectory() as t:
            s=nd.Session(Path(t)/"fixture");s.emit("runtime",{"received":2});s.emit("runtime",{"received":2})
            import json
            messages=json.loads(s.read("all"))["messages"]
            self.assertEqual(sum("本机已入队 2 条" in m for m in messages),1)
            self.assertFalse(any("已入队" in m for m in json.loads(s.read("all"))["messages"]))
    def test_specific_pixel_file_voice_are_not_sent_as_text(self):
        png=red_pixel();self.assertEqual(zlib.decompress(png[png.index(b"IDAT")+4:png.index(b"IEND")-8]),b"\0\xff\0\0")
        s=Store(":memory:",str.encode,bytes.decode);self.addCleanup(s.c.close)
        s.activate_natural("fixture",NOW-10000,enable=True);m=DemoMail();w=DemoWx()
        rows=[event(message_id=str(i),item_list=[item]) for i,item in enumerate([
            {"type":2,"image_item":{"bytes":png}},{"type":3,"voice_item":{"voice_data":b"fixture"}},
            {"type":4,"file_item":{"file_name":"secret-fixture.txt","bytes":b"fixture"}}])]
        rows.append(event(message_id="mix",item_list=[{"type":1,"text_item":{"text":"look"}},{"type":2,"image_item":{"bytes":png}}]))
        with patch("socket.socket.connect",side_effect=AssertionError("no network")):
            self.assertEqual(s.ingest({"msgs":rows,"get_updates_buf":"fixture-cursor"},"demo-owner","demo-bot",NOW),0)
            process(s,m,w,lambda:NOW);self.assertEqual((m.sent,w.out),([],[]))
    def test_dotmail_mime_plain_caption_only_never_png_payload(self):
        msg=EmailMessage(policy=policy.SMTP);msg.set_content("Here is the result.")
        msg.add_attachment(red_pixel(),maintype="image",subtype="png",filename="private-fixture.png")
        self.assertEqual(_plain_reply(msg.as_bytes()),"Here is the result.")
        bare=EmailMessage(policy=policy.SMTP);bare.set_content(red_pixel(),maintype="image",subtype="png")
        with self.assertRaises(BridgeError):_plain_reply(bare.as_bytes())
