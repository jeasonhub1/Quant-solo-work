import asyncio, os
from playwright.async_api import async_playwright
BASE=os.environ.get("BASE","http://127.0.0.1:8000"); TOKEN=os.environ.get("TOKEN",""); SHOT="ui_preview"
RES=[]; ACCEPT=True
def chk(n,c,e=""):
    RES.append((n,c)); print(("  ✅ " if c else "  ❌ ")+n+((" | "+str(e)) if e else ""))

async def main():
    global ACCEPT
    async with async_playwright() as p:
        b=await p.chromium.launch(args=["--no-sandbox"]); pg=await b.new_page(viewport={"width":1440,"height":1050})
        errs,dg=[],[]
        pg.on("pageerror",lambda e:errs.append(str(e)))
        async def on_dlg(d):
            dg.append((d.type,d.message))
            await (d.accept() if (d.type=="confirm" and ACCEPT) else d.dismiss())
        pg.on("dialog", on_dlg)
        await pg.goto(BASE+"/login.html",wait_until="domcontentloaded")
        await pg.evaluate("t=>localStorage.setItem('finwb_token',t)",TOKEN)
        await pg.goto(BASE+"/",wait_until="domcontentloaded")
        await pg.wait_for_selector(".mod-btn[data-module='fund']",timeout=15000); await pg.wait_for_timeout(2200)

        # A. 基金区加股票 → confirm 接受 → 应跳到股票区并预填代码
        print("\n[A] 基金区添加股票 600519 → 确认跳转")
        await pg.click(".mod-btn[data-module='fund']"); await pg.wait_for_timeout(800)
        await pg.click("#fundMgmtBtn"); await pg.wait_for_timeout(300)
        dg.clear(); ACCEPT=True
        await pg.fill("#fCode","600519"); await pg.click("#fundAddBtn"); await pg.wait_for_timeout(2200)
        st=await pg.evaluate("""()=>{
            const s=document.querySelector(".module[data-module='stock']");
            const f=document.getElementById("mgmtForm");
            return {stockActive:s.classList.contains('active'), formOpen:f&&f.style.display!=='none',
                    code:(document.getElementById("nCode")||{}).value};}""")
        chk("弹出 confirm 提示", any(t=="confirm" for t,_ in dg), [m[:40] for _,m in dg])
        chk("确认后自动切到「股票」模块", st["stockActive"], st)
        chk("展开自选表单并预填代码 600519", st["formOpen"] and st["code"]=="600519", st)
        await pg.screenshot(path=f"{SHOT}/fund_jump_1_to_stock.png")

        # B. 拒绝跳转（点取消）→ 留在基金区
        print("\n[B] 取消跳转 → 应留在基金区")
        await pg.click(".mod-btn[data-module='fund']"); await pg.wait_for_timeout(800)
        if not await pg.is_visible("#fundMgmtForm"):
            await pg.click("#fundMgmtBtn"); await pg.wait_for_timeout(300)
        dg.clear(); ACCEPT=False
        await pg.fill("#fCode","600519"); await pg.click("#fundAddBtn"); await pg.wait_for_timeout(2200)
        st2=await pg.evaluate("()=>document.querySelector('.module[data-module=\\'fund\\']').classList.contains('active')")
        chk("取消后仍停留在基金区", st2, st2)

        # C. 股票区加基金 → confirm 接受 → 跳到基金区
        print("\n[C] 股票区添加基金 510300 → 确认跳转到基金区")
        await pg.click(".mod-btn[data-module='stock']"); await pg.wait_for_timeout(800)
        await pg.click(".sub-btn[data-sub='quote']"); await pg.wait_for_timeout(500)
        if not await pg.is_visible("#mgmtForm"):
            await pg.click("#mgmtBtn"); await pg.wait_for_timeout(300)
        dg.clear(); ACCEPT=True
        await pg.fill("#nCode","510300"); await pg.click("#addBtn"); await pg.wait_for_timeout(2200)
        st3=await pg.evaluate("""()=>{
            const s=document.querySelector(".module[data-module='fund']");
            const f=document.getElementById("fundMgmtForm");
            return {fundActive:s.classList.contains('active'), formOpen:f&&f.style.display!=='none',
                    code:(document.getElementById("fCode")||{}).value};}""")
        chk("确认后自动切到「基金」模块", st3["fundActive"], st3)
        chk("展开基金表单并预填 510300", st3["formOpen"] and st3["code"]=="510300", st3)
        await pg.screenshot(path=f"{SHOT}/fund_jump_2_to_fund.png")

        print("\n== JS 错误 ==", errs[:5] or "无")
        print("\n===== 汇总: %d/%d 通过 ====="%(sum(1 for _,c in RES if c),len(RES)))
        for n,c in RES:
            if not c: print("   ❌",n)
        await b.close()
asyncio.run(main())
