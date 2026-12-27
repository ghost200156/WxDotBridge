"""UI update worker. Downloads verified assets but never swaps a running application."""
import threading,time
import update_engine as u
class Manager:
    def __init__(self,home,notify):
        self.home,self.notify=home,notify
        self.guard=threading.RLock();self.busy=False;self.last=0.
        self.message="仅使用已签名的 GitHub 正式发行版，不读取微信或邮箱。"
        try:
            self.auto=u.opt_in(home)
            self.pending=u.read(home/u.CACHE/"pending.json",{}).get("version","")
            self.version=u.current(home).get("version",u.BASE_VERSION)
        except Exception:self.auto=False;self.pending="";self.version=u.BASE_VERSION;self.message="本地更新设置无法读取，未开启自动安装。"
    def view(self):
        with self.guard:return dict(update_status=self.message,update_enabled=self.auto,update_pending=self.pending,update_busy=self.busy,app_version=self.version)
    def begin(self,action,*,auto=False):
        with self.guard:
            if self.busy:return
            if auto and (not self.auto or (self.last and time.monotonic()-self.last<21600)):return
            if action=="check_update":self.last=time.monotonic()
            self.busy=True
        threading.Thread(target=self.work,args=(action,),name="release-check",daemon=True).start()
    def work(self,action):
        try:
            if action=="check_update":
                status,v=u.download(self.home)
                if status=="pending":self.pending=v;self.message="新版 "+v+" 已下载并校验。尚未替换正在运行的版本。"
                elif status=="ahead":self.message="本地版本 "+v+" 高于最新的正式发行版，不会降级。"
                else:self.message="已核对发布仓库，当前 "+v+" 是最新稳定版。"
            elif action=="toggle_updates":
                flag=not self.auto;u.set_policy(self.home,flag);self.auto=flag
                self.message="自动更新已开启：重开桌面且队列空闲时切换。" if flag else "已关闭自动更新和未执行的安装授权。"
            elif action=="request_update":
                u.request_once(self.home);self.message="已授权本次更新。正常退出并重新打开后，空闲时切换。"
            else:return
        except u.UpdateError as e:
            self.message={"signature":"发布者签名无效，已阻止安装。","origin":"发布仓库身份不匹配，已阻止更新。","github_unavailable":"未能读取正式发行版。请检查网络或稍后再试。","no_pending":"尚无已下载的更新。"}.get(str(e),"未通过更新校验，继续使用当前版本。")
        except Exception:self.message="检查未完成，继续使用当前版本。"
        finally:
            with self.guard:self.busy=False
            self.notify()
