"""
回测引擎（模块 C）：真实成本建模的轻量向量化回测。
- 支持策略：dual_ma(双均线) / ma_volume(均线+放量突破) / sequoia(海龟突破复用)
- 真实成本：手续费(commission, 默认万2.5) + 滑点(slippage, 默认0.1%)
- T+1：信号在当根收盘生成，下一根开盘成交 → 天然满足 T+1（买入当日不可卖）
- 下单方式(size_mode)：fixed_ratio(固定仓位比例) / fixed_amount(固定金额) / fixed_shares(固定股数)
- 不引入 backtrader 等重依赖，纯 pandas/numpy，复用 collector 取数。

所有对外函数均回带 disclaimer；取数失败优雅降级为 ok=False + reason，绝不编造。
"""
from __future__ import annotations
import math
import numpy as np
import pandas as pd

try:
    import collector
    DISCLAIMER = getattr(collector, "DISCLAIMER", "数据仅供参考，不构成投资建议。")
except Exception:
    DISCLAIMER = "数据仅供参考，不构成投资建议。"


# ---------------- 信号生成（返回 len==n 的目标仓位序列 0/1，long-only） ----------------
def _signal_dual_ma(close, fast=5, slow=20):
    s = pd.Series(close, dtype="float64")
    ma_f = s.rolling(fast).mean().to_numpy()
    ma_s = s.rolling(slow).mean().to_numpy()
    tgt = np.zeros(len(close))
    for i in range(1, len(close)):
        if np.isnan(ma_f[i]) or np.isnan(ma_s[i]):
            tgt[i] = tgt[i - 1]
        elif ma_f[i] > ma_s[i]:
            tgt[i] = 1
        else:
            tgt[i] = 0
    return tgt


def _signal_ma_volume(close, vol, slow=20, vol_mult=1.5):
    s = pd.Series(close, dtype="float64")
    ma_s = s.rolling(slow).mean().to_numpy()
    v = pd.Series(vol, dtype="float64")
    ma_v = v.rolling(5).mean().to_numpy()
    tgt = np.zeros(len(close))
    for i in range(1, len(close)):
        if np.isnan(ma_s[i]) or np.isnan(ma_v[i]) or ma_v[i] <= 0:
            tgt[i] = tgt[i - 1]
        elif close[i] > ma_s[i] and vol[i] > vol_mult * ma_v[i]:
            tgt[i] = 1
        else:
            tgt[i] = 0
    return tgt


def _signal_sequoia(high, low, close, entry=20, exit_=10):
    """海龟式突破：收盘价创 entry 日新高 → 看多；跌破 exit_ 日新低 → 空仓。"""
    hi = pd.Series(high, dtype="float64").rolling(entry).max().to_numpy()
    lo = pd.Series(low, dtype="float64").rolling(exit_).min().to_numpy()
    tgt = np.zeros(len(close))
    for i in range(1, len(close)):
        if np.isnan(hi[i]) or np.isnan(lo[i]):
            tgt[i] = tgt[i - 1]
        elif close[i] >= hi[i - 1]:
            tgt[i] = 1
        elif close[i] <= lo[i - 1]:
            tgt[i] = 0
        else:
            tgt[i] = tgt[i - 1]
    return tgt


def _signal_series(strategy, close, open_, high, low, vol, p):
    if strategy == "ma_volume":
        return _signal_ma_volume(close, vol, slow=p.get("ma_long", 20), vol_mult=p.get("vol_mult", 1.5))
    if strategy == "sequoia":
        return _signal_sequoia(high, low, close, entry=p.get("ma_long", 20), exit_=p.get("ma_fast", 10))
    # 默认 dual_ma
    return _signal_dual_ma(close, fast=p.get("ma_fast", 5), slow=p.get("ma_long", 20))


# ---------------- 核心回测（接受 K 线列表，便于单测注入合成数据） ----------------
def _backtest_core(kl, strategy="dual_ma", commission=0.00025, slippage=0.001,
                   t1=True, size_mode="fixed_ratio", size_value=1.0,
                   ma_fast=5, ma_long=20, vol_mult=1.5, code="", name=""):
    n = len(kl)
    if n < 60:
        return {"ok": False, "code": code, "name": name,
                "reason": f"历史K线不足（仅 {n} 根，需≥60），无法回测", "disclaimer": DISCLAIMER}
    dates = [r.get("date", "") for r in kl]
    close = np.array([float(r.get("close", 0)) for r in kl], dtype="float64")
    open_ = np.array([float(r.get("open", r.get("close", 0))) for r in kl], dtype="float64")
    high = np.array([float(r.get("high", r.get("close", 0))) for r in kl], dtype="float64")
    low = np.array([float(r.get("low", r.get("close", 0))) for r in kl], dtype="float64")
    vol = np.array([float(r.get("vol", 0)) for r in kl], dtype="float64")

    p = {"ma_fast": ma_fast, "ma_long": ma_long, "vol_mult": vol_mult}
    target = _signal_series(strategy, close, open_, high, low, vol, p)  # 0/1 目标仓位

    init_cash = 100000.0
    equity = np.empty(n)
    hold = np.zeros(n)          # 实际持仓比例（0/≤1）
    cash = init_cash
    shares = 0.0
    trades = []
    last_buy_bar = -10
    prev_hold = 0.0

    for i in range(n):
        # 目标仓位由上一根收盘信号决定；本根开盘成交（T+1 自然满足）
        tgt = target[i - 1] if i >= 1 else 0.0
        px_open = open_[i]
        cur_price = close[i]

        # 计算目标持仓份额/比例
        if size_mode == "fixed_shares":
            tgt_frac = (size_value * px_open) / cash if cash > 0 else 0.0
        elif size_mode == "fixed_amount":
            tgt_frac = (size_value) / cash if cash > 0 else 0.0
        else:  # fixed_ratio
            tgt_frac = size_value
        tgt_frac = min(max(tgt_frac, 0.0), 1.0) if tgt > 0.5 else 0.0

        # 执行调仓（本根开盘，含滑点；T+1：买入当日不可卖 → 若 t1 且当天刚买则不允许卖）
        can_sell = True
        if t1 and (i - last_buy_bar) == 0 and prev_hold > 0.5:
            can_sell = False
        if tgt_frac < prev_hold and not can_sell:
            tgt_frac = prev_hold  # 强制持有，等下一根再卖

        if abs(tgt_frac - prev_hold) > 1e-9:
            exec_px = px_open * (1 + slippage if tgt_frac > prev_hold else 1 - slippage)
            turnover_frac = abs(tgt_frac - prev_hold)
            trade_notional = turnover_frac * cash
            cost = trade_notional * commission
            if tgt_frac > prev_hold:  # 买入
                shares += trade_notional / exec_px
                cash -= trade_notional
                last_buy_bar = i
                trades.append({"date": dates[i], "side": "BUY", "price": round(exec_px, 3),
                               "notional": round(trade_notional, 2), "reason": "信号翻多"})
            else:  # 卖出
                sell_val = shares * exec_px
                cash += sell_val
                shares = 0.0
                trades.append({"date": dates[i], "side": "SELL", "price": round(exec_px, 3),
                               "notional": round(sell_val, 2), "reason": "信号翻空"})
            cash -= cost
            prev_hold = tgt_frac

        # 当日组合价值
        port_val = cash + shares * cur_price
        equity[i] = port_val
        hold[i] = prev_hold

    eq = pd.Series(equity)
    ret = eq.pct_change().fillna(0.0).to_numpy()
    bh_ret_series = close / close[0] - 1
    bh_equity = init_cash * (1 + bh_ret_series)

    total_return = float(equity[-1] / init_cash - 1) * 100
    bh_total = float(close[-1] / close[0] - 1) * 100
    yrs = n / 252.0
    ann = float((equity[-1] / init_cash) ** (1 / yrs) - 1) * 100 if yrs > 0 else 0.0
    bh_ann = float((close[-1] / close[0]) ** (1 / yrs) - 1) * 100 if yrs > 0 else 0.0
    mdd = float((eq / eq.cummax() - 1).min() * 100)
    vol_d = float(np.std(ret) * math.sqrt(252) * 100)
    sharpe = float(np.mean(ret) / np.std(ret) * math.sqrt(252)) if np.std(ret) > 0 else 0.0
    win = [t for t in _pair_pnl(trades, close, dates) if t > 0]
    trade_n = len([t for t in trades if t["side"] == "BUY"])
    win_rate = round(len(win) / trade_n * 100, 1) if trade_n else None

    # 权益曲线（降采样到 ≤240 点，便于前端绘图）
    step = max(1, n // 240)
    curve = [{"date": dates[i], "equity": round(float(equity[i]), 2),
              "hold": round(float(hold[i]), 2),
              "buy_hold": round(float(bh_equity[i]), 2)}
             for i in range(0, n, step)]

    conclusion = _conclude(strategy, total_return, bh_total, sharpe, mdd, win_rate, trade_n)

    return {
        "ok": True, "code": code, "name": name,
        "strategy": strategy,
        "params": {"commission": commission, "slippage": slippage, "t1": t1,
                   "size_mode": size_mode, "size_value": size_value,
                   "ma_fast": ma_fast, "ma_long": ma_long, "years": None},
        "samples": n,
        "metrics": {
            "total_return": round(total_return, 2),
            "annualized": round(ann, 2),
            "max_drawdown": round(mdd, 2),
            "sharpe": round(sharpe, 2),
            "ann_vol": round(vol_d, 2),
            "trades": trade_n,
            "win_rate": win_rate,
            "excess_vs_hold": round(total_return - bh_total, 2),
        },
        "buy_hold": {"total_return": round(bh_total, 2), "annualized": round(bh_ann, 2)},
        "equity_curve": curve,
        "trades_sample": trades[:50],
        "conclusion": conclusion,
        "disclaimer": DISCLAIMER,
    }


def _pair_pnl(trades, close, dates):
    """把 BUY/SELL 配对，返回每笔收益率（粗略，按成交价）。"""
    out = []
    buypx = None
    for t in trades:
        if t["side"] == "BUY":
            buypx = t["price"]
        elif t["side"] == "SELL" and buypx:
            out.append(t["price"] / buypx - 1)
            buypx = None
    return out


def _conclude(strategy, tr, bh, sharpe, mdd, wr, tn):
    parts = []
    if tn == 0:
        parts.append("样本期内无完整买卖配对，策略未触发交易")
    else:
        if tr > bh:
            parts.append(f"策略累计 {tr:.1f}% 跑赢买入持有 {bh:.1f}%（超额 {tr-bh:.1f}pp）")
        else:
            parts.append(f"策略累计 {tr:.1f}% 跑输买入持有 {bh:.1f}%（差值 {tr-bh:.1f}pp）")
        if sharpe is not None:
            parts.append(f"夏普 {sharpe:.2f}" + ("（>1 尚可）" if sharpe > 1 else "（<1 偏弱）"))
        if mdd is not None:
            parts.append(f"最大回撤 {mdd:.1f}%")
        if wr is not None:
            parts.append(f"胜率 {wr:.0f}%")
    label = {"dual_ma": "双均线", "ma_volume": "均线+放量突破", "sequoia": "海龟突破"}[strategy]
    return f"【{label}】" + "；".join(parts)


# ---------------- 对外入口：取数 → 回测（联网即用，失败降级） ----------------
def run_backtest(symbol, strategy="dual_ma", commission=0.00025, slippage=0.001,
                 t1=True, size_mode="fixed_ratio", size_value=1.0, years=3,
                 ma_fast=5, ma_long=20, vol_mult=1.5, refresh=False, user=None):
    sym = collector.norm_symbol(symbol) if hasattr(collector, "norm_symbol") else symbol
    try:
        kl = collector.get_long_kline(sym, years=years)
    except Exception as e:
        return {"ok": False, "code": symbol, "reason": f"K线获取失败（数据源不可达）：{e}",
                "disclaimer": DISCLAIMER}
    if not kl or len(kl) < 60:
        return {"ok": False, "code": symbol,
                "reason": "历史K线不足或无网络，无法回测（需≥60根）", "disclaimer": DISCLAIMER}
    rt = {}
    try:
        rt = collector.get_realtime([sym]).get(sym, {}) or {}
    except Exception:
        rt = {}
    name = rt.get("name") or sym
    return _backtest_core(kl, strategy=strategy, commission=commission, slippage=slippage,
                          t1=t1, size_mode=size_mode, size_value=size_value,
                          ma_fast=ma_fast, ma_long=ma_long, vol_mult=vol_mult,
                          code=symbol, name=name)
