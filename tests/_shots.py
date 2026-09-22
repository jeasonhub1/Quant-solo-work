"""截图 4 个新增模块，作为交付预览产物。"""
import sys, os
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))) + "/backend")
from playwright.sync_api import sync_playwright

BASE = "http://127.0.0.1:8000"
TOKEN = os.environ.get("TOKEN", "")
OUT = "/workspace/finance-workbench/ui_preview"
os.makedirs(OUT, exist_ok=True)

with sync_playwright() as p:
    b = p.chromium.launch(args=["--no-sandbox"])
    pg = b.new_page(viewport={"width": 1440, "height": 900})
    pg.add_init_script("localStorage.setItem('finwb_token','%s')" % TOKEN)
    pg.goto(BASE + "/", wait_until="domcontentloaded")
    pg.wait_for_selector(".mod-btn[data-module='stock']", timeout=15000)
    pg.wait_for_timeout(1500)

    # 回测：股票→量化分析
    pg.click(".mod-btn[data-module='stock']"); pg.wait_for_timeout(800)
    pg.click(".sub-btn[data-sub='quant']"); pg.wait_for_timeout(1200)
    pg.fill("#btCode", "600519"); pg.click("#btBtn"); pg.wait_for_timeout(6000)
    pg.screenshot(path=os.path.join(OUT, "modC_backtest.png"))

    # 龙虎榜
    pg.click(".sub-btn[data-sub='longhubang']"); pg.wait_for_timeout(6000)
    pg.screenshot(path=os.path.join(OUT, "modA_longhubang.png"))

    # 研究引擎
    pg.click(".sub-btn[data-sub='research']"); pg.wait_for_timeout(7000)
    pg.screenshot(path=os.path.join(OUT, "modD_research.png"))

    # 海外深研
    pg.click(".mod-btn[data-module='overseas']"); pg.wait_for_timeout(1500)
    pg.click("#odFinBtn"); pg.wait_for_timeout(7000)
    pg.screenshot(path=os.path.join(OUT, "modB_overseas_fin.png"))
    b.close()
print("screenshots saved to", OUT)
