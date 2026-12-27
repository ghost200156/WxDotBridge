"""UI update worker; also holds ABI-1 compatible anonymous release transport.

The signed slot contains this module, not update_engine.py. On an older
bootstrap we deliberately use its origin, metadata, package and filesystem
validators. This lets the running UI improve checks without patching the
trusted bootstrap or changing how startup revalidates an activation.
"""
import math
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

    def view(self):
        with self.guard:
            remaining = self.window.remaining()
            # The latest-state label is a verified observation, not a guess.
            last = self.window.state[2]
            manual_wait = max(0, math.ceil(last + MANUAL_INTERVAL - self.window.clock())) if last else 0
            status = self._wait_message() if remaining and self.action == "" else self.message
            return dict(update_status=status, update_enabled=self.auto,
                        update_pending=self.pending, update_busy=self.busy,
                        update_checking=self.action == "check_update",
                        update_retry_seconds=max(remaining, manual_wait), app_version=self.version)

    def begin(self, action, *, auto=False):
        with self.guard:
            if self.busy:
                return
            if auto and not self.auto:
                return
            if action == "check_update":
                if self.window.remaining():
                    self.message = self._wait_message()
                    return
                if self.window.recently_checked(AUTO_INTERVAL if auto else MANUAL_INTERVAL):
                    return
            self.busy = True
            self.action = action
        threading.Thread(target=self.work, args=(action,), name="release-check", daemon=True).start()

    def work(self, action):
        try:
            if action == "check_update":
                status, v = download_verified(self.home, self.window.guard(github))
                self.window.checked()
                if status == "pending":
                    self.pending = v
                    self.message = "新版 " + v + " 已下载并校验。尚未替换运行中的版本。"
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
                self.message = "自动更新已开启。后台检查，只在空闲时切换。" if flag else "已关闭自动更新和未执行的安装授权。"
            elif action == "request_update":
                if not self.pending or self._pending() != self.pending:
                    u.fail("no_pending")
                u.request_once(self.home)
                self.message = "已授权本次更新。正常退出并重新打开后，空闲时将重新校验。"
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