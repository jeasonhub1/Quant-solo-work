#!/bin/bash
# 每日复盘推送 · 幂等拉起脚本
# 作用：检测推送守护是否运行，未运行则用 setsid + nohup 拉起（脱离当前会话）。
# 用法：bash /workspace/finance-workbench/push_up.sh
#
# 说明：沙箱「休眠」会连同守护一起杀掉（平台级限制）。沙箱恢复后执行本脚本
#       即可重新拉起；到点判定有 5 分钟补偿窗口，唤醒后可补推。
#
# 幂等判定用 PID 文件（/tmp/push_daemon.pid）而非 pgrep：
# pgrep -f 会匹配到本脚本自身的命令行（其中含 "push_daemon.py" 字样），
# 导致误判为「已在运行」而实际从未启动。
PY=/root/.pyenv/versions/3.11.1/bin/python3
BACKEND=/workspace/finance-workbench/backend
PIDFILE=/tmp/push_daemon.pid

is_alive() {
  [ -f "$PIDFILE" ] || return 1
  pid=$(cat "$PIDFILE" 2>/dev/null)
  [ -n "$pid" ] || return 1
  kill -0 "$pid" 2>/dev/null
}

if is_alive; then
  echo "[push_up] 推送守护已在运行 (pid $(cat $PIDFILE))"
else
  echo "[push_up] 推送守护未运行，拉起…"
  ( cd "$BACKEND" && setsid nohup "$PY" push_daemon.py \
      > /tmp/push_daemon.log 2>&1 & )
  sleep 3
  if is_alive; then
    echo "[push_up] 推送守护已启动 (pid $(cat $PIDFILE))"
  else
    echo "[push_up] 启动失败，请查看 /tmp/push_daemon.log"
  fi
fi
