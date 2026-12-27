"""User-invoked self-check. Default is offline; network probes need confirmation."""
import argparse,json
from local_diagnostics import offline_check,network_check
def main():
    p=argparse.ArgumentParser()
    p.add_argument("--network",action="store_true",help="test three fixed official TLS endpoints only")
    args=p.parse_args()
    print(json.dumps(offline_check(),ensure_ascii=False,indent=2))
    if args.network:
        if input("仅检测官方 TLS 连通性，不登录、读信或发送消息。输入 CHECK 确认：").strip()!="CHECK":
            print("已取消网络检测。");return
        print(json.dumps(network_check(),ensure_ascii=False,indent=2))
    else:
        print("仅本机环境和代理类型检查；实际 Gmail/微信连接未检测。")
if __name__=="__main__":main()
