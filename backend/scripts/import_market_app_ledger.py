# -*- coding: utf-8 -*-
"""把 market-app 的真实账本（data/portfolios/Q7QEHGCB.json）导入 Tick Stock Panel 基金工作台。

做法：
- 读账本 baskets[].items[]，只取「仍有持仓」的条目（份额>0 或 市值>0），按 篮子 → 基金 折算成
  fund_desk 的 funds.json 结构：{code, name, category, shares, cost(单位成本), basket, note, ...}
- 同一代码多条（例如 021533 分两批未知价申购、账本 shares=null）：按每批「金额 ÷ 买入日收盘净值」折算份额后再合并；
  买入日净值取不到时退回「账本市值 ÷ 最新净值」。
- 现金 / 目标方案 N1 / 篮子分组写入 profile.json
- 旧数据先备份到 data/fund_desk/_backup_before_ledger_switch_<ts>/

用法：
  python scripts/import_market_app_ledger.py --ledger ".../Q7QEHGCB.json" --dry-run
  python scripts/import_market_app_ledger.py --ledger ".../Q7QEHGCB.json" --apply
"""
from __future__ import annotations

import argparse
import json
import re
import shutil
import sys
from datetime import datetime
from pathlib import Path

_BACKEND = Path(__file__).resolve().parents[1]
if str(_BACKEND) not in sys.path:
    sys.path.insert(0, str(_BACKEND))

from app.custom import fund_desk as FD  # noqa: E402

# 账本篮子名 → 目标方案里的篮子组（N1 只有 6 档，半导体设备与卫星创新药同属「卫星」）
BASKET_GROUP = {
    "债/固收+": "债/固收+",
    "红利": "红利",
    "黄金": "黄金",
    "美股": "美股",
    "宽基": "宽基",
    "半导体设备": "卫星",
    "卫星创新药": "卫星",
}

DEFAULT_TARGETS = {
    "债/固收+": 31.82,
    "红利": 22.73,
    "黄金": 13.64,
    "美股": 13.64,
    "宽基": 9.09,
    "卫星": 9.09,
}


def _code_of(it: dict) -> str:
    code = str(it.get("code") or "").strip()
    if re.fullmatch(r"\d{6}", code):
        return code
    m = re.match(r"^\s*(\d{6})\b", str(it.get("name") or ""))
    return m.group(1) if m else ""


def _strip_code(name: str, code: str) -> str:
    n = (name or "").strip()
    if code and n.startswith(code):
        n = n[len(code):].strip(" -·")
    return n or code


def _is_cleared(it: dict) -> bool:
    status = str(it.get("status") or "")
    shares = it.get("shares")
    amount = it.get("amount") or 0
    return status.startswith("已清") or (isinstance(shares, (int, float)) and shares <= 0 and amount <= 0)


def build_from_ledger(ledger: dict) -> tuple[list[dict], dict, list[str]]:
    notes: list[str] = []
    ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    raw: dict[str, dict] = {}
    for b in ledger.get("baskets") or []:
        bname = (b.get("name") or "").strip()
        for it in b.get("items") or []:
            code = _code_of(it)
            nm = _strip_code(it.get("name") or "", code)
            if not code:
                notes.append(f"跳过无代码条目：{nm}（{bname}）")
                continue
            if _is_cleared(it):
                notes.append(f"跳过已清仓：{code} {nm}（{it.get('status') or '份额 0'}）")
                continue
            e = raw.setdefault(code, {"code": code, "name": nm, "basket": bname, "batches": [], "notes": []})
            e["batches"].append(it)
            if it.get("merged_in"):
                e["notes"].append("含并入的 " + "、".join(f"{m.get('name')}({m.get('code') or '无代码'})" for m in it["merged_in"]))
            if (it.get("redeem") or {}).get("settle_note"):
                e["notes"].append("已扣除到账的赎回部分，余份额按账本")

    histories: dict[str, dict[str, float]] = {}

    def nav_on(code: str, day: str) -> float | None:
        if code not in histories:
            try:
                histories[code] = {r["date"]: r["nav"] for r in FD.fetch_fund_history(code, 200)}
            except Exception:  # noqa: BLE001
                histories[code] = {}
        h = histories[code]
        if not h:
            return None
        for d in sorted(h):
            if d >= day:
                return h[d]
        return h[max(h)]

    items_out: list[dict] = []
    for code, e in raw.items():
        batches = e["batches"]
        shares_total = 0.0
        cost_total = 0.0
        note = "；".join(e["notes"]) if e["notes"] else ""
        all_have_shares = all(isinstance(b.get("shares"), (int, float)) and b.get("shares") > 0 for b in batches)
        if all_have_shares:
            for b in batches:
                sh = float(b["shares"])
                uc = b.get("unit_cost") or ((float(b.get("cost")) / sh) if b.get("cost") and sh else 0.0)
                shares_total += sh
                cost_total += sh * float(uc)
        else:
            # 未知价申购：份额按「买入金额 ÷ 买入日收盘净值」折算（T 日确认口径）
            est_parts = []
            for b in batches:
                # 买入金额以 cost（实际投入）为准；账本里 amount 对未知价申购只是占位估算
                amt = float(b.get("cost") or b.get("amount") or 0)
                buy_day = str(b.get("buy_date") or "")[:10]
                nav = nav_on(code, buy_day) if buy_day else None
                if nav:
                    sh = amt / nav
                    cost_total += amt
                    note = (note + "；" if note else "") + f"{buy_day} 申购 {amt:.0f} 按净值 {nav} 折 {sh:.2f} 份"
                else:
                    sh = 0.0
                    note = (note + "；" if note else "") + f"{buy_day or '日期未知'} 申购 {amt:.0f} 无买入日净值，未计入份额"
                est_parts.append(f"{buy_day} {amt:.0f}→{sh:.2f}份")
                shares_total += sh
            if not cost_total:
                cost_total = float(sum(float(b.get("cost") or 0) for b in batches))
            notes.append(f"{code} 未知价申购批次：{'，'.join(est_parts)}")
        if shares_total <= 0 or cost_total <= 0:
            notes.append(f"{code} {e['name']} 无法折算份额/成本，未写入")
            continue
        items_out.append({
            "code": code,
            "name": e["name"],
            "category": "otc",  # 账本内均为场外基金（债券/联接/混合/黄金联接），不做场内猜测（01xxxx 易误判）
            "shares": round(shares_total, 4),
            "cost": round(cost_total / shares_total, 4),
            "basket": e["basket"],
            "note": note,
            "created_at": ts,
            "updated_at": ts,
        })

    profile = {
        "source": "market-app Q7QEHGCB.json",
        "as_of": ledger.get("as_of"),
        "imported_at": ts,
        "cash_amount": round(float(ledger.get("cash_amount") or 0), 2),
        "ledger_totals": {
            "total_assets": ledger.get("total_assets"),
            "invested": ledger.get("invested"),
            "float_pnl": ledger.get("float_pnl"),
            "float_pct": ledger.get("float_pct"),
        },
        "plan": {
            "name": "N1",
            "label": "N1 · 归一化（卫星 10%）",
            "raw": {"债/固收+": 35, "红利": 25, "黄金": 15, "美股": 15, "宽基": 10, "卫星": 10},
            "targets": DEFAULT_TARGETS,
            "note": "原值 35/25/15/15/10/10 合计 110，等比缩放 100/110 后取两位小数；卫星档 = 半导体设备 + 卫星创新药",
        },
        "basket_group": BASKET_GROUP,
        "rules": ledger.get("rules") or {},
        "exit_policy": ledger.get("exit_policy") or {},
        "pending_exit": {"count": (ledger.get("pending_exit") or {}).get("count", 0)},
    }
    return items_out, profile, notes


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--ledger", required=True)
    ap.add_argument("--apply", action="store_true")
    args = ap.parse_args()

    ledger = json.loads(Path(args.ledger).read_text(encoding="utf-8"))
    funds, profile, notes = build_from_ledger(ledger)

    print(f"解析到 {len(funds)} 只持仓，现金 ¥{profile['cash_amount']:.2f}，账本 as_of={profile['as_of']}")
    baskets: dict[str, int] = {}
    cost_sum = 0.0
    for f in funds:
        baskets[f["basket"]] = baskets.get(f["basket"], 0) + 1
        cost_sum += f["shares"] * f["cost"]
    print("篮子分布：", "，".join(f"{k} {v} 只" for k, v in baskets.items()))
    for f in funds:
        print(f"  {f['code']} {f['name'][:24]:<26} {f['basket']:<8} 份额 {f['shares']:<10} 成本 {f['cost']}")
    for n in notes:
        print("  *", n)
    print(f"持仓成本合计 ¥{cost_sum:.2f}（+ 现金 ¥{profile['cash_amount']:.2f} = ¥{cost_sum + profile['cash_amount']:.2f}）")

    if not args.apply:
        print("dry-run：未写盘。加 --apply 生效。")
        return 0

    root = FD._root()
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    backup = root / f"_backup_before_ledger_switch_{ts}"
    backup.mkdir(parents=True, exist_ok=True)
    for name in ("funds.json", "profile.json", "snapshots.json", "advices.json", "dsh_runs.json"):
        p = root / name
        if p.exists():
            shutil.copy2(p, backup / name)
    print("已备份旧数据到", backup)

    FD._write("funds.json", funds)
    FD._write("profile.json", profile)
    # 旧快照 / 旧建议基于旧 18 只持仓，已备份后清空，避免与真实账本混淆
    FD._write("snapshots.json", {})
    FD._write("advices.json", [])
    FD._write("dsh_runs.json", [])
    print("已写入 funds.json、profile.json，并清空旧快照/建议/运行记录（备份可恢复）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())