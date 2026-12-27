"""Offline regression for attachment stop/expiry between DB claim and dispatch."""
import unittest
from unittest.mock import Mock, patch
from core import process, set_scope, WINDOW
from demo import DemoWx, DemoMail, NOW, event
import base64, struct, zlib
from core import Store


def fresh():
    s=Store(":memory:",str.encode,bytes.decode)
    s.activate_natural("fixture",NOW-20000,enable=True)
    s.put("mail_transport","app-password")
    s.c.commit()
    return s


def ingest(s,*events):
    return s.ingest({"msgs":list(events),"get_updates_buf":"fixture-cursor"},
                    "demo-owner","demo-bot",NOW)


def item():
    return {"type":2,"image_item":{"media":{"encrypt_query_param":"fixture",
            "aes_key":base64.b64encode(b"x"*16).decode("ascii")}}}


def chunk(tag,data):
    return struct.pack("!I",len(data))+tag+data+struct.pack("!I",zlib.crc32(tag+data))


PNG=b"\x89PNG\r\n\x1a\n"+chunk(b"IHDR",struct.pack("!2I5B",1,1,8,2,0,0,0))+chunk(b"IDAT",zlib.compress(b"\0\xff\0\0"))+chunk(b"IEND",b"")


class TestAttachmentDispatch(unittest.TestCase):
    def setUp(self):
        self.s=fresh()
        self.addCleanup(self.s.c.close)
        q=patch("socket.socket.connect",side_effect=AssertionError("offline only"))
        q.start()
        self.addCleanup(q.stop)
        set_scope(self.s,"media",True,NOW-2000)
        self.wx=DemoWx()
        self.mail=DemoMail()
        self.asset=("image","png","wechat-image.png",PNG)
        self.wx.download_media=Mock(return_value=self.asset)
        self.mail.send_attachment=Mock(return_value=("fixture-thread","fixture-sent"))
        self.wx.send_file=Mock(return_value="done")
        self.stopped=False
        self.now=NOW
        self.phase=self.s.phase

    def pass_once(self, **kwargs):
        process(self.s,self.mail,self.wx,lambda:self.now,
                lambda:self.stopped,**kwargs)

    def after_claim(self,old,new,action):
        # Inject the event only once, AFTER SQLite actually commits the claim.
        def wrapped(rid,observed,requested,**kwargs):
            committed=self.phase(rid,observed,requested,**kwargs)
            if committed and (observed,requested)==(old,new):
                action()
            return committed
        return patch.object(self.s,"phase",side_effect=wrapped)

    def inbound(self):
        self.assertEqual(ingest(self.s,event(item_list=[item()])),1)
        return self.s.rows("media_queued")[0]

    def outbound(self):
        self.assertEqual(ingest(self.s,event()),1)
        self.pass_once(read_mail=False)
        rid=self.mail.sent[0][0]
        self.mail.replies[rid]=("fixture-reply","Image",self.asset)
        self.pass_once(send_mail=False,wx_budget=1)
        return self.s.rows("file_reply_ready")[0]

    def test_inbound_pause_after_claim_resumes_once(self):
        j=self.inbound()
        with self.after_claim("media_queued","mail_sending",lambda:setattr(self,"stopped",True)):
            self.pass_once(read_mail=False)
        self.mail.send_attachment.assert_not_called()
        queued=self.s.rows("media_queued")
        self.assertEqual(len(queued),1)
        self.assertEqual((queued[0]["rid"],queued[0]["body"],queued[0]["ctx"]),(j["rid"],j["body"],j["ctx"]))
        self.stopped=False
        self.pass_once(read_mail=False)
        self.pass_once(read_mail=False)
        self.mail.send_attachment.assert_called_once_with(j["rid"],"",self.asset)
        self.assertEqual(len(self.s.rows("mailed")),1)

    def test_inbound_expiry_after_claim_does_not_send(self):
        j=self.inbound()
        with self.after_claim("media_queued","mail_sending",lambda:setattr(self,"now",j["created"]+WINDOW*1000)):
            self.pass_once(read_mail=False)
        self.mail.send_attachment.assert_not_called()
        row=self.s.rows("expired")[0]
        self.assertEqual(row["rid"],j["rid"])
        self.assertIsNone(row["body"])
        self.assertIsNone(row["ctx"])

    def test_outbound_pause_after_claim_resumes_once(self):
        j=self.outbound()
        with self.after_claim("file_reply_ready","wx_sending",lambda:setattr(self,"stopped",True)):
            self.pass_once(send_mail=False,read_mail=False)
        self.wx.send_file.assert_not_called()
        queued=self.s.rows("file_reply_ready")
        self.assertEqual(len(queued),1)
        self.assertEqual((queued[0]["rid"],queued[0]["outgoing_media"],queued[0]["ctx"]),(j["rid"],j["outgoing_media"],j["ctx"]))
        self.stopped=False
        self.pass_once(send_mail=False,read_mail=False)
        self.pass_once(send_mail=False,read_mail=False)
        self.wx.send_file.assert_called_once()
        self.assertEqual(len(self.s.rows("done")),1)
        self.assertIsNone(self.s.rows("done")[0]["outgoing_media"])

    def test_outbound_expiry_after_claim_does_not_send(self):
        j=self.outbound()
        with self.after_claim("file_reply_ready","wx_sending",lambda:setattr(self,"now",j["created"]+WINDOW*1000)):
            self.pass_once(send_mail=False,read_mail=False)
        self.wx.send_file.assert_not_called()
        row=self.s.rows("expired")[0]
        self.assertEqual(row["rid"],j["rid"])
        self.assertIsNone(row["outgoing_media"])
        self.assertIsNone(row["ctx"])


if __name__=="__main__":
    unittest.main()
