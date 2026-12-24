# -*- coding: utf-8 -*-
r"""用 Baostock 补齐历史日 K（2020-01-01 至今），输出到 data/market_daily/history/{sh_600519}.csv。

覆盖：8 大指数 + 个股观察台观察股 + 基金工作台 etf_map 里的场内 ETF。
幂等：已存在 CSV 时只追加最后日期之后的新数据。不改 TSP SQLite 表结构。

用法：
  backend\.venv\Scripts\python.exe scripts\backfill_history.py            # 增量补齐
  backend\.venv\Scripts\python.exe scripts\backfill_history.py --full     # 全部重下
"""
from __future__ import annotations

import argparse
import csv
import json
import sys
from datetime import date, datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "data"
OUT = DATA / "market_daily" / "history"
START = date(2020, 1, 1)
FIELDS = ["date", "open", "high", "low", "close", "volume", "amount", "pctChg"]

INDEXES = ["sh.000001", "sz.399001", "sz.399006", "sh.000300", "sh.000905", "sh.000016", "sh.000688", "bj.899050"]


def _to_bs(code: str) -> str | None:
    c = str(code or "").strip()
    if len(c) != 6 or not c.isdigit():
        return None
    if c[0] in ("6", "9", "5"):
        return "sh." + c
    if c[0] in ("4", "8"):
        return "bj." + c
    return "sz." + c


def collect_targets() -> list[str]:
    targets: list[str] = list(INDEXES)
    seen = set(targets)
    try:
        stocks = json.loads((DATA / "stock_desk" / "stocks.json").read_text(encoding="utf-8"))
        for s in stocks:
            bs = _to_bs(s.get("code"))
            if bs and bs not in seen:
                seen.add(bs); targets.append(bs)
    except Exception:
        pass
    try:
        em = json.loads((DATA / "fund_desk" / "etf_map.json").read_text(encoding="utf-8"))
        if isinstance(em, dict):
            items = list(em.values()) if "etf_code" not in em else [em]
        else:
            items = em if isinstance(em, list) else []
        for it in items:
            if not isinstance(it, dict):
                continue
            bs = _to_bs(it.get("etf_code"))
            if bs and bs not in seen:
                seen.add(bs); targets.append(bs)
    except Exception:
        pass
    return targets


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--full", action="store_true", help="忽略已有文件，从 2020-01-01 重下")
    ap.add_argument("--codes", default="", help="只补指定代码（逗号分隔，如 sh.600519,sh.515180）")
    args = ap.parse_args()
    try:
        import baostock as bs
    except ImportError:
        print("缺少 baostock，请先执行：uv pip install --python backend/.venv/Scripts/python.exe baostock")
        return 2
    OUT.mkdir(parents=True, exist_ok=True)
    lg = bs.login()
    if lg.error_code != "0":
        print("Baostock 登录失败:", lg.error_msg)
        return 1
    targets = [c.strip() for c in args.codes.split(",") if c.strip()] or collect_targets()
    today = date.today()
    summary = []
    try:
        for code in targets:
            f = OUT / (code.replace(".", "_") + ".csv")
            start = START
            existing = []
            if f.exists() and not args.full:
                with open(f, "r", encoding="utf-8", newline="") as fp:
                    existing = list(csv.DictReader(fp))
                if existing:
                    try:
                        last = datetime.strptime(existing[-1]["date"], "%Y-%m-%d").date()
                        start = last + timedelta(days=1)
                    except Exception:
                        start = START
            if start > today and existing:
                summary.append((code, len(existing), "已是最新"))
                continue
            rs = bs.query_history_k_data_plus(
                code, "date,open,high,low,close,volume,amount,pctChg", start_date=start.strftime("%Y-%m-%d"), end_date=today.strftime("%Y-%m-%d"), frequency="d", adjustflag="2"
            )
            rows = []
            while rs.error_code == "0" and rs.next():
                rows.append(rs.get_row_data())
            if rs.error_code != "0":
                summary.append((code, 0, f"失败: {rs.error_msg}"))
                continue
            if not rows:
                summary.append((code, len(existing), "无新数据"))
                continue
            mode = "w" if (args.full or not existing) else "a"
            with open(f, mode, encoding="utf-8", newline="") as fp:
                w = csv.writer(fp)
                if mode == "w":
                    w.writerow(FIELDS)
                for r in rows:
                    w.writerow(r)
            summary.append((code, len(existing) + len(rows), f"+{len(rows)} 行 -> {f.name}"))
    finally:
        bs.logout()
    for code, total, msg in summary:
        print(f"{code:12s} 共 {total:5d} 行  {msg}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
