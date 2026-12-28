"""Relay scheduler: one SQLite owner and one read-only polling thread."""
from __future__ import annotations
import queue, threading, time, math, contextlib, re
import core
from bridge import millis
from weixin import NetworkError, SessionPaused

def retry_eligible(store,rid,now):
    """A queued text has not attempted SMTP DATA, including proven pre-send rollbacks.

    Source scope and expiry are still enforced by the existing processor.
    """
    if not isinstance(rid,str) or not re.fullmatch(r"[a-f0-9]{32}",rid):return False
    return store.c.execute(
        "SELECT 1 FROM jobs WHERE rid=? AND phase='queued' AND body IS NOT NULL "
        "AND ctx IS NOT NULL AND created>? AND created<=?",
        (rid,now-core.WINDOW*1000,now)).fetchone() is not None

def run_relay(store, mail_factory, wx_factory, binding, cancel, emit=lambda kind,payload:None,
              *, cycle_seconds=2., poll_gap=1., backoff_base=1., backoff_cap=30., max_retries=6, on_pause=None,
              retry_requests=None, continuous_recovery=False, route_probe=None,
              route_interval=5., resume_gap=90., wall_gap=10., drain=None, drained=None):
    """Only caller thread may access store, mailbox or send-side WX.
    Poll batches are acknowledged only after Store.ingest returns successfully.
    Cancellation waits for outstanding poll timeout; no detached threads.
    """
    state=dict(wechat="connecting",gmail="connecting",smtp="connecting",imap="connecting",retries=0,received=0,cycles=0,
               last_poll_ms=0,last_cycle_ms=0,reconnects=0,route_changes=0,wake_recoveries=0)
    retry_deadlines={"wechat":None,"gmail":None,"smtp":None,"imap":None}
    previous_payload=None
    lock=threading.Lock()
    wake=threading.Event()
    local_stop=threading.Event()
    poll_finished=threading.Event()
    handoff=queue.Queue(maxsize=1)
    fatal=[]
    def stopping():return cancel.is_set() or local_stop.is_set()
    def draining():return drain is not None and drain.is_set()
    def unfinished():
        # Identical terminal set to the immutable ABI-1 updater.
        return store.c.execute("SELECT 1 FROM jobs WHERE phase NOT IN ('done','cancelled','expired','disabled','mail_unknown','wx_unknown','wx_accepted_unconfirmed') LIMIT 1").fetchone() is not None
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
        delay=min(backoff_cap,backoff_base*(2**min(30,attempt-1)))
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
                # Stop initiating ingress during drain; keep the same cursor so
                # unfinished poll responses can be retrieved after restart.
                if draining():
                    local_stop.wait(.1);continue
                started=time.monotonic()
                if attempt:channel_status("wechat","connecting")
                try:batch=wx.poll(cursor)
                except SessionPaused:raise
                except NetworkError:
                    attempt+=1
                    if attempt>max_retries and not continuous_recovery:raise
                    if not wait(backoff("wechat",attempt)):break
                    continue
                if attempt:increment("reconnects")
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
    route=None
    route_blocked=False
    route_checked=0.
    last_loop=time.monotonic()
    last_wall=time.time()
    manual_after=0.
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
                count=0 if draining() else store.ingest(batch,binding["owner"],binding["bot"],millis())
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
            # The sole DB owner observes the drain boundary after every
            # synchronous send/read; it never interrupts a write in flight.
            if draining() and not unfinished():
                if drained is not None:drained.set()
                break
            now=time.monotonic()
            wall=time.time()
            # Long idle / suspend gap or wall-clock jump: discard stale cached
            # read-only connection only after all outstanding writes returned.
            # Reject stale window eligibility before the next send via core.sweep.
            resumed=continuous_recovery and (now-last_loop>resume_gap or abs((wall-last_wall)-(now-last_loop))>wall_gap)
            last_loop,last_wall=now,wall
            route_changed=False
            if route_probe is not None and (resumed or now>=route_checked):
                observed=route_probe()
                route_checked=now+route_interval
                route_changed=route is not None and route!=observed
                route=observed
                route_blocked=observed[0]=="unsupported"
                if route_changed:increment("route_changes")
            if resumed:increment("wake_recoveries")
            if resumed or route_changed:
                close_mail();mail=None
                startup_attempt=0
                attempts=dict.fromkeys(attempts,0)
                due=dict.fromkeys(due,now);deadline=now
                for channel in ("gmail","smtp","imap"):channel_status(channel,"connecting")
            # Manual retry is only a bounded scheduler wake, checked by the
            # sole SQLite owner. Never restore any payload or modify any phase.
            if retry_requests is not None:
                try:rid=retry_requests.get_nowait()
                except queue.Empty:pass
                else:
                    if not retry_eligible(store,rid,millis()):
                        emit("retry","retry_not_safe")
                    elif route_blocked or now<manual_after or (
                            startup_attempt==0 and attempts["smtp"]==0):
                        emit("retry","retry_not_needed")
                    else:
                        # Keep normal queue ordering. One manual wake per five
                        # seconds; following safe failures keep normal backoff.
                        manual_after=now+5.
                        due["smtp"]=min(due["smtp"],now)
                        deadline=now
                        emit("retry","retry_wake_requested")
            if route_blocked:
                if mail is not None:
                    close_mail();mail=None
                update(gmail="backoff",smtp="backoff",imap="backoff")
                # Verified replies already matched can still return via WX.
                # No new Gmail traffic is attempted on an unsupported route.
                if now>=deadline:
                    core.process(store,None,send_wx,stop=stopping,send_mail=False,read_mail=False,wx_budget=8,report=lambda code:emit("media",code))
                    deadline=time.monotonic()+cycle_seconds
                metric()
                wake.wait(min(.1,max(0,deadline-time.monotonic())))
                wake.clear()
                continue
            if now>=deadline:
                started=now
                if mail is None:
                    if startup_attempt:
                        channel_status("gmail","connecting");metric()
                    try:mail=mail_factory()
                    except core.RetryableNetworkError:
                        startup_attempt+=1
                        if startup_attempt>max_retries and not continuous_recovery:raise
                        deadline=time.monotonic()+backoff("gmail",startup_attempt)
                    else:
                        if startup_attempt:increment("reconnects")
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
                            if channel=="imap" and not draining() and time.monotonic()>=next_notice and core.notice_context(store,millis()):
                                next_notice=time.monotonic()+60
                                try:core.notices(store,mail,send_wx,millis,stopping)
                                except (SessionPaused,core.ReadNetworkError):raise
                                except core.BridgeError:emit("notice","notice_rejected")
                        except exc:
                            if channel=="imap":close_mail()
                            attempts[channel]+=1
                            if attempts[channel]>max_retries and not continuous_recovery:raise
                            due[channel]=time.monotonic()+backoff(channel,attempts[channel])
                        else:
                            if attempts[channel]:increment("reconnects")
                            attempts[channel]=0
                            channel_status(channel,"online")
                            due[channel]=time.monotonic()+cycle_seconds
                    # Both mail channels can be cooling down; ready verified
                    # replies still travel independently via the same DB worker.
                    if not ran and not stopping():
                        core.process(store,mail,send_wx,stop=stopping,send_mail=False,read_mail=False,wx_budget=8,report=lambda code:emit("media",code))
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
