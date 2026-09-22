#!/usr/bin/env bash
# 安全重启 Deck（:8787）。
# ★为什么需要这个脚本：直接 `pkill -f "[d]eck_server.py"` 有自杀风险——
#   同一条命令行里若包含启动串 `python3 deck/deck_server.py`，方括号技巧只能挡住"模式串本身"，
#   挡不住父 shell 的完整命令行，结果 pkill 把执行命令的 shell 一起 SIGTERM 掉（实测曾发生）。
#   把启动串写进独立脚本文件后，父 shell 命令行里不再出现该字面量，即可安全 pkill。
set -u
BASE=/workspace/finance-workbench/harness_quant
PAT='[d]eck_server[.]py'

if pgrep -f "$PAT" > /dev/null 2>&1; then
  pkill -f "$PAT" || true
  sleep 2
fi

cd "$BASE" || exit 1
setsid nohup python3 deck/deck_server.py --port 8787 > /tmp/deck.log 2>&1 < /dev/null &
disown 2>/dev/null || true

for i in $(seq 1 20); do
  sleep 1
  if curl -s -o /dev/null --max-time 3 http://127.0.0.1:8787/; then
    echo "Deck UP (:8787) after ${i}s"
    exit 0
  fi
done

echo "Deck 启动超时，最后日志："
tail -n 20 /tmp/deck.log
exit 1
