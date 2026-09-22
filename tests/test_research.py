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
        await pg.wait_for_selector(".mod-btn[data-module='stock']",timeout=15000); await pg.wait_for_timeout(1500)

        print("\n[1] 研究引擎子 Tab 存在")
        chk("「研究引擎」子 Tab 存在", await pg.evaluate("()=>!!document.querySelector('[data-sub=\"research\"]')"))

        print("\n[2] 综合研判出结果")
        await pg.click(".sub-btn[data-sub='research']"); await pg.wait_for_timeout(15000)
        rating=await pg.evaluate("()=>document.getElementById('raRating').innerText")
        print("   rating:", rating)
        chk("综合评级已渲染", "看多" in rating or "看空" in rating or "中性" in rating or "强烈" in rating, rating[:40])
        chk("含综合得分", "综合得分" in rating)

        print("\n[3] 7 张角色卡")
        cards=await pg.evaluate("()=>document.querySelectorAll('#raRoles .sq-card').length")
        print("   角色卡数:", cards)
        chk("7 张分析师卡片齐全", cards==7, cards)

        print("\n[4] 看多/看空论据")
        cat=await pg.evaluate("()=>document.getElementById('raCatalysts').innerText")
        risk=await pg.evaluate("()=>document.getElementById('raRisks').innerText")
        chk("催化剂/风险区有内容", bool(cat) and bool(risk), (cat[:30], risk[:30]))

        print("\n[5] 缺数据标注与免责")
        thesis=await pg.evaluate("()=>document.getElementById('raThesis').innerText")
        chk("标注缺数据源(解禁)", "解禁" in thesis or "缺数据" in thesis, thesis[:50])
        chk("含投资建议免责", "不构成投资建议" in thesis or await pg.evaluate("()=>document.querySelector('[data-sub=\"research\"]').innerText.includes('不构成投资建议')"))
        await pg.screenshot(path="ui_preview/research.png", full_page=True)

        print("\n== JS 错误 ==", errs[:5] or "无")
        print("\n===== 汇总: %d/%d 通过 ====="%(sum(1 for _,c in RES if c),len(RES)))
        for n,c in RES:
            if not c: print("   ❌",n)
        await b.close()
asyncio.run(main())
