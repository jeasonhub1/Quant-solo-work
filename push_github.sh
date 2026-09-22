#!/usr/bin/env bash
# 一键推送到 GitHub 的辅助脚本
# 用法: GITHUB_TOKEN=xxx ./push_github.sh <github用户名> [仓库名] [--public|--private]
#
# 前置：代码已在本地 git 仓库中提交好（见 backup.sh / git log）
# 说明：为安全起见，Token 从环境变量读取，脚本内不硬编码任何凭证。
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
OWNER="${1:-}"
REPO="${2:-finance-workbench}"
VIS="${3:---private}"

if [ -z "$OWNER" ]; then
  echo "用法: GITHUB_TOKEN=xxx $0 <github用户名> [仓库名] [--public|--private]" >&2
  exit 1
fi
if [ -z "${GITHUB_TOKEN:-}" ]; then
  echo "❌ 未检测到 GITHUB_TOKEN 环境变量" >&2
  exit 1
fi

cd "$HERE"

# 若尚未初始化仓库则初始化
if [ ! -d .git ]; then
  echo "▶ 初始化 git 仓库…"
  git init -q
  git config user.email "${OWNER}@users.noreply.github.com"
  git config user.name "$OWNER"
  git add -A
  git commit -q -m "初始提交：基金炒股建议个人工作台"
fi

echo "▶ 检查远程仓库 ${OWNER}/${REPO} …"
code=$(curl -s -o /dev/null -w "%{http_code}" \
  -H "Authorization: Bearer ${GITHUB_TOKEN}" \
  -H "Accept: application/vnd.github+json" \
  "https://api.github.com/repos/${OWNER}/${REPO}")

if [ "$code" = "404" ]; then
  echo "  仓库不存在，创建中…"
  curl -s -X POST -H "Authorization: Bearer ${GITHUB_TOKEN}" \
    -H "Accept: application/vnd.github+json" \
    "https://api.github.com/user/repos" \
    -d "{\"name\":\"${REPO}\",\"private\":$([ "$VIS" = "--private" ] && echo true || echo false),\"description\":\"基金炒股建议个人工作台 - 投研/理财工作台\"}" \
    -o /tmp/gh_create.json -w "  创建结果 HTTP:%{http_code}\n"
elif [ "$code" = "200" ]; then
  echo "  仓库已存在，直接推送"
else
  echo "  ⚠️ 检查仓库返回 HTTP ${code}（Token 可能无效或权限不足）"
fi

# 配置远程（Token 走环境变量拼接，不落盘到 .git/config 的明文里除 remote 外）
git remote remove origin 2>/dev/null || true
git remote add origin "https://oauth2:${GITHUB_TOKEN}@github.com/${OWNER}/${REPO}.git"

echo "▶ 推送到 GitHub…"
git branch -M main 2>/dev/null || true
git push -u origin main --force

echo "✅ 推送完成：https://github.com/${OWNER}/${REPO}"

# 安全：推送后移除带 Token 的 remote，改为干净地址
git remote set-url origin "https://github.com/${OWNER}/${REPO}.git"
echo "✓ 已将 remote URL 还原为不含 Token 的干净地址"
