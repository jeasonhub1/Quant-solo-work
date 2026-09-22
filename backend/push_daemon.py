# -*- coding: utf-8 -*-
"""每日推送 · 常驻调度守护

沙箱环境没有 crontab/cron，故用常驻轮询实现定时推送（与 quant_supervisor.sh
同一模式：setsid + nohup 脱离会话）。

行为：
- 每 30 秒检查一次所有配置了推送的用户
- 命中「推送时间 + 当天未推送」则生成日报并发送
- 结果写入 data/push_log.json

限制（平台级，需知悉）：
沙箱休眠会连同本守护一起被杀掉，休眠期间无法推送；沙箱恢复后需重新启动本
守护（执行 push_up.sh）。到点判定保留 5 分钟补偿窗口，唤醒后仍可补推。

用法：
    python3 push_daemon.py            # 常驻运行
    python3 push_daemon.py --once     # 立即检查一次并退出（便于测试/cron 替代）
    python3 push_daemon.py --user alice --force   # 强制给某用户推送一次
"""

import argparse
import json
import os
import sys
import time
from datetime import datetime, timedelta, timezone

import pusher

HKT = timezone(timedelta(hours=8))
INTERVAL = 30           # 轮询间隔（秒）
PIDFILE = "/tmp/push_daemon.pid"


def write_pid():
    """写入 PID 文件，供 push_up.sh 做幂等检测（避免 pgrep 自匹配 shell 命令行）。"""
    try:
        with open(PIDFILE, "w") as f:
            f.write(str(os.getpid()))
    except Exception:
        pass


def _read_pid():
    try:
        with open(PIDFILE) as f:
            return int(f.read().strip())
    except Exception:
        return None


def pid_alive():
    try:
        with open(PIDFILE) as f:
            pid = int(f.read().strip())
        os.kill(pid, 0)         # 信号 0：仅检测进程是否存在
        return True
    except Exception:
        return False


def spawn(timeout=5.0):
    """若守护未运行，则以独立会话拉起它。返回 (ok: bool, msg: str)。

    为什么需要它：沙箱休眠会静默杀掉本守护（无 traceback，纯外部回收），
    而守护本身没有保活机制 —— 一旦被杀，定时任务就永久停摆，且没有任何提示。
    后端由平台保活，因此由后端定期调用本函数兜底拉起，可自愈。

    start_new_session=True 等价于 setsid：守护脱离后端会话，后端重启不会
    连带杀掉守护，也不会因后端退出而收到 SIGHUP。
    """
    if pid_alive():
        return True, "守护已在运行（pid %s）" % _read_pid()
    try:
        import subprocess
        here = os.path.dirname(os.path.abspath(__file__))
        logf = open("/tmp/push_daemon.log", "a", encoding="utf-8")
        subprocess.Popen(
            [sys.executable, os.path.abspath(__file__)],
            stdout=logf, stderr=subprocess.STDOUT,
            stdin=subprocess.DEVNULL,
            start_new_session=True,
            cwd=here,
            env=dict(os.environ, PYTHONIOENCODING="utf-8"),
        )
    except Exception as e:
        return False, "拉起失败：%s" % e
    # 等子进程写出 PID 文件再确认，避免误报
    deadline = time.time() + timeout
    while time.time() < deadline:
        time.sleep(0.25)
        if pid_alive():
            return True, "守护已拉起（pid %s）" % _read_pid()
    return False, "已发起拉起，但未检测到 PID 文件"


def tick(verbose=True):
    """执行一次到点检查与推送。返回本次推送的用户数。"""
    try:
        users = pusher.due_users()
    except Exception as e:
        if verbose:
            print("[push] 检查失败：%s" % e, flush=True)
        return 0
    n = 0
    for u in users:
        try:
            res = pusher.push_user(u)
            n += 1
            if verbose:
                print("[push] %s -> %s | %s" % (
                    datetime.now(HKT).strftime("%Y-%m-%d %H:%M:%S"), u,
                    res.get("detail") or res.get("reason") or res), flush=True)
        except Exception as e:
            if verbose:
                print("[push] %s 推送异常：%s" % (u, e), flush=True)
    return n


def main():
    ap = argparse.ArgumentParser(description="每日复盘推送守护")
    ap.add_argument("--once", action="store_true", help="只检查一次并退出")
    ap.add_argument("--user", help="配合 --force：指定用户")
    ap.add_argument("--force", action="store_true", help="强制立即推送（无视时间与启用状态）")
    ap.add_argument("--status", action="store_true", help="检查守护是否在跑（依据 PID 文件）")
    a = ap.parse_args()

    if a.status:
        print("守护运行中" if pid_alive() else "守护未运行")
        return

    if a.force:
        u = a.user or "alice"
        res = pusher.push_user(u, force=True)
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return

    if a.once:
        n = tick()
        print("[push] 本轮推送 %d 个用户" % n)
        return

    write_pid()
    print("[push] 守护启动 @ %s（pid %d，每 %ds 检查一次）"
          % (datetime.now(HKT).strftime("%Y-%m-%d %H:%M:%S"), os.getpid(), INTERVAL),
          flush=True)
    while True:
        try:
            tick()
        except Exception as e:
            print("[push] 轮询异常：%s" % e, flush=True)
        time.sleep(INTERVAL)


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    main()
