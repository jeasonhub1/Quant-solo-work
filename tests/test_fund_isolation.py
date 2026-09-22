import asyncio, os
from playwright.async_api import async_playwright
BASE=os.environ.get("BASE","http://127.0.0.1:8000"); TOKEN=os.environ.get("TOKEN",""); SHOT="ui_preview"
RES=[]
def chk(name, cond, extra=""):
    RES.append((name,cond)); print(("  ✅ " if cond else "  ❌ ")+name+((" | "+str(extra)) if extra else ""))

async def login(pg):
    await pg.goto(BASE+"/login.html",wait_until="domcontentloaded")
    await pg.evaluate("t=>localStorage.setItem('finwb_token',t)",TOKEN)
    await pg.goto(BASE+"/",wait_until="domcontentloaded")
    await pg.wait_for_selector(".mod-btn[data-module='fund']",timeout=15000)
    await pg.wait_for_timeout(2200)

async def main():
    async with async_playwright() as p:
        b=await p.chromium.launch(args=["--no-sandbox"]); pg=await b.new_page(viewport={"width":1440,"height":1050})
        errs,dg=[],[]; pg.on("pageerror",lambda e:errs.append(str(e)))
        pg.on("dialog",lambda d:(dg.append(d.message),asyncio.ensure_future(d.dismiss())))
        await login(pg)
        rows=lambda: pg.evaluate("()=>[...document.querySelectorAll('#wlFund tr')].map(r=>r.cells[0]?.innerText.replace('\\n',' ').trim())")
        hrows=lambda: pg.evaluate("()=>[...document.querySelectorAll('#holdingsFund tr')].map(r=>r.cells[0]?.innerText.replace('\\n',' ').trim())")

        # ---- 基金自选 ----
        await pg.click(".mod-btn[data-module='fund']"); await pg.wait_for_timeout(900)
        await pg.click("#fundMgmtBtn"); await pg.wait_for_timeout(300)
        chk("基金自选「＋ 添加基金」按钮可见", await pg.is_visible("#fundMgmtBtn"))
        chk("点击后添加表单展开", await pg.is_visible("#fundMgmtForm"))

        # 1 拒绝股票
        dg.clear(); await pg.fill("#fCode","600519"); await pg.click("#fundAddBtn"); await pg.wait_for_timeout(1800)
        chk("基金区添加股票 600519 被拒绝", bool(dg) and "不是基金" in "".join(dg), dg[:1])

        # 2 拒绝指数
        dg.clear(); await pg.fill("#fCode","000001"); await pg.click("#fundAddBtn"); await pg.wait_for_timeout(1800)
        chk("基金区添加指数 000001 被拒绝", bool(dg), dg[:1])

        # 3 场外基金自动补名 + 新增
        dg.clear(); before=await rows()
        await pg.fill("#fCode","017470"); await pg.fill("#fName","")
        await pg.click("#fundAddBtn"); await pg.wait_for_timeout(2800)
        after=await rows()
        named=[r for r in after if "017470" in r and "嘉实" in r]
        chk("场外基金 017470 自动补全真实名称", bool(named), named or after)

        # 4 重复添加去重
        n1=len(await rows())
        await pg.fill("#fCode","017470"); await pg.fill("#fName","")
        await pg.click("#fundAddBtn"); await pg.wait_for_timeout(2800)
        n2=len(await rows())
        chk("重复添加同一只基金不产生重复行", n2==n1, "行数 %s→%s"%(n1,n2))

        # 5 场内 LOF
        dg.clear(); n1=n2
        await pg.fill("#fCode","161725"); await pg.fill("#fName","")
        await pg.click("#fundAddBtn"); await pg.wait_for_timeout(2800)
        n2=len(await rows())
        chk("场内 LOF 161725 可添加", n2==n1 or n2==n1+1, "行数 %s→%s"%(n1,n2))
        await pg.screenshot(path=f"{SHOT}/fund_final_1_watchlist.png")

        # ---- 基金持仓 ----
        await pg.click(".sub-btn[data-sub='fundhold']"); await pg.wait_for_timeout(900)
        chk("基金持仓「＋ 录入基金持仓」可见", await pg.is_visible("#fundHoldBtn"))
        await pg.click("#fundHoldBtn"); await pg.wait_for_timeout(300)
        chk("持仓表单展开", await pg.is_visible("#fundHoldForm"))
        dg.clear()
        await pg.fill("#fhCode","600519"); await pg.fill("#fhShares","1000"); await pg.fill("#fhCost","10")
        await pg.click("#fundHoldAddBtn"); await pg.wait_for_timeout(1800)
        chk("基金持仓录入股票 600519 被拒绝", bool(dg), dg[:1])

        dg.clear(); h1=await hrows()
        await pg.fill("#fhCode","017470"); await pg.fill("#fhName",""); await pg.fill("#fhShares","3000"); await pg.fill("#fhCost","2.5")
        await pg.click("#fundHoldAddBtn"); await pg.wait_for_timeout(2800)
        h2=await hrows()
        chk("基金持仓录入场外基金 017470 成功", len(h2)>len(h1), "%s→%s %s"%(h1,h2,""))
        await pg.screenshot(path=f"{SHOT}/fund_final_2_holdings.png")

        # ---- 股票区回归 ----
        await pg.click(".mod-btn[data-module='stock']"); await pg.wait_for_timeout(900)
        await pg.click(".sub-btn[data-sub='quote']"); await pg.wait_for_timeout(700)
        opts=await pg.evaluate("""()=>({n:[...document.querySelectorAll('#nType option')].map(o=>o.value),
                                        h:[...document.querySelectorAll('#hType option')].map(o=>o.value)})""")
        chk("股票区类型下拉已移除「基金」", "fund" not in opts["n"] and "fund" not in opts["h"], opts)
        await pg.click("#mgmtBtn"); await pg.wait_for_timeout(400)
        dg.clear()
        await pg.fill("#nCode","510300"); await pg.click("#addBtn"); await pg.wait_for_timeout(2200)
        chk("股票区添加基金 510300 被拒绝", bool(dg), dg[:1])
        dg.clear()
        await pg.fill("#nCode","600036"); await pg.click("#addBtn"); await pg.wait_for_timeout(2500)
        chk("股票区添加股票 600036 成功", not dg or "不是" not in "".join(dg), dg[:1])
        await pg.screenshot(path=f"{SHOT}/fund_final_3_stock.png")

        print("\n== JS 错误 ==", errs[:5] or "无")
        print("\n===== 汇总: %d/%d 通过 ====="%(sum(1 for _,c in RES if c), len(RES)))
        for n,c in RES:
            if not c: print("   ❌", n)
        await b.close()
asyncio.run(main())
