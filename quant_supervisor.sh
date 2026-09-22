#!/bin/bash
# 量化决策平台 · 保活守护
# 作用：每 20s 调用 quant_up.sh 做幂等检测，任意服务挂掉自动拉起。
# 用法（后台常驻）：
#   setsid nohup bash /workspace/finance-workbench/quant_supervisor.sh > /tmp/quant_supervisor.out 2>&1 &
#
# 说明（重要）：
#   本守护本身也是普通进程，沙箱「休眠」(hibernation) 仍会把它一并杀掉，
#   这是平台级限制，无法绝对永久。最大化可用性的做法：
#   - setsid 让服务脱离当前 shell，断连/会话结束不被杀；
#   - 守护循环自动拉起崩溃的服务；
#   - 沙箱 resume 后，发任意一条消息让本助手执行 quant_up.sh 即可秒级恢复。
SCRIPT=/workspace/finance-workbench/quant_up.sh
echo "[supervise] 守护启动 @ $(date '+%Y-%m-%d %H:%M:%S')"
while true; do
  bash "$SCRIPT" > /tmp/quant_supervise.log 2>&1
  sleep 20
done
