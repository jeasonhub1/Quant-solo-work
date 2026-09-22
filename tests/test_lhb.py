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

        print("\n[1] 龙虎榜子 Tab 存在")
        has=await pg.evaluate("()=>!!document.querySelector('.sub-btn[data-sub=\\'longhubang\\']')")
        chk("「龙虎榜」子 Tab 存在", has)
        await pg.click(".sub-btn[data-sub='longhubang']"); await pg.wait_for_timeout(9000)

        print("\n[2] 上榜个股表有真实数据行")
        rows=await pg.evaluate("()=>[...document.querySelectorAll('#lhbRows tr')].map(r=>[...r.cells].map(c=>c.innerText.trim()))")
        # 第一行可能是 th? 用 tbody 行数
        body_rows=await pg.evaluate("()=>document.querySelectorAll('#lhbRows tr').length")
        chk("上榜个股表渲染出行", body_rows>0, body_rows)
        # 校验首行含代码+名称+涨跌幅
        first=await pg.evaluate("()=>{const t=document.querySelector('#lhbRows tr');return t?t.innerText.replace(/\\n/g,' '):''}")
        print("   首行:", first[:80])
        chk("首行含代码与名称", bool(first) and len(first)>6)

        print("\n[3] 营业部榜渲染")
        yyb=await pg.evaluate("()=>document.querySelectorAll('#lhbYyb tr').length")
        chk("营业部榜有行", yyb>0, yyb)

        print("\n[4] 元信息含日期与家数")
        meta=await pg.evaluate("()=>document.getElementById('lhbMeta').innerText")
        print("   meta:", meta)
        chk("元信息含「上榜」与家数", "上榜" in meta and "家" in meta, meta[:50])

        print("\n[5] 风险提示/免责")
        warn=await pg.evaluate("()=>document.getElementById('lhbWarn').innerText")
        panel=await pg.evaluate("()=>document.getElementById('lhbRows').closest('.panel').innerText")
        chk("含投资建议免责", "不构成投资建议" in (warn+panel))
        await pg.screenshot(path="ui_preview/lhb.png", full_page=True)

        print("\n== JS 错误 ==", errs[:5] or "无")
        print("\n===== 汇总: %d/%d 通过 ====="%(sum(1 for _,c in RES if c),len(RES)))
        for n,c in RES:
            if not c: print("   ❌",n)
        await b.close()
asyncio.run(main())
