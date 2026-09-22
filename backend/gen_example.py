import json, urllib.request, os

B = "http://localhost:8000"

def get(path):
    with urllib.request.urlopen(B + path, timeout=15) as r:
        return json.load(r)

kl = get("/api/kline?code=512480")
quote = get("/api/quote?code=512480")
advice = get("/api/advice?code=512480")
screen = get("/api/ma_screen?scope=etfs&codes=510300,512480,159915")

dates = [k["date"] for k in kl]
candle = [[k["open"], k["close"], k["low"], k["high"]] for k in kl]
ma5 = [k["ma5"] for k in kl]
ma10 = [k["ma10"] for k in kl]
ma20 = [k["ma20"] for k in kl]
vol = [k.get("vol") or 0 for k in kl]

here = os.path.dirname(os.path.abspath(__file__))
with open(os.path.join(here, "..", "frontend", "echarts.min.js"), "r", encoding="utf-8") as f:
    ec = f.read()

DATA = json.dumps({
    "dates": dates, "candle": candle, "ma5": ma5, "ma10": ma10, "ma20": ma20, "vol": vol,
    "quote": quote, "advice": advice, "screen": screen,
})

html = """<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>ETF均线筛选例子 · 半导体ETF(512480)</title>
<script>__ECHARTS__</script>
<style>
*{box-sizing:border-box;margin:0;padding:0}
body{font-family:-apple-system,"PingFang SC","Microsoft YaHei",sans-serif;background:#0f1419;color:#e6e6e6;padding:20px}
.wrap{max-width:1080px;margin:0 auto}
h1{font-size:22px;margin-bottom:4px}
.sub{color:#8b98a5;font-size:13px;margin-bottom:16px}
.cards{display:flex;gap:10px;flex-wrap:wrap;margin-bottom:16px}
.card{flex:1;min-width:150px;background:#1a2230;border:1px solid #2a3340;border-radius:10px;padding:12px 14px}
.card .k{font-size:12px;color:#8b98a5}
.card .v{font-size:20px;font-weight:700;margin-top:4px}
.up{color:#ff5b5b}.down{color:#26c281}
#chart{width:100%;height:460px;background:#fff;border-radius:12px}
.note{background:#1a2230;border:1px solid #2a3340;border-radius:10px;padding:16px;margin-top:16px;line-height:1.7;font-size:14px}
.note b{color:#ffd479}
.note .tag{display:inline-block;background:#2a3340;border-radius:4px;padding:1px 7px;margin:0 2px;font-size:12px}
table{width:100%;border-collapse:collapse;margin-top:10px;font-size:13px}
th,td{border:1px solid #2a3340;padding:7px 9px;text-align:center}
th{background:#222b38;color:#8b98a5}
.warn{color:#ffb84d;font-size:12px;margin-top:10px}
</style></head>
<body><div class="wrap">
<h1>ETF 均线筛选实战例子 · 半导体ETF(512480)</h1>
<div class="sub" id="sub"></div>
<div class="cards" id="cards"></div>
<div id="chart"></div>
<div class="note" id="note"></div>
</div>
<script>
const D = __DATA__;
document.getElementById('sub').textContent =
  '数据日期 ' + D.dates[D.dates.length-1] + ' · 来源:腾讯/新浪行情(实时) · 本例仅供方法演示';

const q = D.quote, a = D.advice;
const cls = v => v>=0 ? 'up':'down';
const fmt = v => v==null?'—':Number(v).toFixed(3);
const fmtVol = v => { if(v==null) return '—'; v=Number(v); if(v>=1e8) return (v/1e8).toFixed(2)+'亿手'; if(v>=1e4) return (v/1e4).toFixed(2)+'万手'; return v+'手'; };
const fmtTurn = v => v==null?'—':Number(v).toFixed(2)+'%';
document.getElementById('cards').innerHTML = `
  <div class="card"><div class="k">现价</div><div class="v ${cls(q.pct)}">${fmt(q.price)}</div></div>
  <div class="card"><div class="k">当日涨跌幅</div><div class="v ${cls(q.pct)}">${q.pct>=0?'+':''}${q.pct}%</div></div>
  <div class="card"><div class="k">MA5</div><div class="v">${fmt(a.ma5)}</div></div>
  <div class="card"><div class="k">MA10</div><div class="v">${fmt(a.ma10)}</div></div>
  <div class="card"><div class="k">MA20</div><div class="v">${fmt(a.ma20)}</div></div>
  <div class="card"><div class="k">成交量</div><div class="v">${fmtVol(q.volume)}</div></div>
  <div class="card"><div class="k">换手率</div><div class="v">${fmtTurn(q.turnover)}</div></div>
  <div class="card"><div class="k">参考倾向</div><div class="v" style="color:#ffd479">${a.bias}</div></div>
`;

const chart = echarts.init(document.getElementById('chart'));
const option = {
  backgroundColor:'#fff',
  title:{text:'半导体ETF(512480) 日K + MA5/MA10/MA20', left:12, top:8, textStyle:{fontSize:14}},
  tooltip:{trigger:'axis', axisPointer:{type:'cross'}},
  legend:{data:['K线','MA5','MA10','MA20','成交量'], top:8, right:12},
  grid:[{left:50,right:20,top:50,height:'62%'},{left:50,right:20,top:'74%',height:'16%'}],
  xAxis:[{type:'category',data:D.dates,boundaryGap:true,axisLabel:{show:false},scale:true},
         {type:'category',data:D.dates,boundaryGap:true,axisLabel:{fontSize:10},scale:true}],
  yAxis:[{scale:true,splitArea:{show:true}},
         {scale:true,splitLine:{show:false},axisLabel:{formatter:v=>v>=1e4?(v/1e4).toFixed(0)+'万':v}}],
  dataZoom:[{type:'inside',xAxisIndex:[0,1],start:60,end:100},
            {type:'slider',xAxisIndex:[0,1],start:60,end:100,bottom:18,height:18}],
  series:[
    {name:'K线', type:'candlestick', data:D.candle, xAxisIndex:0, yAxisIndex:0,
     itemStyle:{color:'#ff5b5b', color0:'#26c281', borderColor:'#ff5b5b', borderColor0:'#26c281'}},
    {name:'MA5', type:'line', data:D.ma5, smooth:true, symbol:'none', xAxisIndex:0, yAxisIndex:0, lineStyle:{width:1.4, color:'#ff8c00'}},
    {name:'MA10', type:'line', data:D.ma10, smooth:true, symbol:'none', xAxisIndex:0, yAxisIndex:0, lineStyle:{width:1.4, color:'#1e90ff'}},
    {name:'MA20', type:'line', data:D.ma20, smooth:true, symbol:'none', xAxisIndex:0, yAxisIndex:0, lineStyle:{width:1.2, color:'#888', type:'dashed'}},
    {name:'成交量', type:'bar', data:D.vol.map((v,i)=>({value:v, itemStyle:{color:D.candle[i][1]>=D.candle[i][0]?'#ff5b5b':'#26c281'}})), xAxisIndex:1, yAxisIndex:1}
  ]
};
chart.setOption(option);
window.addEventListener('resize', ()=>chart.resize());

let rows = D.screen.map(x=>{
  const s = x.signals.join('、') || '—';
  return `<tr><td>${x.name}(${x.code})</td><td>${fmt(x.price)}</td>
    <td>${fmt(x.ma5)}</td><td>${fmt(x.ma10)}</td><td>${fmt(x.ma20)}</td>
    <td>${fmtVol(x.volume)}</td><td>${fmtTurn(x.turnover)}</td>
    <td style="font-size:12px">${s}</td></tr>`;
}).join('');

document.getElementById('note').innerHTML = `
<b>📌 这个例子在讲什么</b><br>
半导体ETF 今天 <span class="tag">-${Math.abs(q.pct)}%</span> 大跌,现价 <b>${fmt(q.price)}</b> 已经<span class="tag">跌破MA5</span><span class="tag">跌破MA10</span>;
但 MA5(${fmt(a.ma5)}) &gt; MA10(${fmt(a.ma10)}) &gt; MA20(${fmt(a.ma20)}),系统仍标记 <span class="tag">多头排列</span>。当日<b>成交量 ${fmtVol(q.volume)}、换手率 ${fmtTurn(q.turnover)}</b>,说明下杀伴随明显放量。<br><br>
<b>⚠️ 关键矛盾(为什么"偏多"但当天跌这么狠)</b><br>
均线筛选要把<span class="tag">周期</span>分开看:<b>MA5/MA10 是短中期</b>,反映近一两周成本;今天这根大阴线把价格砸穿了短线均线,是<b>短期破位信号</b>;
而 <b>MA20 更长</b>,中长期趋势还没被破坏,所以整体排列仍是多头。规则引擎给出的"偏多"是对<b>中期趋势</b>的判断,不等于"今天该买"。<b>放量下跌</b>配合高换手率,往往意味着短线抛压集中、情绪恐慌,需警惕进一步调整。<br><br>
<b>🔧 在本工作台怎么用</b><br>
1) 顶部<span class="tag">标的切换器</span>选 ETF,输入 <b>512480</b> → 看 K线叠加的三条均线,下方副图就是<b>每日成交量</b>;<br>
2) 右侧<span class="tag">均线筛选面板</span>勾选条件,例如勾「站上MA5」会筛掉当前半导体ETF(它已跌破),勾「多头排列」会保留它;还可勾「高换手率(&gt;5%)」按活跃度筛;<br>
3) 想找"短期已回调但中期仍强"的标的,就勾 <span class="tag">多头排列</span> + <span class="tag">跌破MA5</span> 组合过滤。<br><br>
<table>
<tr><th>ETF对照</th><th>现价</th><th>MA5</th><th>MA10</th><th>MA20</th><th>成交量</th><th>换手率</th><th>信号</th></tr>
${rows}
</table>
<div class="warn">※ 均线筛选是<b>量化描述工具</b>,不是买卖指令。金叉/死叉、站上/跌破、多头/空头排列、成交量/换手率都只是对历史价格的统计,任何结论仅供方法演示,不构成投资建议,亦非收益承诺。</div>
`;
</script></body></html>"""

out = os.path.join(here, "..", "frontend", "etf_example.html")
html = html.replace("__ECHARTS__", ec).replace("__DATA__", DATA)
with open(out, "w", encoding="utf-8") as f:
    f.write(html)
print("written:", out, "size:", len(html))
