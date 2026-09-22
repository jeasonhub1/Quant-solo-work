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
        await pg.wait_for_selector(".sub-btn[data-sub='quant']",timeout=8000)
        await pg.click(".sub-btn[data-sub='quant']"); await pg.wait_for_timeout(1500)

        print("\n[1] 回测面板参数控件存在")
        for cid in ("btCode","btStrategy","btComm","btSlip","btSize","btSizeVal","btBtn"):
            chk(f"控件 #{cid} 存在", await pg.evaluate(f"()=>!!document.getElementById('{cid}')"))

        print("\n[2] 运行回测（真实成本引擎）")
        await pg.fill("#btCode","600519")
        await pg.select_option("#btStrategy","dual_ma")
        await pg.click("#btBtn"); await pg.wait_for_timeout(20000)
        box=await pg.evaluate("()=>document.getElementById('backtest').innerText")
        chk("回测区有输出", "策略累计" in box or "暂无" in box or "不可达" in box, box[:80])
        chk("显示绩效指标表", "策略累计" in box and "买入持有" in box, box[:60])
        chk("含 T+1 说明", "T+1" in box)
        has_curve=await pg.evaluate("()=>!!document.getElementById('btCurve')")
        chk("权益曲线容器渲染", has_curve)
        if has_curve:
            canvas=await pg.evaluate("()=>document.querySelector('#btCurve canvas')?true:false")
            chk("ECharts 画布已绘制", canvas)
        # 免责/参数（面板级 foot-note 在 #backtest 之外）
        panel_txt=await pg.evaluate("()=>{const p=document.getElementById('backtest').closest('.panel');return p?p.innerText:''}")
        chk("含投资建议免责", "不构成投资建议" in panel_txt or "不代表未来" in panel_txt, panel_txt[:40])
        await pg.screenshot(path="ui_preview/backtest_c.png", full_page=True)

        print("\n[3] 切换策略 ma_volume 不崩")
        await pg.select_option("#btStrategy","ma_volume")
        await pg.click("#btBtn"); await pg.wait_for_timeout(20000)
        box2=await pg.evaluate("()=>document.getElementById('backtest').innerText")
        chk("ma_volume 出结果(指标或降级)", "策略累计" in box2 or "不可达" in box2 or "暂无" in box2)

        print("\n== JS 错误 ==", errs[:5] or "无")
        print("\n===== 汇总: %d/%d 通过 ====="%(sum(1 for _,c in RES if c),len(RES)))
        for n,c in RES:
            if not c: print("   ❌",n)
        await b.close()
asyncio.run(main())
