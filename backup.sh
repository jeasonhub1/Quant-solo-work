#!/usr/bin/env bash
# 工作台数据备份脚本
# 用法: ./backup.sh [备份目录]   （默认 /workspace/backups）
#
# 备份内容：
#   · backend/data/           —— 用户账号 + 各用户自选/持仓（核心！）
#   · backend/*.json          —— 模块数据（ETF轮动池、研究自选、每日归档等）
#   · backend/.cache/         —— 板块快照缓存
#   · 代码快照                —— 可选（--with-code）
#
# 特性：时间戳命名、gzip 压缩、保留最近 N 份、可校验完整性
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
DEST="${1:-/workspace/backups}"
KEEP="${KEEP:-20}"                 # 默认保留最近 20 份
TS="$(date +%Y%m%d_%H%M%S)"
STAGE="/tmp/finwb_backup_${TS}"
OUT="${DEST}/finwb-data-${TS}.tar.gz"

mkdir -p "$DEST" "$STAGE"

echo "▶ 备份工作台数据 → ${OUT}"

# ---------- 1. 用户数据（最重要：账号 + 自选 + 持仓）----------
if [ -d "${HERE}/backend/data" ]; then
  mkdir -p "${STAGE}/backend"
  cp -a "${HERE}/backend/data" "${STAGE}/backend/data"
  n=$(ls -1 "${HERE}/backend/data" 2>/dev/null | wc -l | tr -d ' ')
  echo "  ✓ backend/data/        （${n} 个用户目录）"
fi

# ---------- 2. 模块级数据文件 ----------
mkdir -p "${STAGE}/backend"
for f in daily_archive.json daily_notes.json etf_rotation_pool.json \
         research_watchlist.json watchlist.json holdings.json; do
  if [ -f "${HERE}/backend/${f}" ]; then
    cp -a "${HERE}/backend/${f}" "${STAGE}/backend/${f}"
    echo "  ✓ backend/${f}"
  fi
done

# ---------- 3. 缓存快照 ----------
if [ -d "${HERE}/backend/.cache" ]; then
  cp -a "${HERE}/backend/.cache" "${STAGE}/backend/.cache"
  echo "  ✓ backend/.cache/"
fi

# ---------- 4. 可选：代码快照 ----------
if [ "${WITH_CODE:-0}" = "1" ]; then
  for d in backend frontend tests; do
    [ -d "${HERE}/${d}" ] || continue
    mkdir -p "${STAGE}/${d}"
    (cd "${HERE}" && tar cf - --exclude='__pycache__' --exclude='*.pyc' \
        --exclude='*.log' --exclude='.cache' "$d") | (cd "${STAGE}" && tar xf -)
  done
  for f in README.md HANDOVER.md start.sh quant_up.sh; do
    [ -f "${HERE}/${f}" ] && cp -a "${HERE}/${f}" "${STAGE}/" || true
  done
  echo "  ✓ 代码快照（backend/frontend/tests）"
fi

# ---------- 5. 元信息 ----------
cat > "${STAGE}/BACKUP_INFO.txt" <<EOF
备份时间: $(date '+%Y-%m-%d %H:%M:%S %Z')
源目录:   ${HERE}
主机:     $(hostname)
内容:     用户数据 / 模块数据 / 缓存快照 $([ "${WITH_CODE:-0}" = "1" ] && echo "/ 代码快照")
说明:     ["+"="] 恢复方式 —— tar xzf 本压缩包，将 backend/ 覆盖回项目根目录即可。
EOF

# ---------- 6. 打包压缩 ----------
tar czf "$OUT" -C "$(dirname "$STAGE")" "$(basename "$STAGE")"
rm -rf "$STAGE"

# ---------- 7. 校验 ----------
if tar tzf "$OUT" >/dev/null 2>&1; then
  size=$(du -h "$OUT" | cut -f1)
  echo "✅ 备份完成：${OUT}（${size}）"
else
  echo "❌ 备份文件校验失败！" >&2
  exit 1
fi

# ---------- 8. 清理旧备份 ----------
cnt=$(ls -1 "${DEST}"/finwb-data-*.tar.gz 2>/dev/null | wc -l | tr -d ' ')
if [ "$cnt" -gt "$KEEP" ]; then
  ls -1t "${DEST}"/finwb-data-*.tar.gz | tail -n +$((KEEP + 1)) | while read -r old; do
    rm -f "$old" && echo "  ♻ 清理旧备份: $(basename "$old")"
  done
fi
echo "▶ 当前共有 ${cnt} 份备份（保留上限 ${KEEP}）"
