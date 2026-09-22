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
        await pg.wait_for_selector(".mod-btn[data-module='stock']",timeout=15000); await pg.wait_for_timeout(2500)

        print("\n[1] 子 Tab 存在并可切换")
        has=await pg.evaluate("()=>!!document.querySelector('.sub-btn[data-sub=\\'sequoia\\']')")
        chk("「形态选股」子 Tab 存在", has)
        await pg.click(".sub-btn[data-sub='sequoia']"); await pg.wait_for_timeout(9000)
        act=await pg.evaluate("()=>document.querySelector('.subtab[data-sub=\\'sequoia\\']').classList.contains('active')")
        chk("切换后内容区激活", act)

        print("\n[2] 元信息与命中表")
        meta=await pg.evaluate("()=>document.getElementById('sqMeta').innerText")
        print("   meta:", meta.replace("\n"," "))
        chk("显示扫描池与样本数", "扫描池" in meta and "有效样本" in meta, meta[:70])
        rows=await pg.evaluate("()=>[...document.querySelectorAll('#sqHits tr')].map(r=>[...r.cells].map(c=>c.innerText.trim()))")
        print("   命中行数:", len(rows))
        for r in rows[:6]: print("     ", r[:4])
        chk("命中表有数据行", len(rows)>0 and "命中" not in rows[0][0], rows[0][:2] if rows else "空")
        chk("涨跌幅着色(红涨绿跌)", await pg.evaluate("""()=>{
            const td=document.querySelector('#sqHits tr td:nth-child(4)');
            if(!td) return false;
            const t=td.innerText.trim(); const c=getComputedStyle(td).color;
            return t.startsWith('+') ? c.includes('217') || c.includes('211') || c.includes('200') : true;
        }"""), "")

        print("\n[3] 策略规则卡片")
        cards=await pg.evaluate("()=>document.querySelectorAll('#sqRules .sq-card').length")
        chk("6 个策略规则卡片齐全", cards==6, cards)
        txt=await pg.evaluate("()=>document.getElementById('sqRules').innerText")
        for k in ("海龟突破","均线放量突破","高而窄旗形","涨停洗盘回踩","上升趋势跌停反包","RPS 相对强度突破"):
            if k not in txt: chk("规则含「%s」"%k, False)
        chk("6 个策略中文名均出现", all(k in txt for k in ("海龟突破","均线放量突破","高而窄旗形","涨停洗盘回踩","上升趋势跌停反包","RPS 相对强度突破")))

        print("\n[4] 局限披露")
        cav=await pg.evaluate("()=>document.getElementById('sqCaveats').innerText")
        print("   caveats:", cav.replace("\n"," | ")[:180])
        chk("披露非全市场扫描", "全市场" in cav)
        chk("含投资建议免责", "不构成投资建议" in cav)
        await pg.screenshot(path="ui_preview/sequoia_1_scan.png", full_page=True)

        print("\n[5] 重新扫描按钮")
        await pg.click("#sqRefresh"); await pg.wait_for_timeout(8000)
        m2=await pg.evaluate("()=>document.getElementById('sqMeta').innerText")
        chk("刷新后仍正常出结果", "有效样本" in m2, m2[:60])
        print("\n== JS 错误 ==", errs[:5] or "无")
        print("\n===== 汇总: %d/%d 通过 ====="%(sum(1 for _,c in RES if c),len(RES)))
        for n,c in RES:
            if not c: print("   ❌",n)
        await b.close()
asyncio.run(main())
