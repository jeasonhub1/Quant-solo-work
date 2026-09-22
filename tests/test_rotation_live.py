"""验证行业轮动仪表盘已从静态快照改为动态实时数据源。"""
import sys, os
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))) + "/backend")
from playwright.sync_api import sync_playwright

BASE = "http://127.0.0.1:8000"
TOKEN = os.environ.get("TOKEN", "")

def main():
    fails = []
    def chk(n, ok):
        print(("PASS " if ok else "FAIL ") + n)
        if not ok: fails.append(n)

    with sync_playwright() as p:
        b = p.chromium.launch(args=["--no-sandbox"])
        pg = b.new_page()
        pg.add_init_script("localStorage.setItem('finwb_token','%s')" % TOKEN)
        pg.goto(BASE + "/", wait_until="domcontentloaded")
        pg.wait_for_selector(".mod-btn[data-module='me']", timeout=15000)
        pg.wait_for_timeout(1200)
        pg.click(".mod-btn[data-module='me']")          # 我的工作台
        pg.wait_for_timeout(1500)
        pg.click(".sub-btn[data-sub='dashboard']")        # 总览
        pg.wait_for_timeout(6000)                         # 等 loadDashboard->loadDaily 渲染 iframe

        # 1) iframe src 已指向动态路由
        src = pg.evaluate("""()=>{
          const f=document.querySelector('#dbDaily iframe');
          return f? f.getAttribute('src') : null;
        }""")
        chk("仪表盘 iframe 指向 /dash/rotation（非静态快照）", src == "/dash/rotation")

        # 2) iframe 实际加载了当日数据（2026-09-10）
        try:
            frame = pg.frame_locator("#dbDaily iframe").locator("body")
            txt = frame.inner_text(timeout=15000)
            chk("仪表盘内容含当日数据日 2026-09-10", "2026-09-10" in txt)
            chk("仪表盘渲染了行业/资金流向内容", ("行业" in txt) or ("净流入" in txt) or ("轮动" in txt))
        except Exception as e:
            chk("仪表盘 iframe 可加载当日内容（%s）" % e, False)

        b.close()

    print("\n=== %d passed, %d failed ===" % (3 - len(fails), len(fails)))
    if fails:
        print("FAILED:", fails); sys.exit(1)
    print("ALL PASS")

if __name__ == "__main__":
    main()
