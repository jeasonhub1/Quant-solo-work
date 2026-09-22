#!/bin/bash
# 个人金融理财工作台 · 启动入口
# 前台启动本工作台（uvicorn，$PORT）。
# 量化能力已原生集成（真实行情计算：均线/MACD/KDJ/RSI/估值/动量/相关性），无需第三方引擎。
# 若本地具备 Node ≥ 22.19 并部署了 DeepSeek HARNESS Quant（harness_quant/），
# 可取消下方注释以其「研究引擎」深链（/quant/deck.html）作为可选增强。
set -e
ROOT="$(cd "$(dirname "$0")" && pwd)"

# ---- （可选）启动 HARNESS 量化研究引擎（第三方，需本地 Node ≥ 22.19）----
# 仅当目录存在且需深度研究能力时启用；不影响本工作台量化 Tab 的正常使用。
# if [ -d "$ROOT/harness_quant" ]; then
#   cd "$ROOT/harness_quant"
#   nohup node deck/deck_server.js --port 8787 > /tmp/harness_deck.log 2>&1 &
#   echo "[start] HARNESS 量化研究引擎已后台启动（:8787），日志 /tmp/harness_deck.log"
# fi

# ---- 启动本工作台 ----
cd "$ROOT/backend"
exec uvicorn app:app --host 0.0.0.0 --port "${PORT:-8000}"
