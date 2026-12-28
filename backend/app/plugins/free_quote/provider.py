"""腾讯免费实时行情 (qt.gtimg.cn) 内置数据源 provider。

只声明 realtime 数据集, 接入 custom loader 注册表后由 quote_service 路由调用:
  - get_realtime()            股票全市场快照 (本地 instruments 维表的全部 A 股, 腾讯批量)
  - get_realtime_indices()    指数按码补拉 (核心指数 / 基准指数 / 监控指数)
  - get_realtime_symbols()    ETF 与自选/详情标的按码补拉
  - test_dataset("realtime")  设置页"试拉"语义

单位与口径对齐 docs/plugin-development.md §3:
  - Tencent 返回 GBK 文本, `v_sh600519="1~名称~代码~现价~昨收~开盘~成交量(手)~..."` 用 ~ 分隔;
    字段位: 1 名称, 2 代码, 3 现价, 4 昨收, 5 开盘, 6 成交量(手), 30 行情时间(YYYYMMDDHHMMSS),
    31 涨跌额, 32 涨跌幅(%), 33 最高, 34 最低, 37 成交额(万元), 38 换手率(%).
  - 涨跌幅/换手率入口契约小数制 (0.0366 = 3.66%) → 显式 /100。
  - 成交量已是手, 直接透传; 成交额 万元 → 元 (×10000)。
  - 振幅不提供 (None), 由 enriched 管道按历史口径计算。
  - 失败语义: get_realtime 软失败返回 [], get_realtime_indices / get_realtime_symbols
    失败返回 None, 成功无数据返回 []。

性能与限频 (实测 2026-12):
  - 腾讯单请求 URL 上限约 900 只代码 (1000 只报 414), 全市场 ~5900 只分 7 批并发 (7 线程),
    单轮约 8s → 建议在设置页把实时轮询间隔调到 15-30s。
"""

from __future__ import annotations

import logging
import math
import threading
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path

logger = logging.getLogger(__name__)

_DATASETS = ("realtime",)

_TX_QUOTE_URL = "https://qt.gtimg.cn/q="
_TX_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/124.0 Safari/537.36"
    ),
    "Referer": "https://gu.qq.com/",
}
_MAX_CODES_PER_REQUEST = 900  # 实测 900 正常, 1000 报 414 Request-URI Too Large
_FETCH_WORKERS = 7
_HTTP_TIMEOUT_S = 15.0
_HTTP_ATTEMPTS = 3
_CN_TZ = timezone(timedelta(hours=8))

# 本地 instruments 维表不可用时的兜底: 东财全市场代码表 (仅代码, 低频刷新)
_EM_CLIST_URL = (
    "https://push2.eastmoney.com/api/qt/clist/get"
    "?pn={pn}&pz=100&po=1&np=1&fltt=2&invt=2&fid=f12"
    "&fs=m:0+t:6,m:0+t:80,m:1+t:2,m:1+t:23,m:0+t:81+s:2048"
    "&fields=f12"
)
_EM_UNIVERSE_TTL_S = 12 * 3600
_EM_MAX_PAGES = 80


def availability() -> tuple[bool, str]:
    """loader 启动自检: 腾讯免费行情无需 Key, 始终可用。不抛异常。"""
    return True, "ok"


@dataclass
class _FreeQuoteConfig:
    """轻量 config shim, 让 custom loader 的 provider_has_dataset 能识别本 provider。"""

    name: str = "free_quote"
    display_name: str = "腾讯免费行情"
    datasets: dict = field(default_factory=lambda: dict.fromkeys(_DATASETS))
    path: None = None
    builtin: bool = True


def _num(value) -> float | None:
    if value is None:
        return None
    s = str(value).strip()
    if s in ("", "-", "--", "None", "null"):
        return None
    try:
        v = float(s)
    except (TypeError, ValueError):
        return None
    if math.isnan(v) or math.isinf(v):
        return None
    return v


def _tx_code(symbol: str) -> str | None:
    """内部 symbol (600519.SH / 159915.SZ / 920001.BJ) → 腾讯代码 (sh600519)。"""
    s = str(symbol or "").strip().upper()
    if not s:
        return None
    if "." in s:
        code, _, exch = s.partition(".")
        ex = exch.lower()
        if ex in ("sh", "sz", "bj") and code.isdigit():
            return ex + code
        return None
    if not s.isdigit():
        return None
    if s.startswith(("92", "4", "8")):
        return "bj" + s
    if s.startswith(("5", "6", "9")):
        return "sh" + s
    return "sz" + s


def _parse_tx_time_ms(text: str) -> int | None:
    """腾讯行情时间 YYYYMMDDHHMMSS (北京时间) → 毫秒时间戳。"""
    s = (text or "").strip()
    if len(s) != 14 or not s.isdigit():
        return None
    try:
        dt = datetime.strptime(s, "%Y%m%d%H%M%S").replace(tzinfo=_CN_TZ)
    except ValueError:
        return None
    return int(dt.timestamp() * 1000)


def _parse_line(line: str, fetched_ms: int) -> dict | None:
    """单条腾讯行情 → 内部 realtime record。字段缺失/非法时返回 None。"""
    raw = (line or "").strip().rstrip(";").strip()
    if not raw or '="' not in raw:
        return None
    key, _, rest = raw.partition('="')
    key = key.strip()
    if not key.startswith("v_"):
        return None
    tag = key[2:]
    if tag.startswith("s_"):  # 简版行情行 (v_s_sh000001), 不携带完整字段
        return None
    ex = tag[:2].lower()
    code = tag[2:]
    if ex not in ("sh", "sz", "bj") or not code:
        return None
    body = rest.rsplit('"', 1)[0]
    f = body.split("~")
    if len(f) < 39:
        return None

    last = _num(f[3])
    prev = _num(f[4])
    change_amount = _num(f[31])
    change_pct_pct = _num(f[32])
    if change_amount is None and last is not None and prev is not None:
        change_amount = last - prev
    change_pct = change_pct_pct / 100.0 if change_pct_pct is not None else None
    if change_pct is None and change_amount is not None and prev not in (None, 0):
        change_pct = change_amount / prev

    amount_wan = _num(f[37])
    turnover_pct = _num(f[38])
    ts = _parse_tx_time_ms(f[30]) or fetched_ms

    return {
        "symbol": f"{code}.{ex.upper()}",
        "name": (f[1] or "").strip() or None,
        "last_price": last,
        "prev_close": prev,
        "open": _num(f[5]),
        "high": _num(f[33]),
        "low": _num(f[34]),
        "volume": _num(f[6]),
        "amount": round(amount_wan * 10000.0, 2) if amount_wan is not None else None,
        "change_pct": change_pct,
        "change_amount": change_amount,
        "amplitude": None,  # 不启发式, 交给 enriched 历史口径计算
        "turnover_rate": turnover_pct / 100.0 if turnover_pct is not None else None,
        "timestamp": ts,
        "session": None,
    }


class FreeQuoteProvider:
    """腾讯免费实时行情数据源 (qt.gtimg.cn)。"""

    name = "free_quote"
    builtin = True

    def __init__(self) -> None:
        self.config = _FreeQuoteConfig()
        self._lock = threading.Lock()
        self._universe_cache: list[str] | None = None
        self._universe_mtime_ns: int | None = None
        self._em_universe: list[str] = []
        self._em_universe_at: float = 0.0

    def close(self) -> None:  # loader 重建注册表时会对每个 provider 调 close
        self._universe_cache = None
        self._universe_mtime_ns = None
        self._em_universe = []
        self._em_universe_at = 0.0

    # ---- HTTP ----
    @staticmethod
    def _http_get_text(url: str) -> str:
        last_err: Exception | None = None
        for attempt in range(_HTTP_ATTEMPTS):
            try:
                req = urllib.request.Request(url, headers=_TX_HEADERS)
                with urllib.request.urlopen(req, timeout=_HTTP_TIMEOUT_S) as resp:
                    return resp.read().decode("gbk", "ignore")
            except Exception as e:  # noqa: BLE001
                last_err = e
                if attempt + 1 < _HTTP_ATTEMPTS:
                    time.sleep(0.4 * (attempt + 1))
        raise last_err if last_err is not None else RuntimeError("http request failed")

    # ---- 标的清单 ----
    @staticmethod
    def _instruments_path() -> Path:
        from app.config import settings

        return Path(settings.data_dir) / "instruments" / "instruments.parquet"

    def _load_local_universe(self) -> list[str]:
        path = self._instruments_path()
        try:
            st = path.stat()
        except OSError:
            return []
        if self._universe_cache is not None and st.st_mtime_ns == self._universe_mtime_ns:
            return self._universe_cache
        try:
            import polars as pl

            df = pl.read_parquet(path, columns=["symbol"])
            syms = [str(s).strip().upper() for s in df["symbol"].to_list() if s]
            syms = [s for s in syms if s]
        except Exception as e:  # noqa: BLE001
            logger.warning("free_quote 读取本地标的维表失败: %s", e)
            return []
        if syms:
            self._universe_cache = syms
            self._universe_mtime_ns = st.st_mtime_ns
        return syms

    @staticmethod
    def _fetch_eastmoney_universe() -> list[str]:
        """兜底: 东财代码表 (仅 f12 代码列), 单线程低频分页, 避免触发限频。"""
        syms: list[str] = []
        seen: set[str] = set()
        for pn in range(1, _EM_MAX_PAGES + 1):
            url = _EM_CLIST_URL.format(pn=pn)
            data = None
            for attempt in range(3):
                try:
                    req = urllib.request.Request(
                        url, headers={"User-Agent": _TX_HEADERS["User-Agent"]}
                    )
                    with urllib.request.urlopen(req, timeout=_HTTP_TIMEOUT_S) as resp:
                        import json as _json

                        payload = _json.loads(resp.read().decode("utf-8", "ignore"))
                    data = (payload.get("data") or {}).get("diff") or []
                    break
                except Exception as e:  # noqa: BLE001
                    if attempt == 2:
                        logger.warning("free_quote 东财代码表第 %d 页拉取失败: %s", pn, e)
                    else:
                        time.sleep(0.6 * (attempt + 1))
            if not data:
                break
            for row in data:
                code = str(row.get("f12") or "").strip()
                if not code.isdigit():
                    continue
                if code.startswith(("92", "4", "8")):
                    sym = f"{code}.BJ"
                elif code.startswith(("5", "6", "9")):
                    sym = f"{code}.SH"
                else:
                    sym = f"{code}.SZ"
                if sym not in seen:
                    seen.add(sym)
                    syms.append(sym)
            if len(data) < 100:
                break
            time.sleep(0.08)
        return syms

    def _universe(self) -> list[str]:
        with self._lock:
            local = self._load_local_universe()
            if local:
                return list(local)
            now = time.time()
            if self._em_universe and now - self._em_universe_at < _EM_UNIVERSE_TTL_S:
                return list(self._em_universe)
        # 网络兜底放锁外, 避免阻塞
        remote = self._fetch_eastmoney_universe()
        if remote:
            with self._lock:
                self._em_universe = remote
                self._em_universe_at = time.time()
            return list(remote)
        with self._lock:
            return list(self._em_universe)

    # ---- 批量取价 ----
    def _fetch_symbols_internal(self, symbols: list[str]) -> list[dict] | None:
        """按码批量拉取。全部批次成功返回 records (可能为空列表); 任一最终失败返回 None。"""
        tx_codes: list[str] = []
        seen: set[str] = set()
        for s in symbols or []:
            c = _tx_code(s)
            if c and c not in seen:
                seen.add(c)
                tx_codes.append(c)
        if not tx_codes:
            return []
        batches = [
            tx_codes[i : i + _MAX_CODES_PER_REQUEST]
            for i in range(0, len(tx_codes), _MAX_CODES_PER_REQUEST)
        ]
        fetched_ms = int(time.time() * 1000)
        texts: list[str | None] = [None] * len(batches)

        def work(idx: int) -> None:
            try:
                texts[idx] = self._http_get_text(_TX_QUOTE_URL + ",".join(batches[idx]))
            except Exception as e:  # noqa: BLE001
                logger.warning("free_quote 拉取失败 (批次 %d, %d 只): %s", idx, len(batches[idx]), e)
                texts[idx] = None

        if len(batches) == 1:
            work(0)
        else:
            with ThreadPoolExecutor(max_workers=min(_FETCH_WORKERS, len(batches))) as ex:
                list(ex.map(work, range(len(batches))))
        if any(t is None for t in texts):
            return None
        records: list[dict] = []
        for text in texts:
            for line in (text or "").split(";"):
                rec = _parse_line(line, fetched_ms)
                if rec is not None:
                    records.append(rec)
        return records

    # ---- realtime ----
    def get_realtime(self) -> list[dict]:
        """A 股全市场实时快照 → 内部 realtime records。失败软返回空列表(不阻断轮询)。"""
        try:
            universe = self._universe()
        except Exception as e:  # noqa: BLE001
            logger.warning("free_quote 获取标的清单失败: %s", e)
            return []
        if not universe:
            logger.warning("free_quote 标的清单为空, 跳过本轮实时行情")
            return []
        t0 = time.perf_counter()
        records = self._fetch_symbols_internal(universe)
        if records is None:
            logger.warning("free_quote 全市场实时行情拉取失败 (部分批次失败), 本轮放弃")
            return []
        if not records:
            logger.warning("free_quote 全市场实时行情返回 0 条, 疑似腾讯接口结构变化")
            return []
        logger.info(
            "free_quote 实时行情拉取完成: %d 条 (清单 %d 只, 耗时 %.2fs)",
            len(records), len(universe), time.perf_counter() - t0,
        )
        return records

    def get_realtime_indices(self, symbols: list[str]) -> list[dict] | None:
        """指数实时快照补充。失败返回 None (保留上轮指数缓存), 成功无数据返回 []。"""
        wanted = [s for s in (symbols or []) if s]
        if not wanted:
            return []
        records = self._fetch_symbols_internal(wanted)
        if records is None:
            logger.warning("free_quote 指数行情拉取失败, 沿用上轮缓存")
            return None
        logger.info("free_quote 指数行情拉取完成: %d 只 (请求 %d 只)", len(records), len(wanted))
        return records

    def get_realtime_symbols(self, symbols: list[str], *, asset_type: str = "stock") -> list[dict] | None:
        """ETF / 自选 / 详情标的按码补拉。失败返回 None, 成功无数据返回 []。"""
        wanted = [s for s in (symbols or []) if s]
        if not wanted:
            return []
        records = self._fetch_symbols_internal(wanted)
        if records is None:
            logger.warning("free_quote 按码补拉失败 (%s, %d 只)", asset_type, len(wanted))
            return None
        return records

    # ---- 试拉 ----
    def test_dataset(self, dataset: str, symbols: list[str] | None = None) -> dict:
        if dataset != "realtime":
            return {
                "provider": self.name,
                "dataset": dataset,
                "rows": 0,
                "error": f"腾讯免费行情插件仅接入 realtime 数据集, 未提供 {dataset} (自动回退 TickFlow)",
            }
        rows: list[dict] | None
        if symbols:
            rows = self._fetch_symbols_internal(list(symbols)[:50])
        else:
            rows = self.get_realtime()
        if not rows:
            return {
                "provider": self.name,
                "dataset": "realtime",
                "rows": 0,
                "error": "腾讯行情接口无返回或拉取失败, 请检查网络(需可访问 qt.gtimg.cn)",
            }
        return {
            "provider": self.name,
            "dataset": "realtime",
            "rows": len(rows),
            "columns": list(rows[0].keys()),
            "preview": rows[:5],
        }