# -*- coding: utf-8 -*-
"""每日「持仓体检」单页 HTML 模板。

设计要点：
  * 占位符用 @@TOKEN@@ + str.replace，避免 % 格式化把 CSS 里的百分号吃掉（历史踩坑）。
  * 图表全部由内联 SVG + 原生 JS 绘制，不引任何 CDN —— 公网环境不会因外链失败而空白。
  * 严格「涨红跌绿」：上涨/浮盈=红(#f6465d)，下跌/浮亏=绿(#13c08a)；
    判断徽章沿用同一语义：红=保留/加仓，绿=减仓。
"""
from __future__ import annotations

import json

TPL = r"""<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>持仓体检 · @@DATE@@</title>
<link rel="icon" href="/favicon.ico">
<style>
:root{--bg:#0b0e14;--panel:#121826;--panel2:#171e30;--line:#242c3d;--line2:#1b2231;
      --tx:#e6ecf5;--tx2:#c3cddc;--sub:#8797ad;--up:#f6465d;--down:#13c08a;
      --link:#5aa9ff;--accent:#2f6fed;--warn:#f0b429}
*{box-sizing:border-box}
html{scroll-behavior:smooth}
body{margin:0;color:var(--tx);background:#0b0e14;
     background-image:radial-gradient(900px 420px at 10% -8%,rgba(47,111,237,.15),transparent 60%),
                      radial-gradient(700px 380px at 92% 0%,rgba(19,192,138,.08),transparent 62%);
     background-attachment:fixed;
     font:15px/1.72 -apple-system,BlinkMacSystemFont,"PingFang SC","Microsoft YaHei",sans-serif}
a{color:var(--link);text-decoration:none}
a:hover{text-decoration:underline}
.wrap{max-width:1180px;margin:0 auto;padding:20px 16px 60px}
.up{color:var(--up);font-weight:600}
.down{color:var(--down);font-weight:600}
.mut{color:var(--sub)}
.num{font-variant-numeric:tabular-nums}
.hd{background:linear-gradient(180deg,rgba(23,30,48,.92),rgba(18,24,38,.92));
    border:1px solid var(--line);border-radius:14px;padding:16px 20px 14px;margin-bottom:14px}
.hd h1{font-size:21px;margin:0 0 5px;letter-spacing:.5px}
.hd h1 .dot{display:inline-block;width:8px;height:8px;border-radius:50%;background:var(--up);
    margin-right:9px;vertical-align:middle;box-shadow:0 0 0 4px rgba(246,70,93,.18)}
.hd .sub{color:var(--sub);font-size:12.6px;line-height:1.7}
.chips{margin-top:9px;display:flex;flex-wrap:wrap;gap:6px}
.chip{background:#1b2333;border:1px solid var(--line);color:var(--tx2);
      border-radius:999px;padding:3px 11px;font-size:12px}
.cards{display:grid;grid-template-columns:repeat(5,minmax(0,1fr));gap:10px;margin:0 0 16px}
.kpi{background:linear-gradient(180deg,var(--panel2),var(--panel));
     border:1px solid var(--line);border-radius:12px;padding:11px 14px 12px}
.kpi .k{font-size:11.5px;color:var(--sub);letter-spacing:.4px;white-space:nowrap;
        overflow:hidden;text-overflow:ellipsis}
.kpi .v{font-size:20px;font-weight:700;margin-top:5px;font-variant-numeric:tabular-nums;
        letter-spacing:.3px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.kpi .s{font-size:11.5px;color:var(--sub);margin-top:3px;white-space:nowrap;
        overflow:hidden;text-overflow:ellipsis}
@media(max-width:900px){.cards{grid-template-columns:repeat(2,minmax(0,1fr))}}
.sec{background:var(--panel);border:1px solid var(--line);border-radius:14px;
     padding:14px 18px 16px;margin-bottom:14px}
.sec>h2{font-size:15.5px;margin:0 0 4px;color:#fff;padding-left:10px;
    border-left:3px solid var(--accent);border-radius:0 6px 6px 0;
    background:linear-gradient(90deg,rgba(47,111,237,.13),transparent 68%)}
.sec>h2 .en{font-size:11px;color:var(--sub);font-weight:400;margin-left:8px;letter-spacing:.6px}
.sec .hint{color:var(--sub);font-size:12.4px;margin:6px 0 12px;line-height:1.7}
table{width:100%;border-collapse:collapse;font-size:13.2px}
th{background:#1a2233;color:#cfd9e8;font-weight:600;text-align:right;
   padding:8px 10px;border-bottom:1px solid var(--line);white-space:nowrap;font-size:12.4px}
th:first-child,td:first-child{text-align:left}
td{padding:8px 10px;border-bottom:1px solid var(--line2);color:var(--tx2);text-align:right;
   white-space:nowrap}
tbody tr:nth-child(even) td{background:#151c2b}
tbody tr:hover td{background:#1b2436}
.tblwrap{overflow:auto;border:1px solid var(--line);border-radius:10px}
.badge{display:inline-block;padding:2px 9px;border-radius:999px;font-size:12px;
       border:1px solid transparent;white-space:nowrap}
.b-down{background:rgba(19,192,138,.14);color:#4fd6a8;border-color:rgba(19,192,138,.34)}
.b-warn{background:rgba(240,180,41,.13);color:#f5c856;border-color:rgba(240,180,41,.32)}
.b-mid{background:rgba(122,142,175,.14);color:#a9b8cd;border-color:rgba(122,142,175,.3)}
.b-up{background:rgba(246,70,93,.14);color:#ff8494;border-color:rgba(246,70,93,.34)}
.b-gray{background:#1b2333;color:var(--sub);border-color:var(--line)}
.grid2{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:12px}
.grid3{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:12px}
@media(max-width:900px){.grid2,.grid3{grid-template-columns:minmax(0,1fr)}}
.chart{background:#101724;border:1px solid var(--line);border-radius:10px;padding:10px 8px 6px}
.chart .ct{font-size:12.4px;color:#cfd9e8;padding:0 6px 6px;letter-spacing:.3px}
.chart .ct span{color:var(--sub);font-size:11.4px;margin-left:6px}
svg{display:block;width:100%;height:auto}
.hold{background:var(--panel2);border:1px solid var(--line);border-radius:12px;
      padding:13px 15px;margin-bottom:12px}
.hold .hh{display:flex;align-items:center;gap:9px;flex-wrap:wrap}
.hold .nm{font-weight:700;font-size:15.5px;color:#fff}
.hold .cd{color:var(--sub);font-size:12px;font-family:ui-monospace,Menlo,monospace}
.hold .px{margin-left:auto;font-size:15px;font-weight:700;font-variant-numeric:tabular-nums}
.hold .meta{margin-top:8px;display:flex;flex-wrap:wrap;gap:6px 16px;font-size:12.4px;color:var(--sub)}
.dims{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:9px;margin-top:11px}
@media(max-width:820px){.dims{grid-template-columns:repeat(2,minmax(0,1fr))}}
.dim{background:#141b29;border:1px solid var(--line);border-radius:9px;padding:9px 11px}
.dim .dn{font-size:11.6px;color:var(--sub);display:flex;justify-content:space-between}
.dim .ds{font-size:17px;font-weight:700;margin-top:3px;font-variant-numeric:tabular-nums}
.dim .db{height:4px;border-radius:3px;background:#222b3d;margin-top:6px;overflow:hidden}
.dim .db i{display:block;height:100%;border-radius:3px}
.dim .dx{font-size:11.4px;color:var(--sub);margin-top:6px;line-height:1.6}
.sigs{margin-top:10px;display:flex;flex-wrap:wrap;gap:6px}
.sig{background:rgba(240,180,41,.1);border:1px solid rgba(240,180,41,.28);color:#f5c856;
     border-radius:8px;padding:3px 9px;font-size:12px}
.sig.none{background:rgba(19,192,138,.09);border-color:rgba(19,192,138,.24);color:#4fd6a8}
.concl{margin-top:10px;background:#141b29;border-left:3px solid var(--accent);
       border-radius:0 8px 8px 0;padding:9px 13px;font-size:13.4px;color:var(--tx2);line-height:1.75}
.concl b{color:#fff}
.pene{margin-top:9px;font-size:12.2px;color:var(--sub);line-height:1.7}
.pene .rc{display:inline-block;background:#1b2333;border:1px solid var(--line);
          border-radius:6px;padding:1px 7px;margin:2px 4px 2px 0;color:var(--tx2)}
.ft{color:var(--sub);font-size:12.2px;line-height:1.8;padding:4px 2px}
.ft b{color:var(--tx2)}
ul.rules{margin:8px 0 0;padding-left:20px;color:var(--tx2);font-size:13px;line-height:1.8}
ul.rules li{margin-bottom:5px}
.srcbar{margin-top:11px;padding:8px 12px;border-radius:10px;font-size:12.6px;line-height:1.75;
        border:1px solid var(--line);background:#141b29;color:var(--tx2)}
.srcbar b{color:#fff}
.srcbar.holdings{border-color:rgba(19,192,138,.3);background:rgba(19,192,138,.07)}
.srcbar.watchlist{border-color:rgba(240,180,41,.28);background:rgba(240,180,41,.07)}
.srcbar.sample{border-color:rgba(47,111,237,.28);background:rgba(47,111,237,.07)}
.srcbar .who{display:inline-block;background:#1b2333;border:1px solid var(--line);
             border-radius:999px;padding:1px 9px;margin-right:7px;color:#fff;font-size:12px}
.dis{margin-top:10px;padding:11px 14px;background:rgba(240,180,41,.07);
     border:1px solid rgba(240,180,41,.22);border-radius:10px;color:#e8d5a3;font-size:12.6px}
</style></head><body><div class="wrap">

<div class="hd">
  <h1><span class="dot"></span>每日持仓体检</h1>
  <div class="sub">数据截至 @@ASOF@@ · 生成于 @@NOW@@ · 共 @@N@@ 只标的 · 基准 沪深300</div>
  <div class="chips">
    <span class="chip">估值 · 基本面 · 资金 · 技术 四维打分</span>
    <span class="chip">组合集中度 / 相关性 / 回撤风险</span>
    <span class="chip">涨红跌绿</span>
    <span class="chip"><a href="/daily">A股日报</a></span>
    <span class="chip"><a href="/overseas">海外板块</a></span>
    <span class="chip"><a href="/">工作台</a></span>
  </div>
  @@SRC@@
</div>

@@CARDS@@

<div class="sec">
  <h2>一、体检总览<span class="en">OVERVIEW</span></h2>
  <div class="hint">评分为模型输出（0-100），越高代表当前四维状态越健康；「判断」由分数与硬信号共同决定。涨跌幅与浮动盈亏按 A 股习惯着色：<span class="up">涨/盈=红</span> · <span class="down">跌/亏=绿</span>。</div>
  @@OVERVIEW@@
</div>

<div class="sec">
  <h2>二、持仓横向对比<span class="en">COMPARISON</span></h2>
  <div class="hint">雷达图为四维得分相对满分的占比（估值/20、基本面/25、资金/25、技术/30）；走势图以 60 个交易日前为 100 归一化。</div>
  <div class="grid2" style="margin-bottom:12px">
    <div class="chart"><div class="ct">四维能力雷达<span>越靠外越健康</span></div><div id="c_radar"></div></div>
    <div class="chart"><div class="ct">综合评分对比<span>绿=偏弱 红=健康</span></div><div id="c_score"></div></div>
  </div>
  <div class="chart"><div class="ct">近 60 个交易日归一化走势<span>起点=100</span></div><div id="c_line"></div></div>
</div>

<div class="sec">
  <h2>三、逐只体检<span class="en">HOLDING BY HOLDING</span></h2>
  <div class="hint">每只标的给出估值贵贱、基本面质量、主力资金动向、技术位置四项证据，以及触发的硬信号与结论。</div>
  @@HOLDS@@
</div>

<div class="sec">
  <h2>四、组合结构<span class="en">PORTFOLIO STRUCTURE</span></h2>
  <div class="hint">从权重、赛道标签、两两相关性三个角度衡量组合是否「看似分散、实则集中」。</div>
  <div class="grid3" style="margin-bottom:12px">
    <div class="chart"><div class="ct">仓位权重<span>按市值</span></div><div id="c_donut"></div></div>
    <div class="chart"><div class="ct">赛道标签分布<span>按市值占比</span></div><div id="c_ind"></div></div>
    <div class="chart"><div class="ct">相关性热力图<span>近60日日收益</span></div><div id="c_heat"></div></div>
  </div>
  @@PORTSTRUCT@@
</div>

<div class="sec">
  <h2>五、加减仓优先级<span class="en">ACTION PRIORITY</span></h2>
  <div class="hint">优先级 = 该砍程度(70%) + 仓位影响(30%) + 硬信号与评级修正。排在最前的应优先处理。</div>
  @@ACTIONS@@
</div>

<div class="sec">
  <h2>六、组合风险与综合建议<span class="en">RISK &amp; CONCLUSION</span></h2>
  @@ADVICE@@
</div>

<div class="sec">
  <h2>七、评分规则（透明披露）<span class="en">METHODOLOGY</span></h2>
  <ul class="rules">@@RULES@@</ul>
  <div class="ft">@@FOOT@@</div>
  <div class="dis">@@DISCLAIMER@@</div>
</div>

</div>
<script>
/* 自动读取登录态：若 URL 没带 token，但本机已登录工作台（token 存在 localStorage），
   自动带上 token 重载一次，从而读取该账号的真实持仓，无需手工拼链接。
   仅在本域 localStorage 内读取，不向任何第三方发送。 */
(function(){
  try{
    var q=new URLSearchParams(location.search);
    if(q.get("token")||q.get("guest")==="1")return;
    var t=localStorage.getItem("finwb_token")||"";
    if(!t)return;
    var u=location.pathname+"?token="+encodeURIComponent(t);
    if(q.get("codes"))u+="&codes="+encodeURIComponent(q.get("codes"));
    location.replace(u);
  }catch(e){}
})();
var D = @@DATA@@;
var PAL = ["#5aa9ff","#f6465d","#13c08a","#f0b429","#a78bfa","#38bdf8","#fb923c","#34d399"];
function esc(s){return String(s==null?"":s).replace(/&/g,"&amp;").replace(/</g,"&lt;").replace(/>/g,"&gt;")}
function fm(v,d){if(v==null||isNaN(v))return "—";return Number(v).toFixed(d==null?2:d)}
function sgn(v,d,suf){if(v==null||isNaN(v))return "—";var c=v>0?"up":(v<0?"down":"");
  return '<span class="'+c+'">'+(v>0?"+":"")+Number(v).toFixed(d==null?2:d)+(suf||"")+"</span>"}
function scoreColor(s){ // 0=绿(该砍) → 100=红(健康)
  if(s==null)return "#8797ad";
  var t=Math.max(0,Math.min(100,s))/100;
  var r=Math.round(19+(246-19)*t), g=Math.round(192*(1-t)+70*t), b=Math.round(138*(1-t)+93*t);
  return "rgb("+r+","+g+","+b+")";
}
function svgOpen(w,h){return '<svg viewBox="0 0 '+w+' '+h+'" preserveAspectRatio="xMidYMid meet" xmlns="http://www.w3.org/2000/svg">'}
function txt(x,y,s,o){o=o||{};return '<text x="'+x+'" y="'+y+'" fill="'+(o.fill||"#8797ad")+'" font-size="'+(o.fs||11)+'" text-anchor="'+(o.a||"start")+'"'+(o.fw?(' font-weight="'+o.fw+'"'):"")+'>'+esc(s)+'</text>'}

/* ---------- 雷达图 ---------- */
(function(){
  var h=D.holdings, W=430, H=300, cx=215, cy=150, R=98;
  var dims=["估值面","基本面","资金面","技术面"], WF=[20,25,25,30];
  var s=svgOpen(W,H);
  for(var g=1;g<=4;g++){
    var pts=[];
    for(var i=0;i<4;i++){
      var ang=-Math.PI/2+i*Math.PI/2, r=R*g/4;
      pts.push((cx+r*Math.cos(ang)).toFixed(1)+","+(cy+r*Math.sin(ang)).toFixed(1));
    }
    s+='<polygon points="'+pts.join(" ")+'" fill="none" stroke="#242c3d" stroke-width="1"/>';
  }
  for(var i=0;i<4;i++){
    var ang=-Math.PI/2+i*Math.PI/2;
    s+='<line x1="'+cx+'" y1="'+cy+'" x2="'+(cx+R*Math.cos(ang)).toFixed(1)+'" y2="'+(cy+R*Math.sin(ang)).toFixed(1)+'" stroke="#242c3d"/>';
    var lx=cx+(R+20)*Math.cos(ang), ly=cy+(R+20)*Math.sin(ang);
    s+=txt(lx,ly+4,dims[i],{a:"middle",fs:11.5,fill:"#c3cddc"});
  }
  h.forEach(function(it,idx){
    var pts=[],ok=false;
    for(var i=0;i<4;i++){
      var p=it.score.parts[i], v=(p&&p.score!=null)?p.score/WF[i]:0;
      if(p&&p.score!=null)ok=true;
      v=Math.max(0,Math.min(1,v));
      var ang=-Math.PI/2+i*Math.PI/2, r=R*v;
      pts.push((cx+r*Math.cos(ang)).toFixed(1)+","+(cy+r*Math.sin(ang)).toFixed(1));
    }
    var col=PAL[idx%PAL.length];
    s+='<polygon points="'+pts.join(" ")+'" fill="'+col+'" fill-opacity="'+(ok?0.13:0)+'" stroke="'+col+'" stroke-width="1.8"/>';
    for(var i=0;i<pts.length;i++){var xy=pts[i].split(",");s+='<circle cx="'+xy[0]+'" cy="'+xy[1]+'" r="2.6" fill="'+col+'"/>';}
  });
  s+='</svg>';
  var lg='<div style="display:flex;flex-wrap:wrap;gap:8px;padding:4px 8px 6px">';
  h.forEach(function(it,idx){lg+='<span style="font-size:11.6px;color:#c3cddc"><i style="display:inline-block;width:9px;height:9px;border-radius:2px;background:'+PAL[idx%PAL.length]+';margin-right:4px"></i>'+esc(it.name)+'</span>';});
  lg+='</div>';
  document.getElementById("c_radar").innerHTML=s+lg;
})();

/* ---------- 评分条形 ---------- */
(function(){
  var rows=D.holdings.slice().sort(function(a,b){return (b.score.total||0)-(a.score.total||0)});
  var W=430, rowH=34, H=rows.length*rowH+18, x0=118, bw=W-x0-46;
  var s=svgOpen(W,H);
  rows.forEach(function(it,i){
    var y=10+i*rowH, v=Math.max(0,Math.min(100,it.score.total||0));
    s+=txt(x0-8,y+15,it.name,{a:"end",fs:11.8,fill:"#e6ecf5"});
    s+='<rect x="'+x0+'" y="'+(y+3)+'" width="'+bw+'" height="15" rx="4" fill="#1b2333"/>';
    s+='<rect x="'+x0+'" y="'+(y+3)+'" width="'+(bw*v/100).toFixed(1)+'" height="15" rx="4" fill="'+scoreColor(it.score.total)+'"/>';
    s+=txt(x0+bw+8,y+15,(it.score.total==null?"—":it.score.total.toFixed(1)),{fs:12,fill:"#e6ecf5",fw:"600"});
  });
  s+='</svg>';
  document.getElementById("c_score").innerHTML=s;
})();

/* ---------- 归一化走势 ---------- */
(function(){
  var h=D.holdings.filter(function(it){return it.raw&&it.raw.closes_60&&it.raw.closes_60.length>5});
  if(!h.length){document.getElementById("c_line").innerHTML='<div class="mut" style="padding:20px;text-align:center;font-size:13px">暂无足够历史数据</div>';return}
  var n=Math.min.apply(null,h.map(function(it){return it.raw.closes_60.length}));
  var W=920,H=250,pl=46,pr=14,pt=12,pb=26, iw=W-pl-pr, ih=H-pt-pb;
  var series=h.map(function(it){var c=it.raw.closes_60.slice(-n), b=c[0];
    return c.map(function(x){return x/b*100})});
  var mx=-1e9,mn=1e9;
  series.forEach(function(a){a.forEach(function(v){if(v>mx)mx=v;if(v<mn)mn=v})});
  var pad=(mx-mn)*0.08||2; mx+=pad; mn-=pad;
  function X(i){return pl+iw*i/(n-1)}
  function Y(v){return pt+ih*(mx-v)/(mx-mn)}
  var s=svgOpen(W,H);
  for(var g=0;g<=4;g++){var v=mn+(mx-mn)*g/4, y=Y(v);
    s+='<line x1="'+pl+'" y1="'+y.toFixed(1)+'" x2="'+(W-pr)+'" y2="'+y.toFixed(1)+'" stroke="#1b2233"/>';
    s+=txt(pl-8,y+4,v.toFixed(0),{a:"end",fs:10.5});}
  s+='<line x1="'+pl+'" y1="'+(pt+ih)+'" x2="'+(W-pr)+'" y2="'+(pt+ih)+'" stroke="#242c3d"/>';
  series.forEach(function(a,idx){
    var d=a.map(function(v,i){return (i?"L":"M")+X(i).toFixed(1)+" "+Y(v).toFixed(1)}).join(" ");
    s+='<path d="'+d+'" fill="none" stroke="'+PAL[idx%PAL.length]+'" stroke-width="1.7"/>';
    var lx=X(n-1), ly=Y(a[n-1]);
    s+='<circle cx="'+lx.toFixed(1)+'" cy="'+ly.toFixed(1)+'" r="3" fill="'+PAL[idx%PAL.length]+'"/>';
    s+=txt(lx-6,ly+4,h[idx].name,{a:"end",fs:11,fill:PAL[idx%PAL.length]});
  });
  var dts=(D.holdings[0].raw.dates_60)||[];
  if(dts.length){[0,Math.floor(n/2),n-1].forEach(function(i){
    var dd=dts.slice(-n)[i]; if(dd){s+=txt(X(i),H-8,dd,{a:"middle",fs:10.5});}});}
  s+='</svg>';
  document.getElementById("c_line").innerHTML=s;
})();

/* ---------- 环形图：权重 ---------- */
(function(){
  var w=D.portfolio.weights.filter(function(x){return x.w>0});
  var tot=w.reduce(function(a,b){return a+b.w},0)||1;
  var W=300,H=210,cx=105,cy=100,R=76,r0=44,ang=-Math.PI/2,s=svgOpen(W,H);
  w.forEach(function(it,i){
    var a2=ang+Math.PI*2*it.w/tot, big=(a2-ang)>Math.PI?1:0;
    var p1=[cx+R*Math.cos(ang),cy+R*Math.sin(ang)], p2=[cx+R*Math.cos(a2),cy+R*Math.sin(a2)];
    var p3=[cx+r0*Math.cos(a2),cy+r0*Math.sin(a2)], p4=[cx+r0*Math.cos(ang),cy+r0*Math.sin(ang)];
    var col=PAL[i%PAL.length];
    s+='<path d="M'+p1[0].toFixed(1)+' '+p1[1].toFixed(1)+' A'+R+' '+R+' 0 '+big+' 1 '+p2[0].toFixed(1)+' '+p2[1].toFixed(1)+
       ' L'+p3[0].toFixed(1)+' '+p3[1].toFixed(1)+' A'+r0+' '+r0+' 0 '+big+' 0 '+p4[0].toFixed(1)+' '+p4[1].toFixed(1)+' Z" fill="'+col+'" fill-opacity="0.85"/>';
    ang=a2;
  });
  s+=txt(cx,cy-2,D.portfolio.cr1!=null?D.portfolio.cr1.toFixed(1)+"%":"—",{a:"middle",fs:16,fill:"#e6ecf5",fw:"700"});
  s+=txt(cx,cy+14,"最大单一仓位",{a:"middle",fs:10.5});
  w.forEach(function(it,i){
    var y=34+i*19;
    s+='<rect x="196" y="'+(y-8)+'" width="9" height="9" rx="2" fill="'+PAL[i%PAL.length]+'"/>';
    s+=txt(210,y,it.name.slice(0,7),{fs:10.8,fill:"#c3cddc"});
    s+=txt(292,y,it.w.toFixed(1)+"%",{a:"end",fs:10.8,fill:"#e6ecf5"});
  });
  s+='</svg>';
  document.getElementById("c_donut").innerHTML=s;
})();

/* ---------- 赛道标签分布 ---------- */
(function(){
  var ind=D.portfolio.industry, W=300, rowH=26, H=Math.max(120,ind.length*rowH+16), x0=76, bw=W-x0-42;
  var mx=Math.max.apply(null,ind.map(function(x){return x.w}))||1;
  var s=svgOpen(W,H);
  ind.forEach(function(it,i){
    var y=10+i*rowH;
    s+=txt(x0-8,y+14,it.name,{a:"end",fs:11.3,fill:"#e6ecf5"});
    s+='<rect x="'+x0+'" y="'+(y+3)+'" width="'+bw+'" height="14" rx="3" fill="#1b2333"/>';
    s+='<rect x="'+x0+'" y="'+(y+3)+'" width="'+(bw*it.w/mx).toFixed(1)+'" height="14" rx="3" fill="'+PAL[i%PAL.length]+'" fill-opacity="0.85"/>';
    s+=txt(x0+bw+6,y+14,it.w.toFixed(1)+"%",{fs:11,fill:"#c3cddc"});
  });
  s+='</svg>';
  document.getElementById("c_ind").innerHTML=s;
})();

/* ---------- 相关性热力 ---------- */
(function(){
  var c=D.portfolio.corr, n=c.names.length;
  if(n<2){document.getElementById("c_heat").innerHTML=
    '<div class="mut" style="padding:34px 10px;text-align:center;font-size:12.5px">标的少于 2 只，相关性无意义</div>';return}
  var cell=Math.min(58,Math.floor(240/n)), W=cell*n+74, H=cell*n+34, s=svgOpen(W,H);
  for(var i=0;i<n;i++){
    s+=txt(66,i*cell+cell/2+14,c.names[i].slice(0,5),{a:"end",fs:10.4,fill:"#c3cddc"});
    s+=txt(72+i*cell+cell/2,12,c.names[i].slice(0,5),{a:"middle",fs:10.4,fill:"#c3cddc"});
    for(var j=0;j<n;j++){
      var v=c.m[i][j]; var col = v==null?"#1b2333": (v>=0? "rgba(246,70,93,"+(0.12+Math.abs(v)*0.72)+")" : "rgba(19,192,138,"+(0.12+Math.abs(v)*0.72)+")");
      s+='<rect x="'+(72+j*cell)+'" y="'+(18+i*cell)+'" width="'+(cell-3)+'" height="'+(cell-3)+'" rx="4" fill="'+col+'"/>';
      s+=txt(72+j*cell+(cell-3)/2,18+i*cell+cell/2+4,(v==null?"—":v.toFixed(2)),{a:"middle",fs:10.6,fill:"#e6ecf5"});
    }
  }
  s+='</svg>';
  document.getElementById("c_heat").innerHTML=s;
})();
</script>
</body></html>"""
