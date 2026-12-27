"""Deterministic offline end-to-end demonstration, no network, disk or real IDs."""
from core import Store,process

NOW=1_900_000_000_000
def event(**replace):
    row={"from_user_id":"demo-owner","to_user_id":"demo-bot","message_id":"101",
         "create_time_ms":NOW-1000,"message_type":1,"message_state":2,
         "context_token":"fictional-context","item_list":[{"type":1,"text_item":{"text":"/dot 今晚复习什么？"}}]}
    return dict(row,**replace)

class DemoMail:
    def __init__(self):self.sent=[];self.replies={}
    def send(self,rid,body):
        self.sent.append((rid,body));return "test-thread-"+rid,"test-sent-"+rid
    def reply(self,j):return self.replies.get(j["rid"])
class DemoWx:
    def __init__(self):self.out=[]
    def send(self,ctx,body,rid):self.out.append((ctx,body,rid));return "done"

def demo():
    s=Store(":memory:",str.encode,bytes.decode);m=DemoMail();w=DemoWx()
    s.activate_natural("offline",NOW-10_000,enable=True)
    own=event(item_list=[{"type":1,"text_item":{"text":"今晚复习什么？"}}])
    msgs=[own,event(from_user_id="unbound"),event(group_id="group"),own]
    batch={"get_updates_buf":"offline-cursor","msgs":msgs}
    assert s.ingest(batch,"demo-owner","demo-bot",NOW)==1
    process(s,m,w,lambda:NOW);assert len(m.sent)==1 and len(w.out)==0
    rid,body=m.sent[0];m.replies[rid]=("demo-reply-id","模拟答复：先复习线程池。")
    process(s,m,w,lambda:NOW);s.ingest(batch,"demo-owner","demo-bot",NOW);process(s,m,w,lambda:NOW)
    assert len(m.sent)==len(w.out)==1 and w.out[0][1]==m.replies[rid][1] and s.rows("done")
    print("离线演示通过：本人直接发私聊文字 → 模拟邮件 → 同任务模拟答复 → 模拟微信。")
    print("陌生人、群聊和重复消息均未转发。没有联网、绑定账号或发送任何真实消息。")
    s.c.close()

