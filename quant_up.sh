#!/bin/bash
# 量化决策平台 · 幂等拉起脚本
# 作用：逐个检测 3080 / 8787 / 8000，仅对「未启动」的服务拉起，已运行则跳过。
# 用法：bash /workspace/finance-workbench/quant_up.sh
# 设计要点：
#   1. HARNESS 必须锁死 v22.19.0 的 node（v22.13.1 缺 zstd API 会启动崩溃）。
#   2. 全部用 setsid + nohup 脱离当前 shell 会话，断连/会话结束不被杀。
#   3. 路径全部绝对化，避免 cwd 漂移。
set -u

HQ=/workspace/finance-workbench/harness_quant
BACKEND=/workspace/finance-workbench/backend
NODE=/root/.nvm/versions/node/v22.19.0/bin/node
PY=/root/.pyenv/versions/3.11.1/bin/python3
export LWQUANT_CACHE_DIR="$HQ/data"
export DSH_HOME="$HQ/harness/home"

up() { curl -s -o /dev/null --max-time 3 "http://127.0.0.1:$1/" 2>/dev/null; }

# ---- HARNESS 研究引擎 :3080 ----
if ! up 3080; then
  echo "[up] HARNESS(:3080) 未运行，拉起…"
  ( cd "$HQ/harness" && setsid nohup "$NODE" \
      node_modules/@deepseek-ai/dsh/lib/bin.js web \
      > /tmp/harness_web.log 2>&1 & )
else
  echo "[up] HARNESS(:3080) 已在运行"
fi

# ---- Deck 量化审批门户 :8787 ----
if ! up 8787; then
  echo "[up] Deck(:8787) 未运行，拉起…"
  ( cd "$HQ" && setsid nohup "$PY" deck/deck_server.py --port 8787 \
      > /tmp/harness_deck.log 2>&1 & )
else
  echo "[up] Deck(:8787) 已在运行"
fi

# ---- 后端工作台 :8000 ----
if ! up 8000; then
  echo "[up] 后端(:8000) 未运行，拉起…"
  ( cd "$BACKEND" && setsid nohup "$PY" -m uvicorn app:app --host 0.0.0.0 --port 8000 \
      > /tmp/workbench_api.log 2>&1 & )
else
  echo "[up] 后端(:8000) 已在运行"
fi

sleep 2
echo "[up] 当前状态："
for p in 3080 8787 8000; do
  printf "  :%s -> " "$p"; up "$p" && echo "UP" || echo "DOWN"
done
