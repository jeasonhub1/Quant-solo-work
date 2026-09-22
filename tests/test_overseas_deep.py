"""
模块 B 海外深研 前端冒烟测试：
1) 顶层「海外深研」模块按钮存在
2) 财报 subtab：查询 TSLA → 渲染年报指标表（真实 or 降级都可，结构正确）
3) 期权链 / SEC subtab：yfinance 沙箱不可达 → 优雅降级（warn-item 含原因），不崩溃
4) 免责声明出现
"""
import sys, os, time
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))) + "/backend")
from playwright.sync_api import sync_playwright

BASE = "http://127.0.0.1:8000"
TOKEN = os.environ.get("TOKEN", "")

def main():
    fails = []
    def chk(name, ok):
        print(("PASS " if ok else "FAIL ") + name)
        if not ok: fails.append(name)

    with sync_playwright() as p:
        b = p.chromium.launch(args=["--no-sandbox"])
        pg = b.new_page()
        pg.add_init_script("localStorage.setItem('finwb_token','%s')" % TOKEN)
        pg.goto(BASE + "/", wait_until="domcontentloaded")
        pg.wait_for_selector(".mod-btn[data-module='overseas']", timeout=15000)
        pg.wait_for_timeout(1500)

        # 模块按钮存在
        chk("顶层「海外深研」模块按钮存在", pg.evaluate("()=>!!document.querySelector('.mod-btn[data-module=\"overseas\"]')"))

        pg.click(".mod-btn[data-module='overseas']")
        pg.wait_for_timeout(1200)
        # 三个子Tab
        chk("含 财报/期权链/SEC 三个子Tab",
            pg.evaluate("()=>['fin','options','sec'].every(s=>!!document.querySelector('.sub-btn[data-sub=\"'+s+'\"]'))"))

        # 财报：查询 TSLA
        pg.fill("#odFinCode", "TSLA")
        pg.click("#odFinBtn")
        pg.wait_for_timeout(8000)
        fin_txt = pg.locator("#odFin").inner_text()
        chk("财报区有渲染（表或降级提示）", len(fin_txt.strip()) > 0)
        chk("财报区含年报字段或降级说明", ("营收" in fin_txt) or ("暂无" in fin_txt) or ("不可达" in fin_txt) or ("[MISSING]" in fin_txt))
        chk("财报区含免责声明", "不构成投资建议" in fin_txt or "仅供参考" in fin_txt)

        # 期权链：沙箱 yfinance 不可达 → 降级
        pg.click(".sub-btn[data-sub='options']")
        pg.wait_for_timeout(800)
        pg.fill("#odOptCode", "TSLA")
        pg.click("#odOptBtn")
        pg.wait_for_timeout(3000)
        opt_txt = pg.locator("#odOpt").inner_text()
        chk("期权链区有渲染（真实或降级）", len(opt_txt.strip()) > 0)
        chk("期权链降级或出数均不崩溃", ("[MISSING]" in opt_txt) or ("不可达" in opt_txt) or ("行权价" in opt_txt))

        # SEC：降级
        pg.click(".sub-btn[data-sub='sec']")
        pg.wait_for_timeout(800)
        pg.fill("#odSecCode", "TSLA")
        pg.click("#odSecBtn")
        pg.wait_for_timeout(3000)
        sec_txt = pg.locator("#odSec").inner_text()
        chk("SEC区有渲染（真实或降级）", len(sec_txt.strip()) > 0)
        chk("SEC降级或出数均不崩溃", ("[MISSING]" in sec_txt) or ("不可达" in sec_txt) or ("类型" in sec_txt))

        # 港股财报切换
        pg.click(".sub-btn[data-sub='fin']")
        pg.wait_for_timeout(600)
        pg.select_option("#odMarket", "hk")
        pg.fill("#odFinCode", "00853")
        pg.click("#odFinBtn")
        pg.wait_for_timeout(8000)
        hk_txt = pg.locator("#odFin").inner_text()
        chk("港股财报区有渲染", len(hk_txt.strip()) > 0)

        b.close()

    print("\n=== %d passed, %d failed ===" % (8 - len(fails), len(fails)))
    if fails:
        print("FAILED:", fails); sys.exit(1)
    print("ALL PASS")

if __name__ == "__main__":
    main()
