import asyncio, os
from playwright.async_api import async_playwright
BASE=os.environ.get("BASE","http://127.0.0.1:8000"); TOKEN=os.environ.get("TOKEN","")
RES=[]
def chk(n,c,e=""):
    RES.append((n,c)); print(("  ✅ " if c else "  ❌ ")+n+((" | "+str(e)) if e else ""))
async def main():
    async with async_playwright() as p:
        b=await p.chromium.launch(args=["--no-sandbox"]); pg=await b.new_page(viewport={"width":1440,"height":1100})
        errs=[]; pg.on("pageerror",lambda e:errs.append(str(e)))
        async def on_d(d): await d.dismiss()
        pg.on("dialog",on_d)
        await pg.goto(BASE+"/login.html",wait_until="domcontentloaded")
        await pg.evaluate("t=>localStorage.setItem('finwb_token',t)",TOKEN)
        await pg.goto(BASE+"/",wait_until="domcontentloaded")
        await pg.wait_for_selector(".mod-btn[data-module='fund']",timeout=15000); await pg.wait_for_timeout(2500)

        # 1 基金持仓：盈亏率列 + 合计行
        print("\n[1] 基金持仓 盈亏率 / 合计行")
        await pg.click(".mod-btn[data-module='fund']"); await pg.wait_for_timeout(1000)
        await pg.click(".sub-btn[data-sub='fundhold']"); await pg.wait_for_timeout(2000)
        head=await pg.evaluate("()=>[...document.querySelectorAll('#holdingsFundFoot')].length?[...document.querySelectorAll('.subtab[data-sub=\\'fundhold\\'] thead th')].map(t=>t.innerText):[]")
        print("   表头:", head)
        chk("表头含「盈亏率」列", "盈亏率" in head, head)
        foot=await pg.evaluate("()=>{const f=document.getElementById('holdingsFundFoot');return f?f.innerText.trim():'（无）'}")
        print("   合计行:", foot.replace("\n"," | "))
        chk("合计行已渲染", "合计" in foot, foot.replace("\n"," "))
        row=await pg.evaluate("()=>{const r=document.querySelector('#holdingsFund tr');return r?[...r.cells].map(c=>c.innerText.trim()):[]}")
        print("   首行:", row)
        chk("盈亏率为百分比格式", len(row)>8 and ("%" in row[8] or row[8]=="--"), row[8] if len(row)>8 else row)
        await pg.screenshot(path="ui_preview/hold_1_fund_summary.png")

        # 2 股票持仓也应有
        print("\n[2] 股票持仓 同样新增盈亏率/合计")
        await pg.click(".mod-btn[data-module='stock']"); await pg.wait_for_timeout(900)
        await pg.click(".sub-btn[data-sub='holdings']"); await pg.wait_for_timeout(1800)
        h2=await pg.evaluate("()=>[...document.querySelectorAll('.subtab[data-sub=\\'holdings\\'] thead th')].map(t=>t.innerText)")
        chk("股票持仓表头含「盈亏率」", "盈亏率" in h2, h2)
        await pg.screenshot(path="ui_preview/hold_2_stock_summary.png")

        # 3 基金自选点名称 → 直达分析
        print("\n[3] 基金自选 点名称直达分析")
        await pg.click(".mod-btn[data-module='fund']"); await pg.wait_for_timeout(1200)
        has=await pg.evaluate("()=>!!document.querySelector('#wlFund .lk')")
        chk("基金自选名称可点击", has, has)
        first=await pg.evaluate("()=>{const e=document.querySelector('#wlFund .lk');return e?e.innerText.trim():''}")
        before=await pg.evaluate("()=>document.getElementById('faOut').innerText.trim().length")
        await pg.click("#wlFund .lk"); await pg.wait_for_timeout(3500)
        code=await pg.evaluate("()=>document.getElementById('faCode').value")
        after=await pg.evaluate("()=>document.getElementById('faOut').innerText.trim().length")
        print("   点击:", first, "→ faCode =", code, "| 分析区字数", before, "→", after)
        chk("代码已填入分析框", bool(code), code)
        chk("分析面板已出结果", after>before, "%s→%s"%(before,after))
        await pg.screenshot(path="ui_preview/hold_3_click_analyze.png", full_page=False)

        print("\n== JS 错误 ==", errs[:5] or "无")
        print("\n===== 汇总: %d/%d 通过 ====="%(sum(1 for _,c in RES if c),len(RES)))
        for n,c in RES:
            if not c: print("   ❌",n)
        await b.close()
asyncio.run(main())
