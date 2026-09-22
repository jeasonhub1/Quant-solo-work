import asyncio, os
from playwright.async_api import async_playwright
BASE=os.environ.get("BASE"); TOKEN=os.environ.get("TOKEN","")
RES=[]
def chk(n,c,e=""):
    RES.append((n,c)); print(("  ✅ " if c else "  ❌ ")+n+((" | "+str(e)) if e else ""))
async def main():
    async with async_playwright() as p:
        b=await p.chromium.launch(args=["--no-sandbox"]); pg=await b.new_page(viewport={"width":1440,"height":1100})
        errs=[]; pg.on("pageerror",lambda e:errs.append(str(e)))
        async def on_d(d): await (d.accept() if d.type=="confirm" else d.dismiss())
        pg.on("dialog",on_d)
        await pg.goto(BASE+"/login.html",wait_until="domcontentloaded")
        await pg.evaluate("t=>localStorage.setItem('finwb_token',t)",TOKEN)
        await pg.goto(BASE+"/",wait_until="domcontentloaded")
        await pg.wait_for_selector(".mod-btn[data-module='fund']",timeout=40000); await pg.wait_for_timeout(4000)
        await pg.click(".mod-btn[data-module='fund']"); await pg.wait_for_timeout(1500)
        chk("公网：基金自选可见 ETF", "ETF" in (await pg.evaluate("()=>document.getElementById('wlFund').innerText")), "")
        chk("公网：基金自选名称可点击", await pg.evaluate("()=>!!document.querySelector('#wlFund .lk')"))
        await pg.click(".sub-btn[data-sub='fundhold']"); await pg.wait_for_timeout(6000)
        foot=await pg.evaluate("()=>document.getElementById('holdingsFundFoot').innerText.replace('\\n',' ')")
        chk("公网：持仓合计行已渲染", "合计" in foot, foot)
        ov=await pg.evaluate("()=>document.getElementById('overlapOut').innerText")
        chk("公网：重叠检测已出结果", ("样本" in ov) or ("只" in ov and "至少" in ov), ov[:60].replace("\n"," "))
        await pg.screenshot(path="ui_preview/pub_fund_final.png")
        print("\n== JS 错误 ==", errs[:5] or "无")
        print("\n===== 汇总: %d/%d 通过 ====="%(sum(1 for _,c in RES if c),len(RES)))
        for n,c in RES:
            if not c: print("   ❌",n)
        await b.close()
asyncio.run(main())
