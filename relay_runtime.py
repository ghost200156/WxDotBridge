"""Relay scheduler: one SQLite owner and one read-only polling thread."""
from __future__ import annotations
import queue, threading, time, math, contextlib
import core
from bridge import millis
from weixin import NetworkError, SessionPaused

def run_relay(store, mail_factory, wx_factory, binding, cancel, emit=lambda kind,payload:None,
              *, cycle_seconds=2., poll_gap=1., backoff_base=1., backoff_cap=30., max_retries=6, on_pause=None):
    """Only caller thread may access store, mailbox or send-side WX.
    Poll batches are acknowledged only after Store.ingest returns successfully.
    Cancellation waits for outstanding poll timeout; no detached threads.
    """
    state=dict(wechat="connecting",gmail="connecting",smtp="connecting",imap="connecting",retries=0,received=0,cycles=0,
               last_poll_ms=0,last_cycle_ms=0)
    retry_deadlines={"wechat":None,"gmail":None,"smtp":None,"imap":None}
    previous_payload=None
    lock=threading.Lock()
    wake=threading.Event()
    local_stop=threading.Event()
    poll_finished=threading.Event()
    handoff=queue.Queue(maxsize=1)
    fatal=[]
    def stopping():return cancel.is_set() or local_stop.is_set()
    def update(**values):
        with lock:state.update(values)
    def channel_status(channel,value):
        with lock:
            state[channel]=value
            retry_deadlines[channel]=None
        wake.set()
    def metric():
        nonlocal previous_payload
        with lock:
            payload=dict(state)
            now=time.monotonic()
            pending={k:max(0,math.ceil(v-now)) if v is not None else 0
                     for k,v in retry_deadlines.items()}
        mail_retries=[pending[k] for k in ("gmail","smtp","imap") if pending[k]>0]
        payload.update(wx_retry_in=pending["wechat"],gmail_retry_in=min(mail_retries,default=0),
                       smtp_retry_in=pending["smtp"],imap_retry_in=pending["imap"])
        if payload["gmail"]!="stopped":
            states={payload["gmail"],payload["smtp"],payload["imap"]}
            payload["gmail"]="backoff" if "backoff" in states else "connecting" if "connecting" in states else "online"
        payload["retry_in"]=min((v for v in pending.values() if v>0),default=0)
        # Emit countdown changes at whole-second resolution; no redundant events
        # while the caller services cancellation/queue readiness every 100ms.
        if payload!=previous_payload:
            previous_payload=payload
            emit("runtime",payload)
    def increment(key,amount=1):
        with lock:state[key]+=amount
    def wait(seconds):
        until=time.monotonic()+seconds
        while not stopping():
            remain=until-time.monotonic()
            if remain<=0:return True
            local_stop.wait(min(.1,remain))
        return False
    def backoff(channel,attempt):
        increment("retries")
        delay=min(backoff_cap,backoff_base*(2**(attempt-1)))
        with lock:
            state[channel]="backoff"
            retry_deadlines[channel]=time.monotonic()+delay
        wake.set()
        return delay
    def poll(cursor):
        try:
            wx=wx_factory()
            attempt=0
            while not stopping():
                started=time.monotonic()
                if attempt:channel_status("wechat","connecting")
                try:batch=wx.poll(cursor)
                except SessionPaused:raise
                except NetworkError:
                    attempt+=1
                    if attempt>max_retries:raise
                    if not wait(backoff("wechat",attempt)):break
                    continue
                attempt=0
                if stopping():break
                channel_status("wechat","online")
                update(last_poll_ms=int((time.monotonic()-started)*1000))
                ack=threading.Event()
                next_cursor=[]
                handoff.put_nowait((batch,ack,next_cursor))
                wake.set()
                while not stopping() and not ack.wait(.1):pass
                if stopping():break
                cursor=next_cursor[0]
                if not wait(poll_gap):break
        except BaseException as e:
            fatal.append(e)
            local_stop.set();wake.set()
        finally:
            try:channel_status("wechat","stopped")
            finally:poll_finished.set()

    store.recover()
    thread=threading.Thread(target=poll,args=(store.get("cursor"),),name="wx-read-poll",daemon=False)
    thread.start()
    mail=None
    send_wx=None
    startup_attempt=0
    read_cursor=[] # bounded, in-memory read fairness across receipt batches
    attempts={"smtp":0,"imap":0}
    due={"smtp":time.monotonic(),"imap":time.monotonic()}
    deadline=time.monotonic()
    next_notice=0.0
    main_error=None
    pause_recorded=False
    def persist_observed_pause():
        nonlocal pause_recorded
        if not pause_recorded and on_pause is not None and any(isinstance(e,SessionPaused) for e in fatal+[main_error]):
            on_pause()
            pause_recorded=True
    def close_mail():
        close=getattr(mail,"close",None)
        if callable(close):
            with contextlib.suppress(Exception):close()
    try:
        send_wx=wx_factory()
        while not stopping():
            try:batch,ack,next_cursor=handoff.get_nowait()
            except queue.Empty:pass
            else:
                if stopping():break
                count=store.ingest(batch,binding["owner"],binding["bot"],millis())
                # Must read cursor AFTER commit and before acknowledging.
                next_cursor.append(store.get("cursor"))
                increment("received",count)
                ack.set()
                # A newly accepted user message wakes the mail sender now,
                # rather than waiting for the next two-second idle cycle.
                # Never shortcut a channel's existing safe-retry deadline.
                if count and mail is not None and not attempts["smtp"]:
                    due["smtp"]=min(due["smtp"],time.monotonic())
                    deadline=min(deadline,time.monotonic())
                metric()
            if stopping():break
            now=time.monotonic()
            if now>=deadline:
                started=now
                if mail is None:
                    if startup_attempt:
                        channel_status("gmail","connecting");metric()
                    try:mail=mail_factory()
                    except core.RetryableNetworkError:
                        startup_attempt+=1
                        if startup_attempt>max_retries:raise
                        deadline=time.monotonic()+backoff("gmail",startup_attempt)
                    else:
                        startup_attempt=0
                        channel_status("gmail","online")
                        due=dict.fromkeys(due,time.monotonic())
                if mail is not None and not stopping():
                    ran=False
                    for channel,exc in (("smtp",core.PreSendNetworkError),("imap",core.ReadNetworkError)):
                        if stopping():break
                        if time.monotonic()<due[channel]:continue
                        ran=True
                        if attempts[channel]:
                            channel_status(channel,"connecting");metric()
                        try:
                            core.process(store,mail,send_wx,stop=stopping,
                                         send_mail=(channel=="smtp"),read_mail=(channel=="imap"),
                                         send_budget=4,read_budget=16,read_cursor=read_cursor,wx_budget=8,report=lambda code:emit("media",code))
                            if channel=="imap" and time.monotonic()>=next_notice and core.notice_context(store,millis()):
                                next_notice=time.monotonic()+60
                                try:core.notices(store,mail,send_wx,millis,stopping)
                                except (SessionPaused,core.ReadNetworkError):raise
                                except core.BridgeError:emit("notice","notice_rejected")
                        except exc:
                            if channel=="imap":close_mail()
                            attempts[channel]+=1
                            if attempts[channel]>max_retries:raise
                            due[channel]=time.monotonic()+backoff(channel,attempts[channel])
                        else:
                            attempts[channel]=0
                            channel_status(channel,"online")
                            due[channel]=time.monotonic()+cycle_seconds
                    # Both mail channels can be cooling down; ready verified
                    # replies still travel independently via the same DB worker.
                    if not ran and not stopping():
                        core.process(store,mail,send_wx,stop=stopping,send_mail=False,read_mail=False,wx_budget=8)
                    increment("cycles")
                    update(last_cycle_ms=int((time.monotonic()-started)*1000))
                    deadline=min(time.monotonic()+cycle_seconds,*due.values())
                metric()
            metric()
            wake.wait(min(.1,max(0,deadline-time.monotonic())))
            wake.clear()
    except BaseException as e:
        main_error=e
    finally:
        local_stop.set();wake.set()
        # Commit any already observed server pause before slow TLS logout or
        # waiting for another outstanding network request.
        pause_error=None
        try:persist_observed_pause()
        except BaseException as exc:pause_error=exc
        try:close_mail()
        except KeyboardInterrupt as exc:
            if main_error is None:main_error=exc
        # Repeated Ctrl+C must not release the worker lock while the poll
        # thread still holds an outstanding request. The dedicated completion
        # Event is stronger than is_alive after interrupted Windows join.
        while not poll_finished.is_set():
            try:poll_finished.wait(.1)
            except KeyboardInterrupt as exc:
                if main_error is None:main_error=exc
        while True:
            try:thread.join();break
            except KeyboardInterrupt as exc:
                if main_error is None:main_error=exc
        try:persist_observed_pause()
        except BaseException as exc:pause_error=exc
        channel_status("wechat","stopped")
        channel_status("gmail","stopped")
        channel_status("smtp","stopped")
        channel_status("imap","stopped")
        # A UI transport failure during shutdown may not hide a protocol pause
        # or the original delivery exception.
        try:metric()
        except BaseException as exc:
            if main_error is None:main_error=exc
        # Even if persistence failed, preserve SessionPaused so the outer
        # controller can retry its durable pause write while still holding lock.
    # SessionPaused from either path wins even if user requests stop concurrently.
    for err in fatal+[main_error]:
        if isinstance(err,SessionPaused):raise err
    if main_error is not None:raise main_error
    if fatal:raise fatal[0]
