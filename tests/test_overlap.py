import asyncio, os
from playwright.async_api import async_playwright
BASE=os.environ.get("BASE","http://127.0.0.1:8000"); TOKEN=os.environ.get("TOKEN","")
RES=[]
def chk(n,c,e=""):
    RES.append((n,c)); print(("  ✅ " if c else "  ❌ ")+n+((" | "+str(e)) if e else ""))
async def main():
    async with async_playwright() as p:
        b=await p.chromium.launch(args=["--no-sandbox"]); pg=await b.new_page(viewport={"width":1440,"height":1150})
        errs=[]; pg.on("pageerror",lambda e:errs.append(str(e)))
        async def on_d(d): await d.dismiss()
        pg.on("dialog",on_d)
        await pg.goto(BASE+"/login.html",wait_until="domcontentloaded")
        await pg.evaluate("t=>localStorage.setItem('finwb_token',t)",TOKEN)
        await pg.goto(BASE+"/",wait_until="domcontentloaded")
        await pg.wait_for_selector(".mod-btn[data-module='fund']",timeout=15000); await pg.wait_for_timeout(2500)
        await pg.click(".mod-btn[data-module='fund']"); await pg.wait_for_timeout(1000)
        await pg.click(".sub-btn[data-sub='fundhold']"); await pg.wait_for_timeout(6000)
        txt=await pg.evaluate("()=>document.getElementById('overlapOut').innerText")
        print("--- 检测结果 ---"); print(txt[:600]); print("---------------")
        chk("自动触发检测并输出结果", "样本" in txt or "ρ" in txt or "重叠" in txt or "分散" in txt, txt[:80].replace("\n"," "))
        chk("展示基金对与相关系数", "×" in txt, "")
        chk("合计行含 3 只", "3 只" in (await pg.evaluate("()=>document.getElementById('holdingsFundFoot').innerText")), "")
        await pg.screenshot(path="ui_preview/overlap_1_detect.png", full_page=False)
        print("\n== JS 错误 ==", errs[:5] or "无")
        print("\n===== 汇总: %d/%d 通过 ====="%(sum(1 for _,c in RES if c),len(RES)))
        for n,c in RES:
            if not c: print("   ❌",n)
        await b.close()
asyncio.run(main())
