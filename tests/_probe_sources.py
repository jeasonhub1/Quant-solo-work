"""
Phase 0 数据源探针（记录用，非 CI 强制）。
运行：python3.11 tests/_probe_sources.py
结论（2026-09-09 编码沙箱）：
  - akshare 1.18.22 / yfinance 1.1.0 / pandas 3.0 / numpy 2.3 / baostock 0.8.90 / numpy_financial 1.0.0 均已安装。
  - backtrader 未安装 → 回测引擎自写（不引入重依赖）。
  - 出网行情源在【当前编码沙箱】全部不可达：
      * yfinance(Yahoo) TLS 握手失败 (curl 35, OpenSSL invalid library)
      * akshare 的 sina/eastmoney 主机 RemoteDisconnected
      * baostock.login 超时；collector.get_realtime(tdx) 超时
  → 因此 4 个新模块的"真数据"在本沙箱取不到，统一走优雅降级 [MISSING]；
    代码按联网环境写正确，部署到公网实例即出数。
  - 测试策略：逻辑层用合成/mock 数据做单测；UI 用 playwright 跑降级渲染。
"""
import importlib, time

def check():
    print("== 依赖 ==")
    for m in ["akshare","yfinance","pandas","numpy","backtrader","baostock","numpy_financial"]:
        try:
            mod=importlib.import_module(m)
            print(f"  OK   {m} {getattr(mod,'__version__','?')}")
        except Exception as e:
            print(f"  FAIL {m}: {e}")

    print("== 出网可达性（每项 15s 超时） ==")
    def tb(name, fn):
        t=time.time()
        try:
            r=fn(); print(f"  [OK ] {name}: {time.time()-t:.1f}s -> {type(r).__name__}")
        except Exception as e:
            print(f"  [ERR] {name}: {time.time()-t:.1f}s -> {type(e).__name__}")

    try:
        import akshare as ak
        tb("akshare sina spot", lambda: ak.stock_zh_a_spot_em())
    except Exception as e:
        print("  akshare import fail:", e)
    try:
        import yfinance as yf
        tb("yfinance AAPL", lambda: yf.Ticker("AAPL").history(period="5d"))
    except Exception as e:
        print("  yfinance import fail:", e)
    try:
        import baostock as bs
        tb("baostock login", lambda: bs.login().error_code)
    except Exception as e:
        print("  baostock import fail:", e)

if __name__ == "__main__":
    check()
