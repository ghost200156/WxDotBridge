"""Optional feature regression: all identities/attachments/headers are invented."""
import contextlib,base64,hashlib,io,struct,time,unittest,zlib
from email import policy
from email.message import EmailMessage
from email.parser import BytesParser
from datetime import datetime,timezone
from unittest.mock import patch,Mock
from cryptography.hazmat.primitives.ciphers import Cipher,algorithms,modes
from cryptography.hazmat.primitives import padding
from core import Store,BridgeError,set_scope,process,notices,notice_context
from demo import DemoMail,DemoWx,NOW,event
import weixin,appmail
from test_signals import red_pixel

OWNER="owner@gmail.com";DOT="bot@unit.dotmail.com";KEY=b"x"*16;PNG=red_pixel()
AUTH="mx.google.com; dkim=pass header.i=@unit.dotmail.com header.b=ABCDEF12; dmarc=pass header.from=unit.dotmail.com"
SIG="v=1; a=rsa-sha256; d=unit.dotmail.com; s=fixture; h=from:to:subject:message-id:date; b=ABCDEF12345678901234567890abcdef"
ID="a"*32
def fresh():
    s=Store(":memory:",str.encode,bytes.decode);s.activate_natural("fixture",NOW-20000,enable=True);s.put("mail_transport","app-password");s.c.commit();return s
def ingest(s,*events):return s.ingest({"msgs":list(events),"get_updates_buf":"mock-cursor"},"demo-owner","demo-bot",NOW)
def enc(raw):
    p=padding.PKCS7(128).padder();d=Cipher(algorithms.AES(KEY),modes.ECB()).encryptor()
    return d.update(p.update(raw)+p.finalize())+d.finalize()
def item():
    return {"type":2,"image_item":{"media":{"encrypt_query_param":"synthetic-parameter","aes_key":base64.b64encode(KEY).decode("ascii")}}}
def notification(changes=None,extra=None,subject=None,body="You have a new test notice."):
    pairs=[("Delivered-To",OWNER),("Received","from service.unit.dotmail.com by mx.google.com with ESMTPS id fixture; Sun, 01 Jan 2023 00:00:00 +0000"),
           ("Authentication-Results",AUTH),("DKIM-Signature",SIG),("From",DOT),("To",OWNER),("Subject",subject or "[WXD-NOTIFY:job:"+ID+"]"),("Message-ID","<fixture-notice@unit.dotmail.com>"),("Date",datetime.fromtimestamp((NOW-1000)/1000,tz=timezone.utc))]
    msg=EmailMessage(policy=policy.SMTP)
    for k,v in pairs:
        v=(changes or {}).get(k,v)
        if v is not None:msg[k]=v
    for k,v in extra or []:msg[k]=v
    msg.set_content(body);return msg
def mock_literal(raw,stamp,headers):
    part=raw.split(b"\r\n\r\n",1)[0]+b"\r\n\r\n" if headers else raw
    marker=b"BODY[HEADER.FIELDS (FROM TO)]<0>" if headers else b"BODY[]<0>"
    ts=datetime.fromtimestamp(stamp/1000,tz=timezone.utc).strftime("%d-%b-%Y %H:%M:%S %z").encode()
    meta=b"1 (UID 10 RFC822.SIZE "+str(len(raw)).encode()+b' INTERNALDATE "'+ts+b'" '+marker+b" {"+str(len(part)).encode()+b"}"
    return ("OK",[(meta,part),b")"])
class OptionalTests(unittest.TestCase):
    def setUp(self):
        self.s=fresh();self.addCleanup(self.s.c.close)
        q=patch("socket.socket.connect",side_effect=AssertionError("offline"));q.start();self.addCleanup(q.stop)
    def test_disabled_defaults_no_media_no_context_or_mail_read(self):
        self.assertEqual(ingest(self.s,event(item_list=[item()])),0)
        ingest(self.s,event());self.assertIsNone(notice_context(self.s,NOW))
        mail=Mock();notices(self.s,mail,Mock(),lambda:NOW,lambda:False);mail.notices.assert_not_called()
    def test_opt_in_consent_context_fresh_and_not_replay(self):
        s=self.s;set_scope(s,"notices",True,NOW-2000);ingest(s,event());c=notice_context(s,NOW);self.assertEqual(c[1],"fictional-context")
        mail=Mock();mail.notices.return_value=[("job",ID,"New role",NOW-500)];w=DemoWx()
        notices(s,mail,w,lambda:NOW,lambda:False);self.assertEqual(len(w.out),1);self.assertIn("New role",w.out[0][1])
        notices(s,mail,w,lambda:NOW+61000,lambda:False);self.assertEqual(len(w.out),1)
        set_scope(s,"notices",False,NOW);self.assertIsNone(notice_context(s,NOW))
    def test_no_unconfirmed_notification_replay(self):
        s=self.s;set_scope(s,"notices",True,NOW-2000);ingest(s,event())
        mail=Mock();mail.notices.return_value=[("job",ID,"New role",NOW-500)]
        w=Mock();w.send.side_effect=BridgeError("unknown")
        with self.assertRaises(BridgeError):notices(s,mail,w,lambda:NOW,lambda:False)
        self.assertEqual(len(s.rows("wx_unknown")),1)
        notices(s,mail,w,lambda:NOW+61000,lambda:False);w.send.assert_called_once()
    def test_old_messages_expired_context_and_non_owner_ignored(self):
        s=self.s;set_scope(s,"notices",True,NOW-500)
        ingest(s,event(),event(from_user_id="not-owner",create_time_ms=NOW-100))
        self.assertIsNone(notice_context(s,NOW))
        ingest(s,event(message_id="unique",create_time_ms=NOW-100))
        self.assertIsNotNone(notice_context(s,NOW))
        self.assertIsNone(notice_context(s,NOW+23*3600000))
    def test_notification_exact_gmail_auth_signed_routing_headers(self):
        def ok(m):return appmail._notice_header(BytesParser(policy=policy.default).parsebytes(m.as_bytes()),OWNER,DOT)
        self.assertEqual(ok(notification()),("job",ID))
        for changes in [{"From":"attacker@unit.dotmail.com"},{"From":"attacker@example.invalid"},{"To":"other@gmail.com"},
                        {"Authentication-Results":None},{"DKIM-Signature":None},{"Authentication-Results":AUTH.replace("header.b=ABCDEF12","header.b=ZZZZZZ99")},
                        {"DKIM-Signature":SIG.replace(":subject","")},{"DKIM-Signature":SIG+"; l=2"},
                        {"Received":None},{"Delivered-To":None},{"Subject":"[WXD-NOTIFY:other:"+ID+"]"}]:
            with self.subTest(changes=changes):self.assertIsNone(ok(notification(changes)))
        self.assertIsNone(ok(notification(extra=[("Authentication-Results",AUTH)])))
        self.assertIsNone(ok(notification(extra=[("Cc","other@gmail.com")])))
    def test_imap_receipt_server_date_and_metadata_then_body(self):
        raw=notification().as_bytes();m=appmail.AppMail(dict(owner_email=OWNER,dot_email=DOT),None,password="synthetic0000000",verify=False)
        c=Mock();c.uid.side_effect=[("OK",[b"10"]),mock_literal(raw,NOW-1000,True),mock_literal(raw,NOW-1000,False)]
        with patch.object(m,"_imap",return_value=contextlib.nullcontext(c)):
            self.assertEqual(list(m.notices(NOW-2000,NOW)),[("job",ID,"You have a new test notice.",NOW-1000)])
        c.reset_mock();c.uid.side_effect=[("OK",[b"10"]),mock_literal(raw,NOW-3000,True)]
        with patch.object(m,"_imap",return_value=contextlib.nullcontext(c)):
            self.assertEqual(list(m.notices(NOW-2000,NOW)),[])
        self.assertEqual(c.uid.call_count,2)
    def test_media_aes_png_real_mime_in_memory_and_reply_match(self):
        s=self.s;set_scope(s,"media",True,NOW-2000)
        self.assertEqual(ingest(s,event(item_list=[item()])),1)
        self.assertEqual(ingest(s,event(item_list=[item()])),0)
        smtp=Mock();smtp.send_message.return_value={}
        m=appmail.AppMail(dict(owner_email=OWNER,dot_email=DOT),None,password="synthetic0000000",verify=False)
        w=DemoWx();w.download_media=lambda ref:weixin.download_media(ref,get=lambda url:enc(PNG))
        with patch.object(m,"_smtp",return_value=contextlib.nullcontext(smtp)):
            process(s,m,w,lambda:NOW,read_mail=False)
        message=smtp.send_message.call_args.args[0];wire=message.as_bytes(policy=policy.SMTP)
        decoded=BytesParser(policy=policy.default).parsebytes(wire)
        attachments=list(decoded.iter_attachments());self.assertEqual(len(attachments),1)
        self.assertEqual(attachments[0].get_payload(decode=True),PNG)
        self.assertEqual(attachments[0].get_content_type(),"image/png")
        self.assertEqual(decoded["To"],DOT);self.assertNotIn(b"synthetic-parameter",wire)
        job=s.rows("mailed")[0];self.assertEqual(str(decoded["Subject"]),"[WXD:"+job["rid"]+"]")
        self.assertIsNone(job["body"])
        # Existing matched-reply return path, no actual Dot image recognition claimed.
        with patch.object(m,"reply_batch",return_value=[(job,("test-mid","red pixel received"))]):
            process(s,m,w,lambda:NOW,send_mail=False)
        self.assertEqual(w.out[0][1],"red pixel received")
    def test_cdn_restricts_hosts_keys_sizes_and_format(self):
        r=weixin.media_reference(2,item()["image_item"])
        for url in ("http://novac2c.cdn.weixin.qq.com/c2c/download?q=a","https://evil.invalid/c2c/download?encrypted_query_param=x","https://novac2c.cdn.weixin.qq.com/c2c/upload?encrypted_query_param=x","https://novac2c.cdn.weixin.qq.com@evil.invalid/c2c/download?encrypted_query_param=x"):
            getter=Mock()
            with self.assertRaises(BridgeError):weixin.download_media(dict(r,url=url),getter)
            getter.assert_not_called()
        for data in (b"bad",b"\0"*16,enc(b"MZ"+PNG),enc(PNG[:-4])):
            with self.assertRaises(BridgeError):weixin.download_media(r,lambda _:data)
        self.assertEqual(weixin.download_media(r,lambda _:enc(PNG))[3],PNG)
    def test_pdf_recognized_not_opened_and_voice_transcript_labeled(self):
        pdf=b"%PDF-1.4\nfixture\n%%EOF\n"
        raw={"file_name":"private-name.pdf","len":str(len(pdf)),"media":{"encrypt_query_param":"fixture","aes_key":base64.b64encode(KEY).decode()}}
        ref=weixin.media_reference(4,raw)
        self.assertNotIn("private-name",repr(ref))
        self.assertEqual(weixin.download_media(ref,lambda _:enc(pdf)),("application","pdf","wechat-file.pdf",pdf))
        s=self.s;set_scope(s,"media",True,NOW-2000)
        self.assertEqual(ingest(s,event(item_list=[{"type":3,"voice_item":{"text":"hello","media":{}}}])),1)
        m=DemoMail();process(s,m,DemoWx(),lambda:NOW,read_mail=False);self.assertIn("语音转写",m.sent[0][1])
        self.assertEqual(ingest(s,event(message_id="extra",item_list=[{"type":3,"voice_item":{"media":{"x":"y"}}}])),0)
    def test_media_opt_out_and_cancellation_no_plaintext_leak(self):
        s=self.s;set_scope(s,"media",True,NOW-2000)
        ingest(s,event(item_list=[item()]));set_scope(s,"media",False,NOW)
        m=Mock();w=Mock();process(s,m,w,lambda:NOW,read_mail=False)
        m.send.assert_not_called();m.send_attachment.assert_not_called();w.download_media.assert_not_called()
        self.assertEqual(len(s.rows("cancelled")),1)


    def test_matched_attachment_sends_only_after_text_ack_and_once(self):
        s=self.s;set_scope(s,"media",True,NOW-2000)
        ingest(s,event());m=DemoMail();w=DemoWx();w.send_file=Mock(return_value="done")
        process(s,m,w,lambda:NOW,read_mail=False);rid=m.sent[0][0]
        asset=("image","png","wechat-image.png",PNG)
        m.replies[rid]=("reply","Here is your image.",asset)
        process(s,m,w,lambda:NOW,send_mail=False,wx_budget=1)
        self.assertEqual(len(w.out),1);self.assertIn("附件",w.out[0][1]);w.send_file.assert_not_called()
        self.assertEqual(len(s.rows("file_reply_ready")),1)
        process(s,m,w,lambda:NOW,send_mail=False,wx_budget=1)
        w.send_file.assert_called_once();self.assertEqual(w.send_file.call_args.args[1][3],PNG)
        self.assertIsNone(s.rows("done")[0]["outgoing_media"])
        process(s,m,w,lambda:NOW)
        w.send_file.assert_called_once()

    def test_unconfirmed_text_never_uploads_file(self):
        s=self.s;set_scope(s,"media",True,NOW-2000);ingest(s,event());m=DemoMail();w=DemoWx()
        w.send=lambda *a:"wx_accepted_unconfirmed";w.send_file=Mock()
        process(s,m,w,lambda:NOW,read_mail=False);m.replies[m.sent[0][0]]=("reply","image",("image","png","wechat-image.png",PNG))
        process(s,m,w,lambda:NOW);w.send_file.assert_not_called()
        self.assertIsNone(s.rows("wx_accepted_unconfirmed")[0]["outgoing_media"])

    def test_upload_protocol_aes_and_exact_owner_file_item(self):
        w=Mock();w._pause_until=0.;w._base=weixin.DEFAULT_BASE;w._token="synthetic-token";w._owner="synthetic-owner"
        w._call.return_value="done";asset=("image","png","wechat-image.png",PNG)
        emitted={}
        def meta(base,endpoint,**kw):
            self.assertEqual(endpoint,"getuploadurl");info=kw["body"];emitted.update(info)
            self.assertEqual(info["rawsize"],len(PNG));self.assertEqual(info["to_user_id"],w._owner)
            return {"ret":0,"upload_param":"fixture"}
        def upload(url,filekey,cipher):
            self.assertEqual(filekey,emitted["filekey"]);self.assertEqual(len(cipher),emitted["filesize"])
            self.assertIn(filekey,url)
            d=Cipher(algorithms.AES(bytes.fromhex(emitted["aeskey"])),modes.ECB()).decryptor();u=padding.PKCS7(128).unpadder()
            self.assertEqual(u.update(d.update(cipher)+d.finalize())+u.finalize(),PNG)
            return "download-fixture"
        with patch("weixin.request",side_effect=meta):
            self.assertEqual(weixin.upload_file(w,"synthetic-ctx",asset,"f"*32,put=upload),"done")
        endpoint,body,timeout=w._call.call_args.args
        self.assertEqual(endpoint,"sendmessage")
        msg=body["msg"];self.assertEqual(msg["to_user_id"],w._owner);self.assertEqual(msg["context_token"],"synthetic-ctx")
        item=msg["item_list"][0];self.assertEqual(item["type"],4);self.assertEqual(item["file_item"]["len"],str(len(PNG)))
        w._call.reset_mock()
        with patch("weixin.request",return_value={"ret":0,"upload_full_url":"https://evil.invalid/c2c/upload?key=x"}):
            f=Mock()
            with self.assertRaises(BridgeError):weixin.upload_file(w,"synthetic-ctx",asset,"f"*32,put=f)
            f.assert_not_called();w._call.assert_not_called()

    def test_file_extraction_only_single_supported_attachment_bounded(self):
        msg=EmailMessage(policy=policy.SMTP);msg.set_content("short")
        msg.add_attachment(PNG,maintype="image",subtype="png",filename="ignored-filename.png")
        self.assertEqual(appmail._reply_media(msg),("image","png","wechat-image.png",PNG))
        msg.add_attachment(b"arbitrary",maintype="application",subtype="octet-stream",filename="bad.bin")
        self.assertIsNone(appmail._reply_media(msg))

    def test_old_runtime_reenable_does_not_restore_stale_scope(self):
        s=self.s;set_scope(s,"notices",True,NOW-2000);set_scope(s,"media",True,NOW-2000)
        ingest(s,event());self.assertIsNotNone(notice_context(s,NOW))
        # Simulate a pre-feature version's re-consent changing enabled_since.
        with s.tx():s.put("enabled_since",str(NOW-300))
        self.assertIsNone(notice_context(s,NOW))
        self.assertEqual(ingest(s,event(message_id="only-new",create_time_ms=NOW-100,item_list=[item()])),0)

    def test_upload_unknown_clears_bytes_no_retry(self):
        s=self.s;set_scope(s,"media",True,NOW-2000);ingest(s,event());m=DemoMail();w=DemoWx()
        w.send_file=Mock(side_effect=BridgeError("unknown"))
        process(s,m,w,lambda:NOW,read_mail=False);m.replies[m.sent[0][0]]=("reply","image",("image","png","wechat-image.png",PNG))
        with self.assertRaises(BridgeError):process(s,m,w,lambda:NOW)
        self.assertIsNone(s.rows("wx_unknown")[0]["outgoing_media"])
        process(s,m,w,lambda:NOW);w.send_file.assert_called_once()
