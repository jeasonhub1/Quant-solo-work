import asyncio, os
from playwright.async_api import async_playwright
BASE=os.environ.get("BASE","http://127.0.0.1:8000"); TOKEN=os.environ.get("TOKEN","")
RES=[]
def chk(n,c,e=""):
    RES.append((n,c)); print(("  ✅ " if c else "  ❌ ")+n+((" | "+str(e)) if e else ""))
async def main():
    async with async_playwright() as p:
        b=await p.chromium.launch(args=["--no-sandbox"]); pg=await b.new_page(viewport={"width":1440,"height":1050})
        errs=[]; pg.on("pageerror",lambda e:errs.append(str(e)))
        async def on_d(d): await d.dismiss()
        pg.on("dialog",on_d)
        await pg.goto(BASE+"/login.html",wait_until="domcontentloaded")
        await pg.evaluate("t=>localStorage.setItem('finwb_token',t)",TOKEN)
        await pg.goto(BASE+"/",wait_until="domcontentloaded")
        await pg.wait_for_selector(".mod-btn[data-module='fund']",timeout=15000); await pg.wait_for_timeout(2500)
        wl=lambda i: pg.evaluate("id=>[...document.querySelectorAll('#'+id+' tr')].map(r=>r.cells[0]?.innerText.replace('\\n',' ').trim())", i)
        hl=lambda i: pg.evaluate("id=>[...document.querySelectorAll('#'+id+' tr')].map(r=>r.cells[0]?.innerText.replace('\\n',' ').trim())", i)

        # 股票区（默认首屏）
        s=await wl("wlStock"); print("  股票自选:", s)
        chk("股票自选不含 ETF/基金", all("ETF" not in x and "LOF" not in x for x in s), s)
        # 基金区
        await pg.click(".mod-btn[data-module='fund']"); await pg.wait_for_timeout(1200)
        f=await wl("wlFund"); print("  基金自选:", f)
        chk("基金自选能看到场内 ETF", any("ETF" in x for x in f), f)
        await pg.screenshot(path="ui_preview/type_split_1_watchlist.png")

        # 持仓
        await pg.click(".sub-btn[data-sub='fundhold']"); await pg.wait_for_timeout(1200)
        hf=await hl("holdingsFund"); print("  基金持仓:", hf)
        chk("基金持仓含 ETF", any("ETF" in x for x in hf), hf)
        await pg.click(".mod-btn[data-module='stock']"); await pg.wait_for_timeout(900)
        await pg.click(".sub-btn[data-sub='holdings']"); await pg.wait_for_timeout(1200)
        hs=await hl("holdingsStock"); print("  股票持仓:", hs)
        chk("股票持仓不再重复显示 ETF", all("ETF" not in x for x in hs), hs)
        await pg.screenshot(path="ui_preview/type_split_2_holdings.png")
        print("\n== JS 错误 ==", errs[:5] or "无")
        print("\n===== 汇总: %d/%d 通过 ====="%(sum(1 for _,c in RES if c),len(RES)))
        for n,c in RES:
            if not c: print("   ❌",n)
        await b.close()
asyncio.run(main())
