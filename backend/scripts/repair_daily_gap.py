"""定向修复某一天的日K缺口(股票+除权因子+enriched+指数/ETF)。

日常盘后管道 `POST /api/pipeline/run` 不会回补历史缺口(它从本地最新日落点往后拉),
所以缺某一天时要单独跑:

    backend\\.venv\\Scripts\\python.exe scripts\\repair_daily_gap.py --date 2026-12-24

注意: 运行前先停掉 3018 端口上的服务(避免与实时行情线程同时写 parquet)。
"""
from __future__ import annotations

import argparse
import sys
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--date", required=True, help="起始日期 YYYY-MM-DD(从该日起补到最新)")
    args = ap.parse_args()
    start = date.fromisoformat(args.date)

    from app.repository import DataStore, KlineRepository
    from app.tickflow.policy import detect_capabilities
    from app.jobs import daily_pipeline

    store = DataStore()
    repo = KlineRepository(store)
    capset = detect_capabilities()

    last = {"stage": "", "pct": -1}

    def on_progress(stage: str, pct: int, msg: str, **_kw) -> None:
        if (stage, pct) != (last["stage"], last["pct"]):
            last["stage"], last["pct"] = stage, pct
            print(f"[{pct:3d}%] {stage}: {msg}", flush=True)

    res = daily_pipeline.run_now(repo, capset, on_progress=on_progress, override_start_date=start)
    print("RESULT:", {k: v for k, v in (res or {}).items() if k in ("new_daily_days", "written_daily", "new_enriched_days", "skipped_stages", "errors")})
    try:
        repo.refresh_cache()
    except Exception as e:  # noqa: BLE001
        print("refresh_cache failed:", e)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())