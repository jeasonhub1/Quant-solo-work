"""回测前数据新鲜度检查。

判定本地日K(kline_daily)最新分区是否已经覆盖"最近一个应已收盘的交易日":
  - 交易日按工作日近似(周一~周五), 不依赖外部交易日历(免费档没有日历接口);
  - 北京时间 15:30 前视为当天尚未收盘, 期望最新日回退到上一个工作日;
  - 最新分区必须不是"盘中快照/残缺分区"(行数 >= MIN_FULL_ROWS), 否则取上一个工作日;
  - 新鲜度落后时, 回测接口直接 409 拒绝, 避免拿过期数据静默回测。
"""
from __future__ import annotations

import re
from datetime import date, datetime, timedelta

from app.market_time import cn_now

MIN_FULL_ROWS = 500
_DATE_DIR_RE = re.compile(r"^date=(\d{4}-\d{2}-\d{2})$")
_CLOSE_HM = (15, 30)


def expected_latest_trading_day(now: datetime | None = None) -> date:
    n = now or cn_now()
    d = n.date()
    if (n.hour, n.minute) < _CLOSE_HM:
        d -= timedelta(days=1)
    while d.weekday() >= 5:
        d -= timedelta(days=1)
    return d


def _latest_full_partition(data_dir) -> tuple[date | None, int]:
    """最新一个"行数足够"的 kline_daily 分区日期与行数。"""
    import pyarrow.parquet as pq

    root = data_dir / "kline_daily"
    if not root.is_dir():
        return None, 0
    cands: list[tuple[date, object]] = []
    for d in root.iterdir():
        m = _DATE_DIR_RE.match(d.name)
        if m and d.is_dir():
            try:
                cands.append((date.fromisoformat(m.group(1)), d))
            except ValueError:
                continue
    cands.sort(key=lambda t: t[0], reverse=True)
    for day, path in cands[:10]:
        part = path / "part.parquet"
        if not part.is_file():
            continue
        try:
            rows = pq.ParquetFile(part).metadata.num_rows
        except Exception:  # noqa: BLE001
            continue
        if rows >= MIN_FULL_ROWS:
            return day, rows
    return None, 0


def _weekdays_between(a: date, b: date) -> int:
    """a 之后到 b(含)之间的工作日天数; b<=a 返回 0。"""
    n = 0
    d = a + timedelta(days=1)
    while d <= b:
        if d.weekday() < 5:
            n += 1
        d += timedelta(days=1)
    return n


def compute(data_dir, now: datetime | None = None) -> dict:
    n = now or cn_now()
    expected = expected_latest_trading_day(n)
    latest, rows = _latest_full_partition(data_dir)
    lag = _weekdays_between(latest, expected) if latest else None
    stale = latest is None or latest < expected
    if latest is None:
        message = "本地没有任何完整的日K分区，请先运行一次盘后管道同步日K"
    elif stale:
        message = (
            f"日K数据最新只到 {latest}（{rows} 只），最近应已收盘的交易日是 {expected}"
            f"（落后约 {lag} 个交易日）。请先到「数据」页同步，或运行 backend/scripts/repair_daily_gap.py --date {latest + timedelta(days=1)} 补齐后再回测"
        )
    else:
        message = f"日K数据已更新至 {latest}（{rows} 只），与最近收盘交易日一致"
    return {
        "stale": stale,
        "latest": latest.isoformat() if latest else None,
        "rows": rows,
        "expected": expected.isoformat(),
        "lag_trading_days": lag,
        "checked_at": n.strftime("%Y-%m-%d %H:%M:%S"),
        "message": message,
    }


class StaleDailyDataError(RuntimeError):
    def __init__(self, info: dict):
        super().__init__(info.get("message") or "日K数据不新鲜")
        self.info = info