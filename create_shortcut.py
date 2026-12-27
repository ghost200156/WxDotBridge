"""Optional user-created Windows shortcut. Never enables forwarding or startup."""
import os,uuid
from pathlib import Path

class ShortcutError(Exception):pass

def create_shortcut(root,dispatch=None):
    root=Path(root).resolve()
    target=root/".venv"/"Scripts"/"pythonw.exe"
    app=root/"native_desktop.py"
    if not app.is_file():app=root/"desktop.py"
    link=root/"小牛马微信中转.lnk"
    if (root/"WXD_UPGRADE_IN_PROGRESS.json").exists():
        raise ShortcutError("source_upgrade_incomplete")
    if not target.is_file() or not app.is_file():
        raise ShortcutError("installed_runtime_missing")
    if os.path.lexists(link):
        raise ShortcutError("shortcut_already_exists")
    if dispatch is None:
        from win32com.client import Dispatch
        dispatch=Dispatch
    tmp=root/(".wxd-shortcut-"+uuid.uuid4().hex+".lnk")
    try:
        shortcut=dispatch("WScript.Shell").CreateShortcut(str(tmp))
        shortcut.TargetPath=str(target)
        # Deliberately omit --start-listener or --enable-natural-chat.
        shortcut.Arguments='-E -B "'+str(app)+'"'
        shortcut.WorkingDirectory=str(root)
        shortcut.Description="小牛马 · 微信中转（本机桌面端）"
        icon=root/"app"/"WxDotBridge.exe"
        shortcut.IconLocation=str(icon if icon.is_file() else target)+",0"
        shortcut.Save()
        if not tmp.is_file():raise ShortcutError("shortcut_not_saved")
        if os.path.lexists(link):raise ShortcutError("shortcut_already_exists")
        # Windows os.rename refuses an existing destination, so even a
        # simultaneous user-created shortcut won't be overwritten.
        try:os.rename(tmp,link)
        except FileExistsError:raise ShortcutError("shortcut_already_exists") from None
        return link
    finally:tmp.unlink(missing_ok=True)

def main():
    if os.name!="nt":raise SystemExit("Windows required")
    print("仅在 D 盘安装目录生成一个 Windows 快捷方式；不修改桌面/系统开机项，不启动应用。")
    if input("输入 CREATE 确认：").strip()!="CREATE":
        print("已取消。");return
    try:
        p=create_shortcut(Path(__file__).resolve().parent)
        print("快捷方式已生成：",p)
        print("双击仅打开界面，监听仍需本人选择。")
    except ShortcutError as exc:
        print("未创建："+str(exc))
        raise SystemExit(2)
if __name__=="__main__":main()
