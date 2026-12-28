"""UI update worker; also holds ABI-1 compatible anonymous release transport.

The signed slot contains this module, not update_engine.py. On an older
bootstrap we deliberately use its origin, metadata, package and filesystem
validators. This lets the running UI improve checks without patching the
trusted bootstrap or changing how startup revalidates an activation.
"""
import math
import os
import subprocess
from pathlib import Path
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from email.utils import parsedate_to_datetime

import update_engine as u

CHECK_STATE = "check-state.json"
MAX_RETRY = 86400
AUTO_INTERVAL = 21600
MANUAL_INTERVAL = 30
ERROR_DELAY = {
    "github_rate_limited": 60,
    "github_forbidden": 300,
    "github_unavailable": 60,
    "github_http": 60,
    "origin": 300,
    "signature": 300,
    "stale_asset": 300,
    "release_invalid": 120,
}


class FetchError(u.UpdateError):
    def __init__(self, code, retry_after):
        super().__init__(code)
        self.retry_after = retry_after


def _delay(headers, now, *, reset=False):
    """Use valid retry hints only; no raw response text, URL, or credentials."""
    delays = []
    value = (headers.get("Retry-After") or "").strip()
    try:
        if re.fullmatch(r"[0-9]{1,12}", value):
            delays.append(int(value))
        elif value:
            dt = parsedate_to_datetime(value)
            if dt.tzinfo is not None:
                delays.append(dt.timestamp() - now)
    except (ValueError, OverflowError, TypeError, OSError):
        pass
    if reset:
        value = (headers.get("X-RateLimit-Reset") or "").strip()
        if re.fullmatch(r"[0-9]{1,12}", value):
            delays.append(int(value) - now)
    return max(60, min(MAX_RETRY, math.ceil(max(delays, default=0)) + 2))


def github(endpoint, binary=False):
    """Same anonymous HTTPS-only allowlist and size bounds as ABI 1."""
    if endpoint not in ("", "/releases/latest") and not re.fullmatch(r"/releases/assets/[1-9][0-9]*", endpoint):
        u.fail("origin")

    class Redirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, req, fp, code, msg, headers, newurl):
            parsed = urllib.parse.urlsplit(newurl)
            if (parsed.scheme != "https"
                or parsed.hostname not in ("api.github.com", "github.com", "release-assets.githubusercontent.com", "objects.githubusercontent.com")
                or parsed.port not in (443, None) or parsed.username or parsed.password):
                u.fail("origin")
            return super().redirect_request(req, fp, code, msg, headers, newurl)

    req = urllib.request.Request(
        "https://api.github.com/repos/" + u.REPO + endpoint,
        headers={"User-Agent": "WxDotBridge-Update/1",
                 "Accept": "application/octet-stream" if binary else "application/vnd.github+json"},
    )
    limit = u.CAP if binary else 131072
    try:
        with urllib.request.build_opener(Redirect()).open(req, timeout=12) as resp:
            data = resp.read(limit + 1)
    except urllib.error.HTTPError as e:
        headers = e.headers or {}
        primary = (headers.get("X-RateLimit-Remaining") or "").strip() == "0"
        if e.code == 429 or (e.code == 403 and (primary or headers.get("Retry-After"))):
            err = FetchError("github_rate_limited", _delay(headers, time.time(), reset=primary))
        elif e.code == 403:
            err = FetchError("github_forbidden", ERROR_DELAY["github_forbidden"])
        else:
            err = FetchError("github_http", ERROR_DELAY["github_http"])
        e.close()
        raise err from None
    except (OSError, ValueError):
        raise FetchError("github_unavailable", ERROR_DELAY["github_unavailable"]) from None
    if len(data) > limit:
        u.fail("size")
    return data if binary else u.decoded(data)


def _system_gh():
    """Only use the GitHub CLI from the machine-wide Windows install location.
    Never run a same-named binary from a checkout, CWD, or user-supplied PATH.
    """
    if os.name != "nt":
        return None
    from winreg import OpenKey, HKEY_LOCAL_MACHINE, QueryValueEx, KEY_READ, KEY_WOW64_64KEY
    try:
        with OpenKey(HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Windows\CurrentVersion", 0,
                     KEY_READ | KEY_WOW64_64KEY) as k:
            base = QueryValueEx(k, "ProgramFilesDir")[0]
        path = u.clean(Path(base) / "GitHub CLI" / "gh.exe")
        return path if path.is_absolute() and path.is_file() else None
    except (OSError, ValueError, u.UpdateError):
        return None


def _gh_read(exe, endpoint, binary, bound):
    # The host, method, repo and content negotiation are fixed. Do not print
    # GH output/stderr, collect tokens, switch accounts, or launch a prompt.
    env = os.environ.copy()
    env.update(GH_PROMPT_DISABLED="1", GH_NO_UPDATE_NOTIFIER="1",
               GH_NO_EXTENSION_UPDATE_NOTIFIER="1", GH_PAGER="", GH_DEBUG="")
    args = [str(exe), "api", "--hostname", "github.com", "--method", "GET",
            "-H", "Accept: "+("application/octet-stream" if binary else "application/vnd.github+json"),
            "repos/" + u.REPO + endpoint]
    # Bound memory and wall time even when a CLI or transport misbehaves.
    with subprocess.Popen(args, cwd=exe.parent, env=env, stdin=subprocess.DEVNULL,
                          stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                          creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)) as child:
        def cancel_http_read():
            try:
                if child.poll() is None:
                    child.kill()
            except OSError:
                pass
        timer = threading.Timer(40, cancel_http_read)
        timer.daemon = True
        timer.start()
        try:
            data = child.stdout.read(bound+1)
            if len(data)>bound:
                child.kill()  # Only this CLI HTTP read, never another desktop/listener.
                u.fail("size")
            if child.wait()!=0:
                raise OSError("read failed")
            return data if binary else u.decoded(data)
        finally:
            timer.cancel()


def official_get():
    """Fresh per-inspection transport. Anonymous HTTPS by default. Existing GH
    credentials are used by GH itself only after an anonymous quota error.
    Both paths are subject to the exact same bootstrap trust/asset checks.
    """
    cli = None
    allowed_asset = None
    denial = None

    def fetch(endpoint, binary=False):
        nonlocal cli, allowed_asset, denial
        is_asset = re.fullmatch(r"/releases/assets/([1-9][0-9]*)", endpoint)
        if ((binary and not is_asset) or (not binary and endpoint not in ("", "/releases/latest"))
            or (binary and endpoint != allowed_asset)):
            u.fail("origin")
        if cli is None:
            try:
                data = github(endpoint, binary)
            except FetchError as exc:
                if str(exc) != "github_rate_limited":
                    raise
                cli = _system_gh()
                if cli is None:
                    raise
                denial = (str(exc), exc.retry_after)
            else:
                if endpoint == "/releases/latest":
                    allowed_asset = _release_asset_endpoint(data)
                return data
        try:
            data = _gh_read(cli, endpoint, binary, u.CAP if binary else 131072)
        except (OSError, subprocess.SubprocessError, ValueError):
            raise FetchError(*denial) from None
        if endpoint == "/releases/latest":
            allowed_asset = _release_asset_endpoint(data)
        return data
    return fetch


def _release_asset_endpoint(data):
    assets = data.get("assets", [])
    if not isinstance(assets, list):
        return None
    matches = [a.get("id") for a in assets if isinstance(a, dict) and a.get("name")==u.ASSET]
    if len(matches)==1 and type(matches[0]) is int and matches[0]>0:
        return "/releases/assets/"+str(matches[0])
    return None


class CheckWindow:
    """A bounded local failure cooldown, kept across process restarts.

    This is scheduling metadata, not evidence of release validity.
    Bootstrap still obtains fresh official repo + asset metadata before
    activation. No success cache is used as a substitute for revalidation.
    """
    def __init__(self, home, clock=None):
        self.path = home / u.CACHE / CHECK_STATE
        self.clock = clock or time.time
        self.state = ("", 0.0, 0.0)  # reason, blocked_until, last successful check
        now = self.clock()
        try:
            raw = u.read(self.path, {})
            observed = raw.get("observed")
            delay = raw.get("delay")
            reason = raw.get("reason")
            checked = raw.get("last_checked")
            if (type(checked) is not int or checked < 0 or checked > now):
                checked = 0
            if (reason in ERROR_DELAY and type(observed) is int and observed >= 0
                    and type(delay) is int and 0 < delay <= MAX_RETRY):
                until = min(observed, now) + delay
                if until > now:
                    self.state = (reason, until, checked)
                    return
            self.state = ("", 0.0, checked)
        except Exception:
            # Old installs and malformed local state may still check normally.
            # A redirected cache cannot be written: u.put independently checks it.
            pass

    def remaining(self):
        return max(0, math.ceil(self.state[1] - self.clock()))

    def _persist(self, reason, until, checked):
        now = self.clock()
        delay = min(MAX_RETRY, max(0, math.ceil(until - now)))
        self.state = (reason if delay else "", now + delay if delay else 0.0, checked)
        try:
            u.put(self.path, dict(reason=reason, observed=math.ceil(now), delay=delay, last_checked=int(checked)))
        except (OSError, ValueError, u.UpdateError):
            # Memory cooldown remains effective for this process if disk is unavailable.
            pass

    def guard(self, get):
        def fetch(endpoint, binary=False):
            remaining = self.remaining()
            if remaining:
                raise FetchError(self.state[0], remaining)
            try:
                return get(endpoint, binary)
            except FetchError as e:
                delay = max(1, min(MAX_RETRY, int(e.retry_after)))
                self._persist(str(e), self.clock() + delay, self.state[2])
                raise
        return fetch

    def block(self, code):
        if code not in ERROR_DELAY:
            code = "release_invalid"
        self._persist(code, self.clock() + ERROR_DELAY[code], self.state[2])

    def checked(self):
        self._persist("", 0.0, int(self.clock()))

    def recently_checked(self, interval):
        checked = self.state[2]
        return checked > 0 and 0 <= self.clock() - checked < interval


def download_verified(home, get):
    """Stage via ABI 1 validators even if the active bootstrap predates us."""
    a = u.inspect_release(get)
    version = u.current(home).get("version", u.BASE_VERSION)
    if u.semver(a.version) <= u.semver(version):
        # Official metadata establishes there is no update candidate.
        # Retire only pending/once records, never ZIPs or installed slots.
        cache = u.clean(home / u.CACHE)
        u.clean(cache / "pending.json").unlink(missing_ok=True)
        u.clean(cache / "once.json").unlink(missing_ok=True)
        u.clean(cache / "blocked-pending.json").unlink(missing_ok=True)
        return ("ahead" if u.semver(a.version) < u.semver(version) else "latest"), version
    cache = u.clean(home / u.CACHE)
    # Reuse a verified pending ZIP only after fresh metadata, never on an
    # offline or failed lookup. If damaged/missing, download and verify anew.
    try:
        staged = u.asset_from(u.read(cache / "pending.json", {}))
    except (OSError, TypeError, ValueError, u.UpdateError):
        staged = None
    if staged:
        if staged != a and u.semver(staged.version) >= u.semver(a.version):
            # Immutable version must not silently point at different bytes.
            # Existing consent remains bound to its original digest. Bootstrap
            # will refuse to activate it unless fresh metadata matches exactly.
            u.put(cache / "blocked-pending.json", u.meta(staged))
            u.fail("stale_asset")
        if staged == a:
            try:
                u.payload(home, a)
                u.clean(cache / "blocked-pending.json").unlink(missing_ok=True)
                return "pending", a.version
            except (OSError, TypeError, ValueError, u.UpdateError, zipfile.BadZipFile):
                pass
    # A prior transient activation may have deliberately retired pending.json
    # to keep the legacy bootstrap from retrying immediately. Reuse its ZIP
    # only if the current official release and every signed file verify now.
    if staged != a and u.clean(cache/(a.digest + ".zip")).is_file():
        try:
            u.payload(home, a)
        except (OSError, TypeError, ValueError, u.UpdateError, zipfile.BadZipFile):
            pass
        else:
            u.put(cache / "pending.json", u.meta(a))
            u.clean(cache / "blocked-pending.json").unlink(missing_ok=True)
            return "pending", a.version
    blob = get("/releases/assets/" + str(a.asset_id), True)
    u.package(blob, a)
    u.write(cache / (a.digest + ".zip"), blob)
    u.put(cache / "pending.json", u.meta(a))
    u.clean(cache / "blocked-pending.json").unlink(missing_ok=True)
    return "pending", a.version


class Manager:
    def __init__(self, home, notify):
        self.home, self.notify = home, notify
        self.guard = threading.RLock()
        self.busy = False
        self.handed_off = False
        self.handoff_retry_at = 0.0
        self.action = ""
        self.window = CheckWindow(home)
        self.message = "仅使用已签名的 GitHub 正式发行版，不读取微信或邮箱。"
        try:
            self.auto = u.opt_in(home)
            self.version = u.current(home).get("version", u.BASE_VERSION)
            try:
                self.pending = self._pending()
            except (OSError, TypeError, ValueError, u.UpdateError, zipfile.BadZipFile):
                self.pending = ""
        except Exception:
            self.auto = False
            self.pending = ""
            self.version = u.BASE_VERSION
            self.message = "本地更新记录无法读取，未开启自动安装。"
        if self.window.remaining():
            self.message = self._wait_message()

    def _pending(self):
        raw = u.read(self.home / u.CACHE / "pending.json", {})
        if not raw:
            return ""
        a = u.asset_from(raw)
        if u.read(self.home / u.CACHE / "blocked-pending.json", {}) == u.meta(a):
            return ""
        if u.semver(a.version) <= u.semver(self.version):
            return ""
        # Existing staged files are displayed as downloaded only if verified.
        u.payload(self.home, a)
        return a.version

    def _wait_message(self):
        reason, until, _ = self.window.state
        retry = time.strftime("%m-%d %H:%M:%S", time.localtime(until))
        detail = {
            "github_rate_limited": "GitHub 暂时限制匿名 API 请求次数",
            "github_forbidden": "GitHub 拒绝了更新请求（HTTP 403）",
            "github_unavailable": "暂时无法连接 GitHub",
            "github_http": "GitHub 返回了异常 HTTP 状态",
            "origin": "发行仓库身份不匹配，已阻止更新",
            "signature": "发行包签名无效，已阻止安装",
            "stale_asset": "发行版本的资源已变化，已阻止更新",
            "release_invalid": "更新校验未完成",
        }.get(reason, "暂时无法检查正式发行版")
        return detail + "。尚未确认最新版本，预计本地时间 " + retry + " 后可重试。"

    def install_requested(self):
        # A presented update may be a checked download only. An opt-in or
        # matching once record is mandatory in both the UI and worker process.
        with self.guard:
            if not self.pending or self.busy or self.handed_off or self.window.remaining() or time.monotonic() < self.handoff_retry_at:
                return False
            try:
                return should_attempt(self.home, self.pending)
            except (OSError, ValueError, TypeError, u.UpdateError):
                return False

    def handoff_if_idle(self, resume_listener):
        with self.guard:
            if not self.install_requested():
                return False
            try:
                if not spawn_handoff(self.home, bool(resume_listener)):
                    raise RuntimeError("no handoff")
                self.handed_off = True
                self.message = "正在交给安装器。新版就绪后会自动打开。"
                return True
            except Exception:
                self.handoff_retry_at = time.monotonic()+300
                self.message = "未能启动安装器，已保留当前版本。五分钟后可重试。"
                return False

    def view(self):
        with self.guard:
            remaining = self.window.remaining()
            # The latest-state label is a verified observation, not a guess.
            last = self.window.state[2]
            manual_wait = max(0, math.ceil(last + MANUAL_INTERVAL - self.window.clock())) if last else 0
            try:
                installation = install_status(self.home)
            except (OSError, ValueError, TypeError, u.UpdateError):
                installation = ""
            status = self._wait_message() if remaining and self.action == "" else self.message
            if installation and not remaining:
                status += " " + installation
            return dict(update_status=status, update_enabled=self.auto,
                        update_pending=self.pending, update_busy=self.busy,
                        update_checking=self.action == "check_update",
                        update_retry_seconds=max(remaining, manual_wait), app_version=self.version)

    def _deferred_check_due(self):
        # A transient activation failure retires the pending pointer so that an
        # old bootstrap will not immediately retry on relaunch. Recheck once
        # after the worker + API backoffs, rather than waiting the full six
        # hours after a successful prior download. Cooldowns never bypass trust.
        if self.pending:
            return False
        j = _install_record(self.home)
        until = j.get("until", 0)
        return (j.get("phase") == "deferred" and
                j.get("reason") in ("github_rate_limited", "github_unavailable", "github_http", "github_forbidden", "busy")
                and self.window.state[2] < until <= self.window.clock())

    def begin(self, action, *, auto=False):
        with self.guard:
            if self.busy or self.handed_off:
                return
            if auto and not self.auto:
                return
            if action == "check_update":
                if self.window.remaining():
                    self.message = self._wait_message()
                    return
                if self.window.recently_checked(AUTO_INTERVAL if auto else MANUAL_INTERVAL):
                    if not auto or not self._deferred_check_due():
                        return
            self.busy = True
            self.action = action
        threading.Thread(target=self.work, args=(action,), name="release-check", daemon=True).start()

    def work(self, action):
        try:
            if action == "check_update":
                status, v = download_verified(self.home, self.window.guard(official_get()))
                self.window.checked()
                if status == "pending":
                    self.pending = v
                    self.message = ("新版 " + v + " 已下载并校验。" +
                                    ("空闲时将自动安装并重新打开。" if self.auto else "当前只下载；可选择安装。"))
                elif status == "ahead":
                    self.pending = ""
                    self.message = "本地版本 " + v + " 高于最新的正式发行版，不会降级。"
                else:
                    self.pending = ""
                    self.message = "已核对发行仓库，当前 " + v + " 为最新稳定版。"
            elif action == "toggle_updates":
                flag = not self.auto
                u.set_policy(self.home, flag)
                self.auto = flag
                self.message = "自动更新已开启：后台下载，空闲时自动安装并重新打开。" if flag else "已关闭自动更新和未执行的安装授权。"
            elif action == "request_update":
                if not self.pending or self._pending() != self.pending:
                    u.fail("no_pending")
                u.request_once(self.home)
                self.message = "已同意安装这个版本。队列空闲后将自动安装并重新打开。"
            else:
                return
        except FetchError:
            self.message = self._wait_message()
        except u.UpdateError as e:
            if action == "check_update":
                self.window.block(str(e))
            self.message = {
                "signature": "发行包签名无效，已阻止安装。",
                "origin": "发行仓库身份不匹配，已阻止更新。",
                "stale_asset": "发行版本的资源已变化，本次更新已阻止。",
                "github_unavailable": "未能读取正式发行版。请稍后重试。",
                "no_pending": "没有已下载且校验通过的更新。",
            }.get(str(e), "未通过更新校验，继续使用当前版本。")
            if action == "request_update" or str(e) == "stale_asset":
                self.pending = ""
        except Exception:
            if action == "check_update":
                self.window.block("release_invalid")
            self.message = "检查未完成，继续使用当前版本。"
        finally:
            with self.guard:
                self.busy = False
                self.action = ""
            self.notify()
# ABI-1 unattended activation. The running UI is responsible for draining its
# relay before handing off. This worker has no access to Gmail/WeChat and never
# cancels a task, modifies the DB, kills a process, or replaces the bootstrap.
INSTALL_JOURNAL = "install-journal.json"
INSTALL_HEALTH = "install-health.json"
INSTALL_READY = "install-ready.json"
WORKER_READY_TIMEOUT = 8
INSTALL_TOKEN = "WXD_INSTALL_TOKEN"
INSTALL_TIMEOUT = 180
HEALTH_TIMEOUT = 45
WAIT_EXIT_TIMEOUT = 45
INSTALL_COOLDOWN = 900
INSTALL_PHASES = frozenset(("waiting_exit", "activating", "restarting", "healthy",
                           "deferred", "failed", "rollback", "unverified"))
_INSTALL_MESSAGES = {
    "waiting_exit": "更新已交接，等待旧程序安全退出。",
    "activating": "正在再次验证正式发行版并安装。",
    "restarting": "正在重启并确认程序状态。",
    "healthy": "自动安装及重启校验已完成。",
    "deferred": "暂时无法自动安装，已保留原版本，将稍后重新检查。",
    "failed": "自动安装未通过安全校验，自动安装已暂停。",
    "rollback": "新版启动异常，已回退至已验证的旧版本。",
    "unverified": "新版已启动，但尚未确认运行状态；不会强制关闭。",
}


def _install_record(home):
    try:
        j = u.read(home / u.CACHE / INSTALL_JOURNAL, {})
        if j.get("phase") not in INSTALL_PHASES:
            return {}
        if not re.fullmatch(r"[0-9a-f]{32}", j.get("token", "")):
            return {}
        u.asset_from(j["candidate"])
        if type(j["until"]) is not int or type(j["resume"]) is not bool:
            return {}
        return j
    except (OSError, ValueError, TypeError, KeyError, u.UpdateError):
        return {}


def _record_install(home, j, phase, *, until=None, **changes):
    j.update(changes, phase=phase)
    if until is not None:
        j["until"] = int(until)
    u.put(home / u.CACHE / INSTALL_JOURNAL, j)


def install_status(home):
    j = _install_record(home)
    message = _INSTALL_MESSAGES.get(j.get("phase"), "")
    if j.get("phase") in ("deferred", "failed") and j.get("reason") == "github_rate_limited":
        return "GitHub API 暂时限流，未安装新版；将按限流窗口重试。"
    if j.get("phase") == "deferred" and j.get("reason") == "busy":
        return "更新等待监听锁及未完成任务安全释放，暂未安装。"
    if (j.get("phase") == "unverified" and j.get("expected") == j.get("candidate")
            and _restart_health(home, j)):
        return _INSTALL_MESSAGES["healthy"]
    if j.get("phase") in ("waiting_exit", "activating", "restarting") and j.get("until",0) < time.time():
        return "上次安装交接未确认完成，将按安全窗口重新检查。"
    return message


def should_attempt(home, pendingversion):
    try:
        a = u.asset_from(u.read(home / u.CACHE / "pending.json", {}))
        if a.version != pendingversion:
            return False
        if u.semver(a.version) <= u.semver(u.current(home).get("version", u.BASE_VERSION)):
            return False
        if u.read(home / u.CACHE / "blocked-pending.json", {}) == u.meta(a):
            return False
        if not u.opt_in(home) and u.read(home / u.CACHE / "once.json", {}).get("digest") != a.digest:
            return False
        if CheckWindow(home).remaining() > 0:
            return False
        j = _install_record(home)
        if j.get("until", 0) > time.time():
            if j.get("phase") in ("waiting_exit", "activating", "restarting", "unverified"):
                return False
            if j.get("candidate") == u.meta(a):
                return False
        # Activation or rollback failure requires the user to explicitly
        # re-enable automatic install or click install this digest once.
        return True
    except (OSError, TypeError, ValueError, u.UpdateError):
        return False


def _pythonw(home):
    path = u.clean(home / ".venv" / "Scripts" / "pythonw.exe")
    if not path.is_file():
        u.fail("restart_entry")
    return path


# Isolated child imports the immutable root updater before selecting executable
# code. A slot is never imported by pathname obtained from an unverified JSON
# pointer or command line, including when root is the old v0.9.1 bootstrap.
_HANDOFF_CODE = """import sys
from pathlib import Path
home=Path(sys.argv[1])
sys.path.insert(0,str(home))
import update_engine as u
u.clean(home)
target=u.verify_current(home,u.current(home))
sys.path.insert(0,str(target))
import update_manager as m
if Path(m.__file__).resolve().parent != target: u.fail('module_origin')
raise SystemExit(m.handoff_worker(home,sys.argv[2],int(sys.argv[3])))
"""


def _spawn_with_parent_handle(home, token):
    import ctypes
    import os
    import subprocess
    from ctypes import wintypes
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.OpenProcess.argtypes = [wintypes.DWORD,wintypes.BOOL,wintypes.DWORD]
    kernel.OpenProcess.restype = wintypes.HANDLE
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel.CloseHandle.restype = wintypes.BOOL
    # Inherit an actual SYNCHRONIZE handle, not a PID that may be reused.
    handle = kernel.OpenProcess(0x100000, True, os.getpid())
    if not handle:
        raise OSError("parent_handle")
    try:
        start = subprocess.STARTUPINFO()
        start.lpAttributeList = {"handle_list": [int(handle)]}
        return subprocess.Popen([str(_pythonw(home)), "-I", "-B", "-c", _HANDOFF_CODE,
                          str(home), token, str(int(handle))], cwd=home,
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL, close_fds=True, startupinfo=start,
                         creationflags=subprocess.CREATE_NO_WINDOW |
                                       subprocess.CREATE_NEW_PROCESS_GROUP)
    finally:
        kernel.CloseHandle(handle)


def _spawned_pid(pid, launcher_pid):
    """CPython Windows venv redirector may launch one direct Python child.

    Acknowledgments must be bound to the Popen launcher or its actual direct
    child, not an arbitrary PID in a local marker. The caller additionally
    holds the live Popen handle and checks the per-attempt random nonce.
    """
    if type(pid) is not int or type(launcher_pid) is not int or min(pid,launcher_pid)<=0:
        return False
    import ctypes
    from ctypes import wintypes
    class Entry(ctypes.Structure):
        _fields_ = [("dwSize",wintypes.DWORD),("cntUsage",wintypes.DWORD),
                    ("th32ProcessID",wintypes.DWORD),("th32DefaultHeapID",ctypes.c_size_t),
                    ("th32ModuleID",wintypes.DWORD),("cntThreads",wintypes.DWORD),
                    ("th32ParentProcessID",wintypes.DWORD),("pcPriClassBase",wintypes.LONG),
                    ("dwFlags",wintypes.DWORD),("szExeFile",wintypes.WCHAR*260)]
    try:
        k=ctypes.WinDLL("kernel32",use_last_error=True)
        k.CreateToolhelp32Snapshot.argtypes=[wintypes.DWORD,wintypes.DWORD]
        k.CreateToolhelp32Snapshot.restype=wintypes.HANDLE
        k.Process32FirstW.argtypes=[wintypes.HANDLE,ctypes.POINTER(Entry)]
        k.Process32FirstW.restype=wintypes.BOOL
        k.Process32NextW.argtypes=[wintypes.HANDLE,ctypes.POINTER(Entry)]
        k.Process32NextW.restype=wintypes.BOOL
        k.CloseHandle.argtypes=[wintypes.HANDLE]
        k.CloseHandle.restype=wintypes.BOOL
        handle=k.CreateToolhelp32Snapshot(2,0)
        if not handle or handle==ctypes.c_void_p(-1).value:
            return False
        try:
            e=Entry()
            e.dwSize=ctypes.sizeof(Entry)
            found_parent=found_child=False
            ok=k.Process32FirstW(handle,ctypes.byref(e))
            while ok:
                if e.th32ProcessID==launcher_pid:
                    found_parent=True
                if e.th32ProcessID==pid and (pid==launcher_pid or
                       e.th32ParentProcessID==launcher_pid):
                    found_child=True
                if found_parent and found_child:
                    return True
                ok=k.Process32NextW(handle,ctypes.byref(e))
            return False
        finally:
            k.CloseHandle(handle)
    except (OSError,AttributeError,ValueError):
        return False


def spawn_handoff(home, resume_listener):
    """Call only after the UI stopped accepting work and released the CLI lock."""
    import secrets
    try:
        candidate = u.asset_from(u.read(home / u.CACHE / "pending.json", {}))
        if not should_attempt(home, candidate.version):
            return False
        # Check pointer and bytes before asking the UI to close.
        before = u.current(home)
        u.verify_current(home, before)
        u.payload(home, candidate)
        with u.idle(home) as idle:
            if not idle:
                return False
        j = dict(token=secrets.token_hex(16), candidate=u.meta(candidate),
                 before=before, resume=bool(resume_listener))
        _record_install(home, j, "waiting_exit", until=time.time()+INSTALL_TIMEOUT)
        try:
            child = _spawn_with_parent_handle(home, j["token"])
            # Do not close the only GUI until the detached worker has loaded
            # the trusted root, re-verified our active code, and acknowledged
            # the exact handoff. A failed interpreter/import leaves it alive.
            deadline=time.monotonic()+WORKER_READY_TIMEOUT
            while time.monotonic()<deadline:
                ready=u.read(home/u.CACHE/INSTALL_READY,{})
                if (ready.get("token")==j["token"] and child.poll() is None
                        and _spawned_pid(ready.get("pid"),child.pid)):
                    return True
                if child.poll() is not None:
                    break
                time.sleep(.05)
            u.fail("worker_start")
        except (OSError, ValueError, u.UpdateError):
            _record_install(home, j, "deferred", reason="worker_start",
                            until=time.time()+INSTALL_COOLDOWN)
            return False
    except (OSError, TypeError, ValueError, u.UpdateError):
        return False


def _wait_parent(handle):
    import ctypes
    from ctypes import wintypes
    k = ctypes.WinDLL("kernel32", use_last_error=True)
    k.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    k.WaitForSingleObject.restype = wintypes.DWORD
    k.CloseHandle.argtypes = [wintypes.HANDLE]
    k.CloseHandle.restype = wintypes.BOOL
    try:
        return k.WaitForSingleObject(handle, WAIT_EXIT_TIMEOUT*1000) == 0
    finally:
        k.CloseHandle(handle)


def _retire_candidate(home, candidate):
    """Keep ZIP and every installed slot; only retire exactly this pending/consent."""
    cache = home / u.CACHE
    if u.read(cache / "pending.json", {}) == candidate:
        u.clean(cache / "pending.json").unlink(missing_ok=True)
    if u.read(cache / "once.json", {}).get("digest") == candidate.get("digest"):
        u.clean(cache / "once.json").unlink(missing_ok=True)


def restart_intent(home):
    """A nonce scoped to a successful handoff never authorizes new forwarding."""
    import os
    try:
        j = _install_record(home)
        return bool(j.get("resume") is True and _restart_context(home,j,os.environ.get(INSTALL_TOKEN,"")))
    except (OSError, ValueError, TypeError, u.UpdateError):
        return False


def _restart_context(home,j,token):
    return bool(token and j.get("token") == token and
                j.get("phase") in ("restarting","unverified") and
                j.get("until",0) >= time.time() and
                j.get("expected") == u.current(home))


def mark_restart_healthy(home, listening):
    import os
    try:
        token = os.environ.get(INSTALL_TOKEN,"")
        if not token:
            return False
        j = _install_record(home)
        if not _restart_context(home,j,token):
            return False
        if j["resume"] and not listening:
            return False
        # Child confirms initial successful WPF state fetch and, when needed,
        # listener acquired lock. Worker checks exact Popen PID independently.
        health=dict(token=j["token"], pid=os.getpid(),
                    expected=j["expected"], listening=bool(listening))
        if u.read(home/u.CACHE/INSTALL_HEALTH,{})!=health:
            u.put(home / u.CACHE / INSTALL_HEALTH, health)
        return True
    except (OSError, ValueError, TypeError, u.UpdateError):
        return False


def _restart_health(home,j):
    try:
        ack = u.read(home / u.CACHE / INSTALL_HEALTH,{})
        return bool(ack.get("token") == j["token"] and
                    _spawned_pid(ack.get("pid"),j.get("pid")) and
                    ack.get("expected") == j.get("expected") == u.current(home) and
                    (not j["resume"] or ack.get("listening") is True))
    except (KeyError, OSError, ValueError, TypeError, u.UpdateError):
        return False


def _restart(home,j,expected,final_phase,reason):
    import os
    import subprocess
    u.verify_current(home,expected)
    _record_install(home,j,"restarting",until=time.time()+INSTALL_TIMEOUT,
                    expected=expected,reason=reason,pid=None)
    env=os.environ.copy()
    env[INSTALL_TOKEN]=j["token"]
    # Never add --enable-natural-chat, alter routing or grant permission. The
    # new signed UI checks the inherited one-time restart intent and existing
    # bound authorization. Existing older versions just start their normal UI.
    p=subprocess.Popen([str(_pythonw(home)),"-E","-B",str(u.clean(home/"desktop_boot.py"))],
                       cwd=home, env=env, stdin=subprocess.DEVNULL,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                       creationflags=subprocess.CREATE_NO_WINDOW)
    _record_install(home,j,"restarting",pid=p.pid)
    deadline=time.monotonic()+HEALTH_TIMEOUT
    while time.monotonic()<deadline:
        if _restart_health(home,j) and p.poll() is None and u.current(home)==expected:
            _record_install(home,j,final_phase,until=time.time()+
                            (0 if final_phase=="healthy" else INSTALL_COOLDOWN))
            return "healthy" if final_phase=="healthy" else "restored"
        rc=p.poll()
        if rc is not None:
            # A normal, deliberate close is not a crash and should not trigger
            # another launch or rollback loop.
            _record_install(home,j,"unverified" if rc==0 else "failed",
                            reason="closed" if rc==0 else "startup_failed",
                            until=time.time()+INSTALL_COOLDOWN)
            return "closed" if rc==0 else "crashed"
        time.sleep(.2)
    _record_install(home,j,"unverified" if final_phase=="healthy" else final_phase,
                    until=time.time()+INSTALL_COOLDOWN)
    return "unverified"


def _safe_rollback(home,boot,j):
    """Guard the pointer, live UI and job lock. Never stop a live process."""
    with boot.guard(home) as ready:
        if not ready:
            return False
        with u.idle(home) as idle:
            if not idle:
                return False
            if u.current(home)==j["before"]:
                # Bootstrap may already have rolled back on a live exception.
                u.verify_current(home,j["before"])
                u.set_policy(home,False)
                return True
            if u.current(home)!=j["candidate"]:
                return False
            u.verify_current(home,j["before"])
            u.rollback(home)
            return u.current(home)==j["before"]


def handoff_worker(home,token,parent_handle):
    """Entrypoint loaded by the verified isolated child, not a live UI thread."""
    import desktop_boot as boot
    import os
    if boot.HOME != home:
        return 2
    j=_install_record(home)
    if not j or j["token"]!=token or j["phase"]!="waiting_exit" or j["until"]<time.time():
        return 2
    try:
        u.put(home/u.CACHE/INSTALL_READY,dict(token=token,pid=os.getpid()))
    except (OSError,ValueError,u.UpdateError):
        return 2
    if not _wait_parent(parent_handle):
        _record_install(home,j,"deferred",reason="exit_timeout",until=time.time()+INSTALL_COOLDOWN)
        return 3
    if _install_record(home)!=j:
        return 3
    before=j["before"]
    candidate=j["candidate"]
    phase,reason="deferred","busy"
    window=CheckWindow(home)
    # Bootstrap guard excludes both legacy GUI and ABI-1 stable entry. If
    # another UI won the race, leave it alone: do not launch a duplicate.
    with boot.guard(home) as ready:
        if not ready:
            _record_install(home,j,"deferred",reason="busy",until=time.time()+INSTALL_COOLDOWN)
            return 3
        if u.current(home)!=before:
            _record_install(home,j,"failed",reason="changed",until=time.time()+INSTALL_COOLDOWN)
            return 3
        try:
            u.verify_current(home,before)
            if u.read(home/u.CACHE/"pending.json",{})!=candidate:
                u.fail("stale_asset")
            _record_install(home,j,"activating",until=time.time()+INSTALL_TIMEOUT)
            result=u.activate(home,boot.probe,get=window.guard(official_get()))
            if result=="installed":
                if u.current(home)!=candidate:
                    u.fail("changed")
                u.verify_current(home,candidate)
                phase,reason="healthy",""
                window.checked()
            else:
                reason=result if result in ("busy","off","latest") else "activation"
        except FetchError as exc:
            phase,reason="deferred",str(exc)
        except Exception as exc:
            code=str(exc) if isinstance(exc,u.UpdateError) else "release_invalid"
            window.block(code)
            phase,reason="failed",code if code in ERROR_DELAY else "validation"
        if phase!="healthy":
            # Old bootstrap automatically attempts pending on next start. On
            # any failed attempt retire the pending record, not the package.
            # A later fresh check can reuse the verified ZIP; no cached
            # release can be mistaken for a new authorization.
            _retire_candidate(home,candidate)
            if phase=="failed":
                u.set_policy(home,False)
        after=u.current(home)
    if after!=before and (phase!="healthy" or after!=candidate):
        if not _safe_rollback(home,boot,j):
            _record_install(home,j,"failed",reason="rollback_busy",until=time.time()+INSTALL_COOLDOWN)
            return 3
        after=before
        phase,reason="rollback","verification"
    try:
        state=_restart(home,j,after,phase,reason)
    except (OSError,ValueError,u.UpdateError):
        state="crashed"
    if state=="crashed" and phase=="healthy":
        if _safe_rollback(home,boot,j):
            # One bounded restart of the verified previous build; never kill
            # a live, nonresponsive replacement, or reapply the failed asset.
            try:
                _restart(home,j,before,"rollback","startup_failed")
            except (OSError,ValueError,u.UpdateError):
                _record_install(home,j,"rollback",reason="restart_failed",
                                until=time.time()+INSTALL_COOLDOWN)
        else:
            _record_install(home,j,"failed",reason="rollback_busy",until=time.time()+INSTALL_COOLDOWN)
    elif state=="crashed":
        _record_install(home,j,"failed",reason="restart_failed",until=time.time()+INSTALL_COOLDOWN)
    return 0 if state=="healthy" else 3
