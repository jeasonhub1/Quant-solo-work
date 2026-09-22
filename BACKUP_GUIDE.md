# 数据备份与 GitHub 同步指南

> 工作台数据与代码的备份策略。**核心原则：数据与代码分离**——代码进 Git，数据单独备份（含隐私，不进远程仓库）。

---

## 一、数据备份（`backup.sh`）

### 快速使用

```bash
cd /workspace/finance-workbench
./backup.sh                    # 备份到默认目录 /workspace/backups
./backup.sh /path/to/dir       # 指定备份目录
KEEP=30 ./backup.sh            # 保留最近 30 份（默认 20）
WITH_CODE=1 ./backup.sh        # 同时打包代码快照（约 1MB）
```

### 备份内容

| 项目 | 路径 | 说明 |
|---|---|---|
| **用户账号** | `backend/data/users.json` | PBKDF2 哈希，无明文密码 |
| **用户数据** | `backend/data/{用户名}/` | 各自选、持仓（**最重要**） |
| **ETF 轮动池** | `backend/etf_rotation_pool.json` | 自定义候选池 |
| **研究自选** | `backend/research_watchlist.json` | 7 角色投研标的 |
| **每日归档** | `backend/daily_archive.json` | 复盘历史（**持续增长**） |
| **每日笔记** | `backend/daily_notes.json` | 用户笔记 |
| **板块快照** | `backend/.cache/` | 美股/亚太板块缓存 |

### 恢复方式

```bash
tar xzf finwb-data-YYYYMMDD_HHMMSS.tar.gz
# 解出的 backend/ 目录直接覆盖回项目根目录即可
```

### 自动化（可选，每天 22:00 备份）

```bash
# 查看当前 crontab
crontab -l 2>/dev/null

# 添加定时任务（每天 22:00 备份，保留 30 份）
(crontab -l 2>/dev/null; echo "0 22 * * * cd /workspace/finance-workbench && KEEP=30 ./backup.sh >> /workspace/backups/backup.log 2>&1") | crontab -
```

---

## 二、代码推送 GitHub（`push_github.sh`）

### 前提：完成 GitHub 授权

代码仓库已初始化（70 个代码文件 / 21,255+ 行，2 次提交），`backend/data/` 等隐私数据**已被 `.gitignore` 排除**（已用 `git check-ignore -v` 逐条验证）。

授权方式（任选）：

1. **CodeBuddy 授权（推荐）**：在 CodeBuddy 设置 → 连接器中完成 GitHub 授权。
   授权成功后可自检：`curl -s http://github.agent-gateway.auth-proxy.local/_internal/accesstoken`
   —— 返回 JSON 里带 token 即成功；若仍返回 `code:17009 "Connector github is not authorized"` 说明授权还没生效。
2. **自备 Personal Access Token**：在 GitHub → Settings → Developer settings → Personal access tokens 生成（需 `repo` 权限）。

> ⚠️ 沙箱环境**不能直连 GitHub**（`api.github.com` 连通性为 000），只能走 agent-gateway 代理，因此方式 1 是首选；方式 2 的 Token 是给 `push_github.sh` 用的，脚本仍走代理通道。

### 推送命令

```bash
cd /workspace/finance-workbench

# 方式一：用辅助脚本（自动创建仓库 + 推送 + 还原 remote）
GITHUB_TOKEN=ghp_xxxxx ./push_github.sh <你的GitHub用户名> finance-workbench --private

# 方式二：手动
git remote add origin https://oauth2:$GITHUB_TOKEN@github.com/<用户名>/finance-workbench.git
git branch -M main
git push -u origin main
git remote set-url origin https://github.com/<用户名>/finance-workbench.git   # 推送后去除 Token
```

### 日常更新

```bash
cd /workspace/finance-workbench
git add -A
git commit -m "描述本次改动"
git push
```

---

## 三、离线兜底方案（git bundle）

若网络受限无法直连 GitHub，可用 bundle 单文件搬运：

```bash
# 在沙箱内生成（已生成：/workspace/finance-workbench.bundle）
cd /workspace/finance-workbench
git bundle create /workspace/finance-workbench.bundle --all

# 在你本地电脑上恢复
git clone /path/to/finance-workbench.bundle finance-workbench
cd finance-workbench
git remote set-url origin https://github.com/<用户名>/finance-workbench.git
git push -u origin main
```

---

## 四、`.gitignore` 保护清单

以下内容**不会**被推送到 GitHub（已在 `.gitignore` 中排除）：

- `backend/data/` —— 所有用户账号与个人数据
- `backend/*.json` —— 模块数据（轮动池、研究自选、每日归档等）
- `*.key`、`.env`、`.mfm_token` —— 凭证
- `harness_quant/` —— 2.3G 量化实验库（独立项目，与工作台无关）
- `*.db`、`*.sqlite` —— 数据库文件

> ⚠️ **验证方式**：`git status --ignored` 可查看被忽略的文件；`git check-ignore -v <文件>` 可查具体规则。

---

## 五、建议的备份节奏

| 频率 | 操作 | 命令 |
|---|---|---|
| 每次改动后 | 备份数据 | `./backup.sh` |
| 功能开发完 | 提交代码 | `git add -A && git commit -m "..."` |
| 每周 | 推送到 GitHub | `git push` |
| 每天（自动） | 定时备份 | 见上方 crontab |

*最后更新：2026-09-22*
