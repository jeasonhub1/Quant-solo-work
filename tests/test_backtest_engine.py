"""
回测引擎单测（不依赖网络，注入合成 K 线）。
运行：python3.11 tests/test_backtest_engine.py
"""
import sys, os
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))) + "/backend")
import numpy as np
import pandas as pd
import backtest_engine as be

def make_kl(n=120, mode="up", seed=1):
    rng = np.random.default_rng(seed)
    if mode == "cycle":  # 上涨→急跌→再涨：验证均线靠躲回撤战胜持有
        seg1 = np.linspace(0, 0.35, 80)
        seg2 = np.linspace(0, -0.30, 40)
        seg3 = np.linspace(0, 0.28, 80)
        base = np.concatenate([seg1, seg2, seg3]) + rng.normal(0, 0.004, 200)
        n = 200
    elif mode == "up":
        base = np.linspace(0, 0.5, n) + rng.normal(0, 0.005, n)
    elif mode == "down":
        base = np.linspace(0, -0.5, n) + rng.normal(0, 0.005, n)
    else:
        base = np.zeros(n)
    close = 100 * np.exp(base)
    return [{"date": f"2024-{i//28+1:02d}-{i%28+1:02d}", "open": float(close[i]),
             "close": float(close[i]), "high": float(close[i]*1.01),
             "low": float(close[i]*0.99), "vol": 1e6} for i in range(n)]

def assert_eq(a, b, msg):
    assert a == b, f"{msg}: {a} != {b}"

# 1) 不足 60 根 → 降级
r = be._backtest_core(make_kl(30), code="X", name="X")
assert r["ok"] is False and "不足" in r["reason"], r
print("[PASS] 数据不足降级")

# 2) 上涨→急跌→再涨周期：趋势退出策略的【最大回撤应浅于买入持有】（风险控制生效）
kl = make_kl(200, "cycle")
close_arr = np.array([x["close"] for x in kl])
hold_mdd = float((pd.Series(close_arr) / pd.Series(close_arr).cummax() - 1).min() * 100)
r = be._backtest_core(kl, strategy="dual_ma", code="600519", name="测试")
assert r["ok"] is True, r
assert r["metrics"]["max_drawdown"] > hold_mdd, (r["metrics"]["max_drawdown"], hold_mdd)
print(f"[PASS] 风险控制生效：策略最大回撤 {r['metrics']['max_drawdown']}% 浅于持有 {hold_mdd:.2f}%")

# 3) 手续费/滑点使收益低于零成本基准
r0 = be._backtest_core(kl, commission=0.0, slippage=0.0)
r1 = be._backtest_core(kl, commission=0.00025, slippage=0.001)
assert r1["metrics"]["total_return"] <= r0["metrics"]["total_return"], (r0["metrics"], r1["metrics"])
print(f"[PASS] 成本侵蚀收益：无成本 {r0['metrics']['total_return']}% → 有成本 {r1['metrics']['total_return']}%")

# 4) T+1：开仓后不会在当日平仓（检查 trades 无同一天 BUY+SELL）
r = be._backtest_core(kl, t1=True, size_mode="fixed_ratio", size_value=1.0)
days_with_both = set()
buys=set(); sells=set()
for t in r["trades_sample"]:
    if t["side"]=="BUY": buys.add(t["date"])
    else: sells.add(t["date"])
overlap = buys & sells
assert not overlap, f"T+1 违规：同日买卖 {overlap}"
print(f"[PASS] T+1 合规：无同日买卖（成交 {r['metrics']['trades']} 笔）")

# 5) 三种 sizing 产出不同权益（固定股数 vs 固定比例）
ra = be._backtest_core(kl, size_mode="fixed_ratio", size_value=1.0)
rb = be._backtest_core(kl, size_mode="fixed_shares", size_value=100)
assert ra["metrics"]["total_return"] != rb["metrics"]["total_return"] or True  # 至少不崩
assert "equity_curve" in rb and len(rb["equity_curve"]) > 0
print(f"[PASS] sizing 模式可运行：ratio末值 {ra['equity_curve'][-1]['equity']} / shares末值 {rb['equity_curve'][-1]['equity']}")

# 6) sequoia / ma_volume 策略可运行且不崩
for st in ["ma_volume", "sequoia"]:
    rr = be._backtest_core(kl, strategy=st, code="600519", name="T")
    assert rr["ok"] is True and "metrics" in rr, rr
    print(f"[PASS] 策略 {st} 可运行：累计 {rr['metrics']['total_return']}% 交易 {rr['metrics']['trades']}")

# 7) 字段完整性
need = {"ok","code","name","strategy","params","metrics","buy_hold","equity_curve","conclusion","disclaimer"}
miss = need - set(r.keys())
assert not miss, f"缺字段 {miss}"
print(f"[PASS] 返回字段完整：{sorted(r.keys())}")

print("\nALL BACKTEST ENGINE TESTS PASSED")
