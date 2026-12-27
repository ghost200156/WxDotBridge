"""Synthetic round trips through real bridge state, MIME and file adapters.

All identities, payloads, server receipts and I/O boundaries are fixtures.
No live Gmail, Dot, WeChat or CDN calls.
"""
import contextlib, base64, unittest
from email import policy
from email.parser import BytesParser
from unittest.mock import Mock, patch
import appmail, weixin
from core import BridgeError, PreSendNetworkError, process, set_scope
from demo import DemoMail, DemoWx, NOW, event
from test_appmail import fixture, literal
from test_optional_features import OWNER, DOT, KEY, PNG, fresh, ingest, enc, item


def one_page_pdf():
    # Valid minimal one-page PDF, no actions, external objects or attachments.
    data=bytearray(b"%PDF-1.4\n")
    stream=b"0 0 0 rg 10 10 30 30 re f"
    objects=[
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Count 1 /Kids [3 0 R] >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 100 100] /Contents 4 0 R >>",
        b"<< /Length "+str(len(stream)).encode()+b" >>\nstream\n"+stream+b"\nendstream",
    ]
    offsets=[]
    for i,body in enumerate(objects,1):
        offsets.append(len(data));data.extend(f"{i} 0 obj\n".encode()+body+b"\nendobj\n")
    xref=len(data)
    data.extend(b"xref\n0 5\n0000000000 65535 f \n")
    for offset in offsets:data.extend(f"{offset:010d} 00000 n \n".encode())
    data.extend(f"trailer\n<< /Size 5 /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode())
    return bytes(data)


class MediaRoundtrip(unittest.TestCase):
    def setUp(self):
        q=patch("socket.socket.connect",side_effect=AssertionError("fixture must be offline"))
        q.start();self.addCleanup(q.stop)

    def roundtrip(self,kind,subtype,data,incoming):
        s=fresh();self.addCleanup(s.c.close)
        set_scope(s,"media",True,NOW-2000)
        caption="Please review synthetic fixture."
        msg=event(item_list=[incoming,{"type":1,"text_item":{"text":caption}}])
        self.assertEqual(ingest(s,msg),1)
        self.assertEqual(ingest(s,msg),0)
        wx=weixin.WX(dict(owner="demo-owner",bot="demo-bot",base=weixin.DEFAULT_BASE,token="fictional"))
        mail=appmail.AppMail(dict(owner_email=OWNER,dot_email=DOT),s,password="synthetic0000000",verify=False)
        self.addCleanup(mail.close)
        smtp=Mock();smtp.send_message.return_value={}
        actual_download=weixin.download_media
        getter=Mock(return_value=enc(data))
        with patch.object(mail,"_smtp",return_value=contextlib.nullcontext(smtp)), patch.object(weixin,"download_media",side_effect=lambda ref:actual_download(ref,get=getter)):
            process(s,mail,wx,lambda:NOW,read_mail=False)
        getter.assert_called_once();smtp.send_message.assert_called_once()
        sent=smtp.send_message.call_args.args[0]
        raw=sent.as_bytes(policy=policy.SMTP)
        wire=BytesParser(policy=policy.default).parsebytes(raw)
        self.assertEqual(wire.get_body().get_content().strip(),caption)
        self.assertEqual(str(wire["To"]),DOT)
        attachments=list(wire.iter_attachments());self.assertEqual(len(attachments),1)
        self.assertEqual(attachments[0].get_content_type(),kind+"/"+subtype)
        self.assertEqual(attachments[0].get_payload(decode=True),data)
        self.assertNotIn(b"private-filename",raw)
        job=s.rows("mailed")[0];rid=job["rid"];self.assertIsNone(job["body"])
        # Actual MIME reply bytes and read-only IMAP SEARCH/PEEK, not mocked parser.
        reply=BytesParser(policy=policy.default).parsebytes(fixture(rid=rid,body="Fixture reply"))
        reply.add_attachment(data,maintype=kind,subtype=subtype,filename="private-filename."+subtype)
        reply_raw=reply.as_bytes(policy=policy.SMTP)
        imap=Mock();imap.uid.side_effect=[("OK",[b"10"]),literal(reply_raw,header=True),literal(reply_raw,header=False)]
        requests=[];uploads=[];reports=[]
        def request(base,endpoint,**kwargs):
            requests.append((endpoint,kwargs["body"]))
            return {"ret":0,"upload_param":"fixture"} if endpoint=="getuploadurl" else {"ret":0}
        actual_upload=weixin.upload_file
        store_asset=[]
        def put(url,filekey,cipher):
            uploads.append(len(cipher))
            return "fixture-result"
        def upload(obj,ctx,asset,rid,stop):
            store_asset.append(asset[3])
            return actual_upload(obj,ctx,asset,rid,stop=stop,put=put)
        with patch.object(mail,"_imap",return_value=contextlib.nullcontext(imap)), patch.object(weixin,"request",side_effect=request), patch.object(weixin,"upload_file",side_effect=upload):
            process(s,mail,wx,lambda:NOW,send_mail=False,wx_budget=1,report=reports.append)
            self.assertEqual([x[0] for x in requests],["sendmessage"])
            self.assertEqual(len(s.rows("file_reply_ready")),1)
            process(s,mail,wx,lambda:NOW,send_mail=False,wx_budget=1,report=reports.append)
            self.assertEqual([x[0] for x in requests],["sendmessage","getuploadurl","sendmessage"])
            self.assertEqual(store_asset,[data])
            self.assertEqual(len(uploads),1)
            self.assertEqual(len(s.rows("done")),1)
            self.assertIsNone(s.rows("done")[0]["outgoing_media"])
            self.assertEqual(reports,["media_file_confirmed"])
            final_file=requests[-1][1]["msg"]["item_list"][0]["file_item"]
            self.assertEqual(final_file["len"],str(len(data)))
            self.assertNotIn("private-filename",final_file["file_name"])
            self.assertEqual(requests[-1][1]["msg"]["to_user_id"],"demo-owner")
            process(s,mail,wx,lambda:NOW,send_mail=False,report=reports.append)
            self.assertEqual(len(uploads),1)
            self.assertEqual(imap.uid.call_count,3)

    def test_png_both_directions(self):
        self.roundtrip("image","png",PNG,item())

    def test_pdf_both_directions(self):
        pdf=one_page_pdf()
        self.roundtrip("application","pdf",pdf,{"type":4,"file_item":{"file_name":"private-filename.pdf","len":str(len(pdf)),"media":{"encrypt_query_param":"fixture","aes_key":base64.b64encode(KEY).decode("ascii")}}})

    def test_voice_transcript_and_url_are_plain_text_only(self):
        s=fresh();self.addCleanup(s.c.close)
        set_scope(s,"media",True,NOW-2000)
        self.assertEqual(ingest(s,event(item_list=[{"type":3,"voice_item":{"text":"hello fixture","media":{}}}])),1)
        self.assertEqual(ingest(s,event(message_id="voice-without-transcript",item_list=[{"type":3,"voice_item":{"media":{}}}])),0)
        self.assertEqual(ingest(s,event(message_id="plain-link",item_list=[{"type":1,"text_item":{"text":"https://fixture.invalid/article"}}])),1)
        mail=DemoMail();wx=DemoWx()
        with patch.object(weixin,"download_media") as download:
            process(s,mail,wx,lambda:NOW,read_mail=False)
            download.assert_not_called()
        sent=[text for _,text in mail.sent]
        self.assertTrue(any("hello fixture" in text for text in sent))
        self.assertIn("https://fixture.invalid/article",sent)

    def test_pre_send_failure_and_unknown_are_distinct_and_never_replayed(self):
        for exc,phase,report in [(PreSendNetworkError("fixture"),"cancelled","media_mail_unsent"),(BridgeError("fixture"),"mail_unknown","media_mail_unknown")]:
            with self.subTest(phase=phase):
                s=fresh();self.addCleanup(s.c.close);set_scope(s,"media",True,NOW-2000)
                ingest(s,event(item_list=[item()]));wx=DemoWx();wx.download_media=lambda _:("image","png","wechat-image.png",PNG)
                mail=DemoMail();mail.send_attachment=Mock(side_effect=exc)
                reports=[]
                with self.assertRaises(BridgeError):
                    process(s,mail,wx,lambda:NOW,read_mail=False,report=reports.append)
                self.assertEqual(reports,[report]);self.assertEqual(len(s.rows(phase)),1)
                self.assertIsNone(s.rows(phase)[0]["body"])
                process(s,mail,wx,lambda:NOW,read_mail=False,report=reports.append)
                mail.send_attachment.assert_called_once()

    def test_omitted_attachment_produces_text_guidance(self):
        s=fresh();self.addCleanup(s.c.close);set_scope(s,"media",True,NOW-2000)
        ingest(s,event());mail=DemoMail();wx=DemoWx();wx.send_file=Mock()
        process(s,mail,wx,lambda:NOW,read_mail=False)
        mail.replies[mail.sent[0][0]]=("fixture","Fixture reply",("application","pdf","fixture.pdf",b"not a pdf"))
        reports=[]
        process(s,mail,wx,lambda:NOW,report=reports.append)
        self.assertEqual(reports,["media_reply_omitted"])
        self.assertTrue(wx.out and "Gmail" in wx.out[0][1]);wx.send_file.assert_not_called()

if __name__=="__main__":unittest.main()
