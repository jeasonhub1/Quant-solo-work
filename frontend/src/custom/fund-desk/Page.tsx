import { useCallback, useEffect, useMemo, useRef, useState, type ReactNode } from 'react'
import * as echarts from 'echarts'
import { PageHeader } from '@/components/PageHeader'
import { cn } from '@/lib/cn'

/** 后端字段（与 backend/app/custom/fund_desk.py 对齐） */
interface IndexQuote {
  code: string; name: string; price: number; pct: number | null; change: number | null
  amount_wan: number | null; time?: string | null
}
interface FundRow {
  code: string; name: string; category: 'etf' | 'otc' | string
  basket?: string | null
  watch?: boolean
  shares: number; cost: number; note?: string
  nav: number | null; nav_date: string | null; nav_pct: number | null
  est_nav: number | null; est_pct: number | null
  price: number | null; price_date: string | null; price_pct: number | null; price_src: string
  market_value: number | null; pnl: number | null; pnl_pct: number | null; weight: number | null
  day_pnl?: number | null; day_pnl_pct?: number | null; day_pnl_date?: string | null; day_pnl_src?: string | null; day_pnl_estimated?: boolean
}
interface Summary {
  count: number; watch_count?: number; total_market_value: number; total_cost: number
  total_pnl: number; total_pnl_pct: number | null; missing_price: string[]
  total_day_pnl?: number | null; total_day_pnl_pct?: number | null; day_pnl_date?: string | null
  day_pnl_covered?: number; day_pnl_estimated_count?: number; day_pnl_pending?: string[]
  cash_amount?: number; cash_pct?: number | null; total_assets?: number; invested_pct?: number | null
}
interface BasketRow {
  group: string; amount: number; actual_pct: number | null; target_pct: number | null; diff_pt: number | null; is_watch?: boolean
}
interface EtfMapItem {
  fund_code: string; fund_name?: string; etf_code: string; etf_name?: string
  tracked_index?: string; source: 'auto' | 'manual' | 'none' | string; note?: string; updated_at?: string
}
interface KlinePoint {
  date: string; open: number; close: number; high: number; low: number
  volume: number; amount?: number | null; pct?: number | null; turnover?: number | null; live?: boolean
}
interface MinutePoint {
  t: string; price: number; avg: number | null; vol: number; amount: number; pct: number | null; cum_vol?: number; cum_amount?: number
}
interface IntradayDay { date: string; is_today: boolean; prev_close: number | null; points: MinutePoint[] }
interface IntradayData { code: string; name: string | null; src: string; days: IntradayDay[]; realtime: KlineRealtime | null }
interface KlineRealtime {
  price: number | null; prev_close: number | null; open: number | null; high: number | null; low: number | null
  change: number | null; pct: number | null; volume?: number | null; amount_wan: number | null; turnover: number | null
  time?: string | null; raw_time?: string | null; src?: string; is_today?: boolean
}
interface Profile {
  source?: string; as_of?: string; cash_amount?: number; cash_pct?: number | null
  total_assets?: number; plan?: { name?: string; label?: string }
}
interface Advice {
  id: number; date: string; agent: string; role: string; title: string; content: string; created_at: string
  action?: string; status?: string; status_at?: string; expert?: string; target_fund?: string; amount_pct?: number | null
  expert_outputs?: { name: string; text: string }[]
}
interface SnapItem { date: string; created_at: string; summary?: Summary; index_count: number }
interface NavPoint { date: string; nav: number; pct?: number | null }
interface SnapDetail {
  ok: boolean; date: string; created_at: string
  indices: { code: string; name: string; close: number; pct: number | null }[]
  funds: FundRow[]
}

interface DshExpert { id: string; name: string; server: string; tool: string; desc: string }
interface DshRun {
  id?: string; created_at?: string; date?: string; question?: string; experts?: string[]
  status?: string; final?: string; error?: string; session_id?: string
  tool_calls?: { name: string; kind: string; args?: string; text?: string }[]
  expert_outputs?: { name: string; text: string }[]
  usage?: Record<string, number> | null; duration_s?: number; advice_id?: number | null
}
interface DshStatus {
  ok: boolean; kernel: string; cli: string; cli_exists: boolean; node: string; key_present: boolean
  experts: DshExpert[]; runs: number; last_run: DshRun | null
}

const API = '/api/custom/fund-desk'

async function req<T>(path: string, init?: RequestInit): Promise<T> {
  const res = await fetch(`${API}${path}`, {
    credentials: 'include',
    headers: { 'Content-Type': 'application/json', ...(init?.headers || {}) },
    ...init,
  })
  const text = await res.text()
  let json: any = {}
  try { json = text ? JSON.parse(text) : {} } catch { /* ignore */ }
  if (!res.ok || json?.ok === false) {
    throw new Error(json?.detail || json?.error || `${res.status} ${res.statusText}`)
  }
  return json as T
}

const fmt = (v: number | null | undefined, d = 2) =>
  v == null || Number.isNaN(v) ? '—' : v.toLocaleString('zh-CN', { minimumFractionDigits: d, maximumFractionDigits: d })
const fmtMoney = (v: number | null | undefined) => (v == null ? '—' : `${v < 0 ? '-' : ''}¥${fmt(Math.abs(v))}`)
const sign = (v: number | null | undefined, d = 2) => (v == null ? '—' : `${v > 0 ? '+' : ''}${Number(v).toFixed(d)}`)
const fmtAmt = (wan: number | null | undefined) => {
  if (wan == null) return '—'
  const yi = wan / 10000
  if (yi >= 10000) return `${(yi / 10000).toFixed(2)}万亿`
  if (yi >= 1) return `${yi.toFixed(2)}亿`
  return `${wan.toFixed(0)}万`
}
const upDown = (v: number | null | undefined) => (v == null || v === 0 ? 'text-muted' : v > 0 ? 'text-bull' : 'text-bear')

function Sparkline({ values, up }: { values: number[]; up: boolean | null }) {
  if (!values || values.length < 2) return null
  const min = Math.min(...values), max = Math.max(...values), span = max - min || 1
  const pts = values.map((v, i) => `${(i / (values.length - 1) * 62 + 1).toFixed(1)},${(24 - (v - min) / span * 22).toFixed(1)}`).join(' ')
  const stroke = up == null ? '#8a94a6' : up ? '#f04438' : '#12b76a'
  return (
    <svg className="absolute bottom-2 right-2 h-[26px] w-[64px] opacity-80" viewBox="0 0 64 26">
      <polyline fill="none" stroke={stroke} strokeWidth="1.6" points={pts} />
    </svg>
  )
}

function NavChart({ points, cost }: { points: NavPoint[]; cost: number }) {
  const W = 620, H = 190, P = { l: 44, r: 12, t: 12, b: 22 }
  if (!points.length) return <div className="py-12 text-center text-xs text-muted">暂无净值数据</div>
  const navs = points.map(p => p.nav)
  const lo = Math.min(...navs, cost > 0 ? cost : Infinity), hi = Math.max(...navs, cost > 0 ? cost : -Infinity)
  const span = hi - lo || (hi || 1) * 0.02
  const x = (i: number) => P.l + (i / Math.max(points.length - 1, 1)) * (W - P.l - P.r)
  const y = (v: number) => P.t + (1 - (v - lo) / span) * (H - P.t - P.b)
  const path = navs.map((v, i) => `${i ? 'L' : 'M'}${x(i).toFixed(1)},${y(v).toFixed(1)}`).join(' ')
  const area = `${path} L${x(navs.length - 1).toFixed(1)},${y(lo).toFixed(1)} L${x(0).toFixed(1)},${y(lo).toFixed(1)} Z`
  const ticks = [0, 0.5, 1].map(t => lo + span * t)
  const labelIdx = points.length <= 3 ? points.map((_, i) => i) : [0, Math.floor((points.length - 1) / 2), points.length - 1]
  return (
    <svg viewBox={`0 0 ${W} ${H}`} className="w-full">
      {ticks.map((t, i) => (
        <g key={i}>
          <line x1={P.l} x2={W - P.r} y1={y(t)} y2={y(t)} stroke="currentColor" strokeOpacity="0.1" strokeDasharray="3 3" />
          <text x={P.l - 6} y={y(t) + 3} textAnchor="end" fontSize="10" fill="currentColor" opacity="0.55">{t.toFixed(3)}</text>
        </g>
      ))}
      <path d={area} fill="#3b82f6" fillOpacity="0.08" />
      <path d={path} fill="none" stroke="#3b82f6" strokeWidth="1.8" />
      {cost > 0 && (
        <>
          <line x1={P.l} x2={W - P.r} y1={y(cost)} y2={y(cost)} stroke="#d97706" strokeWidth="1" strokeDasharray="5 4" />
          <text x={W - P.r} y={y(cost) - 4} textAnchor="end" fontSize="10" fill="#d97706">成本 {cost.toFixed(4)}</text>
        </>
      )}
      {labelIdx.map(i => (
        <text key={i} x={x(i)} y={H - 6} textAnchor={i === 0 ? 'start' : i === points.length - 1 ? 'end' : 'middle'} fontSize="10" fill="currentColor" opacity="0.55">{points[i].date}</text>
      ))}
    </svg>
  )
}

/** 场内 ETF 日 K 线（前复权）：蜡烛图 + MA5/10/20 + 成交量；红涨绿跌（A 股习惯） */
function KlineChart({ points, days }: { points: KlinePoint[]; days: number }) {
  const boxRef = useRef<HTMLDivElement | null>(null)
  const chartRef = useRef<echarts.ECharts | null>(null)

  useEffect(() => {
    const el = boxRef.current
    if (!el) return
    if (!chartRef.current) chartRef.current = echarts.init(el)
    const ch = chartRef.current
    const data = points.slice(-days)
    if (!data.length) { ch.clear(); return }
    const dates = data.map(d => d.date)
    const closes = data.map(d => d.close)
    const ma = (n: number) => closes.map((_, i) => {
      if (i < n - 1) return null
      let s = 0
      for (let k = i - n + 1; k <= i; k++) s += closes[k]
      return +(s / n).toFixed(4)
    })
    const UP = '#f04438', DOWN = '#12b76a', GRID = 'rgba(138,148,166,0.14)', MUTED = '#8a94a6'
    ch.setOption({
      animation: false,
      backgroundColor: 'transparent',
      legend: { top: 0, left: 4, itemWidth: 14, itemHeight: 8, textStyle: { color: MUTED, fontSize: 10 }, data: ['MA5', 'MA10', 'MA20'] },
      tooltip: {
        trigger: 'axis', axisPointer: { type: 'cross' }, backgroundColor: 'rgba(20,22,28,0.94)', borderColor: '#333a46',
        textStyle: { color: '#e5e7eb', fontSize: 11 },
        formatter: (ps: any) => {
          const arr = Array.isArray(ps) ? ps : [ps]
          const k = arr.find((p: any) => p.seriesType === 'candlestick')
          if (!k) return ''
          const i = k.dataIndex
          const d = data[i]
          const col = d.close >= d.open ? UP : DOWN
          const amt = d.amount == null ? '—' : `${(d.amount / 1e8).toFixed(2)}亿`
          const vol = d.volume == null ? '—' : `${(d.volume / 10000).toFixed(2)}万手`
          const lines = [
            `<b>${d.date}${d.live ? ' <span style="color:#f59e0b">● 实时</span>' : ''}</b>`,
            `开 ${d.open.toFixed(3)}　收 <span style="color:${col}">${d.close.toFixed(3)}</span>`,
            `高 ${d.high.toFixed(3)}　低 ${d.low.toFixed(3)}`,
            `涨跌 <span style="color:${col}">${d.pct == null ? '—' : `${d.pct > 0 ? '+' : ''}${d.pct.toFixed(2)}%`}</span>`,
            `成交量 ${vol}　成交额 ${amt}`,
          ]
          for (const s of arr.filter((p: any) => p.seriesType === 'line')) lines.push(`${s.marker} ${s.seriesName} ${s.value == null ? '—' : Number(s.value).toFixed(4)}`)
          return lines.join('<br/>')
        },
      },
      axisPointer: { link: [{ xAxisIndex: 'all' }] },
      grid: [
        { left: 52, right: 14, top: 26, height: '58%' },
        { left: 52, right: 14, top: '74%', height: '16%' },
      ],
      xAxis: [
        { type: 'category', data: dates, boundaryGap: true, axisLine: { lineStyle: { color: GRID } }, axisLabel: { color: MUTED, fontSize: 10 }, axisTick: { show: false } },
        { type: 'category', gridIndex: 1, data: dates, boundaryGap: true, axisLine: { lineStyle: { color: GRID } }, axisLabel: { show: false }, axisTick: { show: false } },
      ],
      yAxis: [
        { scale: true, position: 'left', axisLabel: { color: MUTED, fontSize: 10, formatter: (v: number) => v.toFixed(3) }, splitLine: { lineStyle: { color: GRID } }, axisLine: { show: false } },
        { scale: true, gridIndex: 1, axisLabel: { show: false }, splitLine: { show: false }, axisLine: { show: false } },
      ],
      series: [
        {
          name: 'K线', type: 'candlestick', data: data.map(d => [d.open, d.close, d.low, d.high]),
          itemStyle: { color: UP, color0: DOWN, borderColor: UP, borderColor0: DOWN },
          markPoint: data.length && data[data.length - 1].live ? {
            symbol: 'circle', symbolSize: 6, itemStyle: { color: '#f59e0b' },
            data: [{ coord: [dates.length - 1, data[data.length - 1].high], value: '实时' }],
            label: { show: true, position: 'top', color: '#f59e0b', fontSize: 10, formatter: '实时' },
          } : undefined,
        },
        { name: 'MA5', type: 'line', data: ma(5), smooth: true, showSymbol: false, lineStyle: { width: 1.2, color: '#f59e0b' } },
        { name: 'MA10', type: 'line', data: ma(10), smooth: true, showSymbol: false, lineStyle: { width: 1.2, color: '#3b82f6' } },
        { name: 'MA20', type: 'line', data: ma(20), smooth: true, showSymbol: false, lineStyle: { width: 1.2, color: '#a855f7' } },
        {
          name: '成交量', type: 'bar', xAxisIndex: 1, yAxisIndex: 1, data: data.map(d => d.volume),
          itemStyle: { color: (p: any) => (data[p.dataIndex].close >= data[p.dataIndex].open ? 'rgba(240,68,56,0.55)' : 'rgba(18,183,106,0.55)') },
        },
      ],
    }, true)
  }, [points, days])

  useEffect(() => {
    const onResize = () => chartRef.current?.resize()
    window.addEventListener('resize', onResize)
    return () => { window.removeEventListener('resize', onResize); chartRef.current?.dispose(); chartRef.current = null }
  }, [])

  return <div ref={boxRef} className="h-[330px] w-full" />
}

const INTRADAY_SLOTS: string[] = (() => {
  const out: string[] = []
  const push = (h0: number, m0: number, h1: number, m1: number) => {
    for (let m = h0 * 60 + m0; m <= h1 * 60 + m1; m++) out.push(`${String(Math.floor(m / 60)).padStart(2, '0')}:${String(m % 60).padStart(2, '0')}`)
  }
  push(9, 30, 11, 30)
  push(13, 0, 15, 30)
  return out
})()

/** 当日分时面板图：mode=line 分时（1分钟价格+均价+分钟量），mode=m5 由1分钟聚合的5分钟K线 */
function IntradayChart({ points, prevClose, mode }: { points: MinutePoint[]; prevClose: number | null; mode: 'line' | 'm5' }) {
  const boxRef = useRef<HTMLDivElement | null>(null)
  const chartRef = useRef<echarts.ECharts | null>(null)
  useEffect(() => {
    const el = boxRef.current
    if (!el) return
    if (!chartRef.current) chartRef.current = echarts.init(el)
    const ch = chartRef.current
    if (!points.length) { ch.clear(); return }
    const UP = '#f04438', DOWN = '#12b76a', GRID = 'rgba(138,148,166,0.14)', MUTED = '#8a94a6', AVG = '#f59e0b'
    const pc = prevClose || points[0].price
    const byT: Record<string, MinutePoint> = {}
    for (const p of points) byT[p.t] = p
    const slots = INTRADAY_SLOTS.filter(t => byT[t] || t >= points[0].t && t <= points[points.length - 1].t)
    const axisT = slots.length ? slots : points.map(p => p.t)
    const priceCol = (points[points.length - 1].price >= pc) ? UP : DOWN
    if (mode === 'line') {
      const price = axisT.map(t => byT[t]?.price ?? null)
      const avg = axisT.map(t => byT[t]?.avg ?? null)
      const vol = axisT.map(t => byT[t]?.vol ?? null)
      let dev = 0
      for (const p of points) { dev = Math.max(dev, Math.abs(p.price - pc), Math.abs((p.avg ?? p.price) - pc)) }
      dev = dev > 0 ? dev * 1.08 : pc * 0.01
      const yMin = +(pc - dev).toFixed(4), yMax = +(pc + dev).toFixed(4)
      ch.setOption({
        animation: false, backgroundColor: 'transparent',
        legend: { top: 0, left: 4, itemWidth: 14, itemHeight: 8, textStyle: { color: MUTED, fontSize: 10 }, data: ['价格', '均价'] },
        tooltip: {
          trigger: 'axis', axisPointer: { type: 'cross' }, backgroundColor: 'rgba(20,22,28,0.94)', borderColor: '#333a46', textStyle: { color: '#e5e7eb', fontSize: 11 },
          formatter: (ps: any) => {
            const arr = Array.isArray(ps) ? ps : [ps]
            const k = arr.find((x: any) => x.seriesName === '价格')
            if (!k) return ''
            const p = byT[k.axisValue]
            if (!p) return `<b>${k.axisValue}</b><br/>无成交`
            const col = p.price >= pc ? UP : DOWN
            const pctTxt = `${p.pct == null ? '—' : `${p.pct > 0 ? '+' : ''}${p.pct.toFixed(2)}%`}`
            return [
              `<b>${p.t}</b>`,
              `价 <span style="color:${col}">${p.price.toFixed(3)}</span>　涨跌 <span style="color:${col}">${pctTxt}</span>`,
              `均价 ${p.avg == null ? '—' : p.avg.toFixed(4)}`,
              `分钟量 ${(p.vol / 10000).toFixed(2)}万手　额 ${(p.amount / 1e4).toFixed(0)}万`,
              `累计 ${(Number(p.cum_vol || 0) / 10000).toFixed(2)}万手 / ${(Number(p.cum_amount || 0) / 1e8).toFixed(2)}亿`,
            ].join('<br/>')
          },
        },
        axisPointer: { link: [{ xAxisIndex: 'all' }] },
        grid: [{ left: 54, right: 54, top: 26, height: '56%' }, { left: 54, right: 54, top: '71%', height: '19%' }],
        xAxis: [
          { type: 'category', data: axisT, boundaryGap: false, axisLine: { lineStyle: { color: GRID } }, axisTick: { show: false }, axisLabel: { color: MUTED, fontSize: 10, interval: (_i: number, v: string) => v === '09:30' || v === '10:30' || v === '11:30' || v === '13:00' || v === '14:00' || v === '15:00' || v === '15:30' } },
          { type: 'category', gridIndex: 1, data: axisT, boundaryGap: false, axisLine: { lineStyle: { color: GRID } }, axisTick: { show: false }, axisLabel: { show: false } },
        ],
        yAxis: [
          { min: yMin, max: yMax, position: 'left', axisLabel: { color: MUTED, fontSize: 10, formatter: (v: number) => v.toFixed(3) }, splitLine: { lineStyle: { color: GRID } }, axisLine: { show: false } },
          { min: yMin, max: yMax, position: 'right', axisLabel: { color: (v: any) => Number(v) >= pc ? UP : DOWN, fontSize: 10, formatter: (v: number) => `${(((v - pc) / pc) * 100).toFixed(2)}%` }, splitLine: { show: false }, axisLine: { show: false } },
          { scale: true, gridIndex: 1, position: 'left', axisLabel: { show: false }, splitLine: { show: false }, axisLine: { show: false } },
        ],
        series: [
          {
            name: '价格', type: 'line', data: price, showSymbol: false, connectNulls: false, lineStyle: { width: 1.6, color: priceCol },
            areaStyle: { color: priceCol === UP ? 'rgba(240,68,56,0.10)' : 'rgba(18,183,106,0.10)' },
            markLine: { symbol: 'none', silent: true, label: { show: true, position: 'insideEndTop', color: MUTED, fontSize: 10, formatter: `昨收 ${pc.toFixed(3)}` }, lineStyle: { color: 'rgba(138,148,166,0.7)', type: 'dashed', width: 1 }, data: [{ yAxis: pc }] },
          },
          { name: '均价', type: 'line', data: avg, showSymbol: false, connectNulls: true, lineStyle: { width: 1.3, color: AVG } },
          {
            name: '分钟量', type: 'bar', xAxisIndex: 1, yAxisIndex: 2, data: vol.map((v, i) => {
              const p = byT[axisT[i]]
              const prev = i > 0 ? (byT[axisT[i - 1]]?.price ?? pc) : pc
              return { value: v, itemStyle: { color: p && p.price >= prev ? 'rgba(240,68,56,0.6)' : 'rgba(18,183,106,0.6)' } }
            }),
          },
        ],
      }, true)
    } else {
      // 5 分钟 K 线：按顺序每 5 个分钟点聚合成一根（09:31–09:35 → 09:35 等）
      const bars: { t: string; o: number; c: number; h: number; l: number; v: number; a: number }[] = []
      for (let i = 0; i < points.length; i += 5) {
        const g = points.slice(i, i + 5)
        const prices = g.map(x => x.price)
        bars.push({ t: g[g.length - 1].t, o: g[0].price, c: g[g.length - 1].price, h: Math.max(...prices), l: Math.min(...prices), v: g.reduce((s, x) => s + x.vol, 0), a: g.reduce((s, x) => s + x.amount, 0) })
      }
      const bmap: Record<string, typeof bars[number]> = {}
      for (const b of bars) bmap[b.t] = b
      const times = bars.map(b => b.t)
      ch.setOption({
        animation: false, backgroundColor: 'transparent',
        tooltip: {
          trigger: 'axis', axisPointer: { type: 'cross' }, backgroundColor: 'rgba(20,22,28,0.94)', borderColor: '#333a46', textStyle: { color: '#e5e7eb', fontSize: 11 },
          formatter: (ps: any) => {
            const arr = Array.isArray(ps) ? ps : [ps]
            const k = arr.find((x: any) => x.seriesType === 'candlestick')
            if (!k) return ''
            const b = bmap[times[k.dataIndex]]
            const col = b.c >= b.o ? UP : DOWN
            const pct = ((b.c - pc) / pc) * 100
            return [`<b>${b.t}（5分钟）</b>`, `开 ${b.o.toFixed(3)}　收 <span style="color:${col}">${b.c.toFixed(3)}</span>`, `高 ${b.h.toFixed(3)}　低 ${b.l.toFixed(3)}`, `涨跌 <span style="color:${col}">${pct > 0 ? '+' : ''}${pct.toFixed(2)}%</span>（较昨收 ${pc.toFixed(3)}）`, `成交量 ${(b.v / 10000).toFixed(2)}万手　额 ${(b.a / 1e4).toFixed(0)}万`].join('<br/>')
          },
        },
        axisPointer: { link: [{ xAxisIndex: 'all' }] },
        grid: [{ left: 54, right: 20, top: 20, height: '60%' }, { left: 54, right: 20, top: '74%', height: '16%' }],
        xAxis: [
          { type: 'category', data: times, boundaryGap: true, axisLine: { lineStyle: { color: GRID } }, axisTick: { show: false }, axisLabel: { color: MUTED, fontSize: 10, interval: (_i: number, v: string) => v === '09:35' || v === '10:30' || v === '11:30' || v === '13:05' || v === '14:00' || v === '15:00' || v === '15:30' } },
          { type: 'category', gridIndex: 1, data: times, boundaryGap: true, axisLine: { lineStyle: { color: GRID } }, axisTick: { show: false }, axisLabel: { show: false } },
        ],
        yAxis: [
          { scale: true, position: 'left', axisLabel: { color: MUTED, fontSize: 10, formatter: (v: number) => v.toFixed(3) }, splitLine: { lineStyle: { color: GRID } }, axisLine: { show: false } },
          { scale: true, gridIndex: 1, axisLabel: { show: false }, splitLine: { show: false }, axisLine: { show: false } },
        ],
        series: [
          { name: '5分钟K', type: 'candlestick', data: bars.map(b => [b.o, b.c, b.l, b.h]), itemStyle: { color: UP, color0: DOWN, borderColor: UP, borderColor0: DOWN },
            markLine: { symbol: 'none', silent: true, label: { show: true, position: 'insideEndTop', color: MUTED, fontSize: 10, formatter: `昨收 ${pc.toFixed(3)}` }, lineStyle: { color: 'rgba(138,148,166,0.7)', type: 'dashed', width: 1 }, data: [{ yAxis: pc }] } },
          { name: '成交量', type: 'bar', xAxisIndex: 1, yAxisIndex: 1, data: bars.map(b => ({ value: b.v, itemStyle: { color: b.c >= b.o ? 'rgba(240,68,56,0.55)' : 'rgba(18,183,106,0.55)' } })) },
        ],
      }, true)
    }
  }, [points, prevClose, mode])
  useEffect(() => {
    const onResize = () => chartRef.current?.resize()
    window.addEventListener('resize', onResize)
    return () => { window.removeEventListener('resize', onResize); chartRef.current?.dispose(); chartRef.current = null }
  }, [])
  return <div ref={boxRef} className="h-[360px] w-full" />
}

/** 极简 Markdown 渲染：标题 / 列表 / 加粗 / 表格行，其余按段落展示 */
function MdLite({ text }: { text: string }) {
  const lines = text.split(/\r?\n/)
  const inline = (s: string) => s.split(/(\*\*[^*]+\*\*)/g).map((seg, i) =>
    seg.startsWith('**') && seg.endsWith('**') ? <b key={i}>{seg.slice(2, -2)}</b> : <span key={i}>{seg}</span>)
  const out: ReactNode[] = []
  let list: string[] = []
  const flush = () => {
    if (list.length) {
      out.push(<ul key={`ul-${out.length}`} className="my-1 list-disc pl-5 space-y-0.5">{list.map((t, i) => <li key={i}>{inline(t)}</li>)}</ul>)
      list = []
    }
  }
  lines.forEach((raw, i) => {
    const line = raw.trim()
    if (/^[-*]\s+/.test(line)) { list.push(line.replace(/^[-*]\s+/, '')); return }
    flush()
    if (!line) return
    if (/^#{1,4}\s+/.test(line)) {
      out.push(<h4 key={i} className="mt-2 mb-1 text-sm font-semibold text-foreground">{inline(line.replace(/^#{1,4}\s+/, ''))}</h4>)
    } else if (/^\|/.test(line)) {
      if (/^\|[\s:\-|]+\|$/.test(line)) return
      out.push(<div key={i} className="border-b border-border/60 py-0.5 font-mono text-[11.5px]">{inline(line)}</div>)
    } else {
      out.push(<p key={i} className="my-1">{inline(line)}</p>)
    }
  })
  flush()
  return <div className="text-[13px] leading-relaxed text-secondary">{out}</div>
}

const ROLE_COLOR: Record<string, string> = {
  '市场研判': 'bg-amber-500/15 text-amber-500',
  '基金诊断': 'bg-emerald-500/15 text-emerald-500',
  '调仓策略': 'bg-violet-500/15 text-violet-400',
  '风控复核': 'bg-rose-500/15 text-rose-400',
}

export function FundDesk() {
  const [indices, setIndices] = useState<IndexQuote[]>([])
  const [recent, setRecent] = useState<Record<string, { date: string; close: number }[]>>({})
  const [funds, setFunds] = useState<FundRow[]>([])
  const [summary, setSummary] = useState<Summary | null>(null)
  const [baskets, setBaskets] = useState<BasketRow[]>([])
  const [profile, setProfile] = useState<Profile | null>(null)
  const [fetchedAt, setFetchedAt] = useState('')
  const [loading, setLoading] = useState(true)
  const [notice, setNotice] = useState('')

  const [activeCode, setActiveCode] = useState<string | null>(null)
  const [history, setHistory] = useState<NavPoint[]>([])
  const [histMeta, setHistMeta] = useState('')
  const [range, setRange] = useState(90)
  const [chartTab, setChartTab] = useState<'nav' | 'intraday' | 'kline'>('nav')
  const [intraday, setIntraday] = useState<IntradayData | null>(null)
  const [intradayLoading, setIntradayLoading] = useState(false)
  const [intradayErr, setIntradayErr] = useState('')
  const [intradayDay, setIntradayDay] = useState(0)
  const [intradayMode, setIntradayMode] = useState<'line' | 'm5'>('line')
  const [intradayAt, setIntradayAt] = useState('')
  const [etfMap, setEtfMap] = useState<Record<string, EtfMapItem>>({})
  const [kline, setKline] = useState<{ code: string; name: string; klines: KlinePoint[] } | null>(null)
  const [klineLoading, setKlineLoading] = useState(false)
  const [klineErr, setKlineErr] = useState('')
  const [klineRt, setKlineRt] = useState<KlineRealtime | null>(null)
  const [klineLive, setKlineLive] = useState(false)
  const [klineTech, setKlineTech] = useState<Record<string, any> | null>(null)
  const [klineAt, setKlineAt] = useState('')
  const [aiAdv, setAiAdv] = useState<{ status: 'running' | 'ok' | 'error'; content?: string; error?: string; title?: string } | null>(null)
  const [aiAdvAt, setAiAdvAt] = useState('')
  const aiPollRef = useRef(0)
  const [techMap, setTechMap] = useState<Record<string, any>>({})
  const [mapInput, setMapInput] = useState('')
  const [strategyText, setStrategyText] = useState('')
  const [strategyMeta, setStrategyMeta] = useState<{ updated_at: string | null; is_default: boolean } | null>(null)
  const [strategyDirty, setStrategyDirty] = useState(false)
  const [strategySaving, setStrategySaving] = useState(false)

  const [snaps, setSnaps] = useState<SnapItem[]>([])
  const [activeSnap, setActiveSnap] = useState<string | null>(null)
  const [snapDetail, setSnapDetail] = useState<SnapDetail | null>(null)

  const [advices, setAdvices] = useState<Advice[]>([])
  const [advDate, setAdvDate] = useState('')
  const [advFilter, setAdvFilter] = useState<'all' | 'pending' | 'adopted' | 'ignored' | 'executed'>('all')
  const [rebRows, setRebRows] = useState<{ code: string; amount: string }[]>([{ code: '', amount: '' }])
  const [rebResult, setRebResult] = useState<any>(null)
  const [rebBusy, setRebBusy] = useState(false)

  // dsh 内核
  const [dshStatus, setDshStatus] = useState<DshStatus | null>(null)
  const [dshPicked, setDshPicked] = useState<Record<string, boolean>>({})
  const [dshQuestion, setDshQuestion] = useState('')
  const [dshRunning, setDshRunning] = useState(false)
  const [dshStage, setDshStage] = useState('')
  const [dshResult, setDshResult] = useState<DshRun | null>(null)

  // 表单
  const [fCode, setFCode] = useState('')
  const [fName, setFName] = useState('')
  const [fShares, setFShares] = useState('')
  const [fCost, setFCost] = useState('')
  const [fNote, setFNote] = useState('')
  const [fWatch, setFWatch] = useState(false)
  const [sug, setSug] = useState<{ code: string; name: string; type?: string; company?: string }[]>([])
  const sugTimer = useRef<number | null>(null)

  const [aAgent, setAAgent] = useState('市场研判')
  const [aRole, setARole] = useState('')
  const [aTitle, setATitle] = useState('')
  const [aContent, setAContent] = useState('')

  const toast = useCallback((msg: string) => {
    setNotice(msg)
    window.setTimeout(() => setNotice(prev => (prev === msg ? '' : prev)), 3200)
  }, [])

  const loadIndices = useCallback(async () => {
    try {
      const j = await req<{ indices: IndexQuote[]; recent_closes: Record<string, { date: string; close: number }[]> }>('/indices')
      setIndices(j.indices || [])
      setRecent(j.recent_closes || {})
    } catch (e: any) { /* 指数失败不阻塞页面 */ }
  }, [])

  const loadFunds = useCallback(async () => {
    try {
      const j = await req<{ funds: FundRow[]; summary: Summary; fetched_at: string; baskets?: BasketRow[]; profile?: Profile }>('/funds')
      setFunds(j.funds || []); setSummary(j.summary); setFetchedAt(j.fetched_at || '')
      setBaskets(j.baskets || []); setProfile(j.profile || null)
    } catch (e: any) { toast(`加载自选基金失败：${e.message}`) }
  }, [toast])

  const loadSnaps = useCallback(async (select?: string) => {
    try {
      const j = await req<{ items: SnapItem[] }>('/snapshots?limit=60')
      setSnaps(j.items || [])
      const target = select || activeSnap || j.items?.[0]?.date
      if (target) await showSnap(target)
    } catch { /* ignore */ }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [])

  const showSnap = useCallback(async (day: string) => {
    setActiveSnap(day)
    try { setSnapDetail(await req<SnapDetail>(`/snapshots/${day}`)) } catch { setSnapDetail(null) }
  }, [])

  const loadAdvices = useCallback(async () => {
    try {
      const j = await req<{ items: Advice[] }>(`/advices?limit=50${advDate ? `&date=${encodeURIComponent(advDate)}` : ''}`)
      setAdvices(j.items || [])
    } catch { /* ignore */ }
  }, [advDate])

  const loadDshStatus = useCallback(async () => {
    try {
      const j = await req<DshStatus>('/dsh/status')
      setDshStatus(j)
      setDshPicked(prev => {
        const next: Record<string, boolean> = { ...prev }
        for (const e of j.experts || []) if (next[e.id] === undefined) next[e.id] = true
        return next
      })
      if (j.last_run && j.last_run.status === 'ok' && !dshResult) setDshResult(j.last_run)
    } catch { /* dsh 状态失败不阻塞页面 */ }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [])

  const loadEtfMap = useCallback(async (refresh = false): Promise<Record<string, EtfMapItem>> => {
    try {
      const j = await req<{ items: EtfMapItem[] }>(`/etf-map${refresh ? '?refresh=1' : ''}`)
      const m: Record<string, EtfMapItem> = {}
      for (const it of j.items || []) m[it.fund_code] = it
      setEtfMap(m)
      return m
    } catch { return {} }
  }, [])

  const fetchKline = useCallback(async (etfCode: string, silent = false) => {
    if (!etfCode) { setKline(null); setKlineErr(''); setKlineRt(null); setKlineLive(false); setKlineTech(null); return }
    if (!silent) { setKlineLoading(true); setKlineErr('') }
    try {
      const j = await req<{ code: string; name: string; klines: KlinePoint[]; realtime?: KlineRealtime | null; live_bar?: boolean; tech?: Record<string, any> | null }>(`/kline?code=${etfCode}&days=365`)
      setKline(j)
      setKlineRt(j.realtime || null)
      setKlineLive(!!j.live_bar)
      setKlineTech(j.tech ? { ...j.tech, _code: etfCode } : null)
      setKlineAt(new Date().toLocaleTimeString('zh-CN', { hour12: false }))
      if (!silent) { setAiAdv(null); setAiAdvAt('') }
    } catch (e: any) {
      if (!silent) { setKline(null); setKlineErr(e?.message || 'K线加载失败'); setKlineRt(null); setKlineLive(false); setKlineTech(null) }
    } finally { if (!silent) setKlineLoading(false) }
  }, [])

  const fetchIntraday = useCallback(async (etfCode: string, silent = false) => {
    if (!etfCode) { setIntraday(null); setIntradayErr(''); return }
    if (!silent) { setIntradayLoading(true); setIntradayErr('') }
    try {
      const j = await req<IntradayData>(`/intraday?code=${etfCode}&days=5`)
      setIntraday(j)
      setIntradayAt(new Date().toLocaleTimeString('zh-CN', { hour12: false }))
    } catch (e: any) {
      if (!silent) { setIntraday(null); setIntradayErr(e?.message || '分时加载失败') }
    } finally { if (!silent) setIntradayLoading(false) }
  }, [])

  const isTradingTime = () => {
    const d = new Date(); const wd = d.getDay(); const hm = d.getHours() * 100 + d.getMinutes()
    return wd >= 1 && wd <= 5 && ((hm >= 925 && hm <= 1132) || (hm >= 1300 && hm <= 1502))
  }

  // 场内K线 / 当日分时页签：交易时段（9:25–11:32 / 13:00–15:02）每 20 秒静默刷新当前 ETF 实时数据
  useEffect(() => {
    if (chartTab !== 'kline' && chartTab !== 'intraday') return
    const cur = funds.find(f => f.code === activeCode)
    const etfCode = cur ? etfMap[cur.code]?.etf_code : ''
    if (!etfCode) return
    const timer = window.setInterval(() => {
      if (!isTradingTime()) return
      if (chartTab === 'kline') void fetchKline(etfCode, true)
      else void fetchIntraday(etfCode, true)
    }, 20000)
    return () => window.clearInterval(timer)
  }, [chartTab, activeCode, funds, etfMap, fetchKline, fetchIntraday])

  const runAiAdvice = useCallback(async () => {
    const cur = funds.find(f => f.code === activeCode) || null
    const mp = cur ? etfMap[cur.code] : undefined
    if (!cur || !mp?.etf_code) return
    const pollId = ++aiPollRef.current
    setAiAdv({ status: 'running' })
    try {
      const j = await req<{ ok: boolean; job_id: string }>('/kline/advice', { method: 'POST', body: JSON.stringify({ code: mp.etf_code, fund_code: cur.code, fund_name: cur.name }) })
      for (let i = 0; i < 120; i++) {
        await new Promise(r => setTimeout(r, 2000))
        if (aiPollRef.current !== pollId) return
        const st = await req<{ status: string; content?: string; error?: string; title?: string }>(`/kline/advice/${j.job_id}`)
        if (aiPollRef.current !== pollId) return
        if (st.status === 'ok') { setAiAdv({ status: 'ok', content: st.content, title: st.title }); setAiAdvAt(new Date().toLocaleTimeString('zh-CN', { hour12: false })); return }
        if (st.status === 'error') { setAiAdv({ status: 'error', error: st.error || 'AI 分析失败' }); return }
      }
      setAiAdv({ status: 'error', error: '分析超时（超过 4 分钟），请稍后重试' })
    } catch (e: any) { setAiAdv({ status: 'error', error: e?.message || 'AI 分析请求失败' }) }
  }, [funds, activeCode, etfMap])

  const loadStrategy = useCallback(async () => {
    try {
      const j = await req<{ content: string; updated_at: string | null; is_default: boolean }>('/strategy')
      setStrategyText(j.content || '')
      setStrategyMeta({ updated_at: j.updated_at ?? null, is_default: !!j.is_default })
      setStrategyDirty(false)
    } catch { /* ignore */ }
  }, [])

  const saveStrategy = async () => {
    if (!strategyText.trim()) { toast('策略内容不能为空'); return }
    setStrategySaving(true)
    try {
      const j = await req<{ content: string; updated_at: string | null; is_default: boolean }>('/strategy', { method: 'POST', body: JSON.stringify({ content: strategyText }) })
      setStrategyText(j.content || strategyText)
      setStrategyMeta({ updated_at: j.updated_at ?? null, is_default: !!j.is_default })
      setStrategyDirty(false)
      toast('策略已保存，下次运行 dsh 内核会带上这份策略')
    } catch (e: any) { toast(`保存策略失败：${e.message}`) } finally { setStrategySaving(false) }
  }

  const loadTech = useCallback(async () => {
    try {
      const j = await req<{ items: Record<string, any>[] }>('/etf-tech')
      const m: Record<string, any> = {}
      for (const it of j.items || []) m[it.fund_code] = it
      setTechMap(m)
    } catch { /* ignore */ }
  }, [])

  const loadCharts = useCallback(async () => {
    await Promise.all([loadStrategy(), loadEtfMap(), loadTech()])
  }, [loadStrategy, loadEtfMap, loadTech])

  const loadAll = useCallback(async (manual = false) => {
    setLoading(true)
    await Promise.all([loadIndices(), loadFunds(), loadSnaps(), loadAdvices(), loadDshStatus(), loadCharts()])
    setLoading(false)
    if (manual) toast('已刷新')
  }, [loadIndices, loadFunds, loadSnaps, loadAdvices, loadDshStatus, loadCharts, toast])

  useEffect(() => { void loadAll() }, [loadAll])
  useEffect(() => { void loadAdvices() }, [advDate, loadAdvices])
  useEffect(() => {
    const t = window.setInterval(() => { if (document.visibilityState === 'visible') void loadIndices() }, 60000)
    return () => window.clearInterval(t)
  }, [loadIndices])

  const selectFund = useCallback(async (code: string) => {
    setActiveCode(code)
    setHistMeta('加载中…')
    try {
      const j = await req<{ history: NavPoint[]; src: string; warning?: string }>(`/history?code=${code}&size=400`)
      setHistory(j.history || [])
      setHistMeta(`${j.src === 'local' ? '本地净值记录' : '东方财富净值'} · 共 ${(j.history || []).length} 条${j.warning ? ` · ${j.warning}` : ''}`)
    } catch (e: any) { setHistory([]); setHistMeta(`加载失败：${e.message}`) }
    // 场内参考 K 线：用映射表里的 ETF 代码（没有则清空，页面可手动指定）
    let m = etfMap
    if (!m[code]) m = await loadEtfMap()
    const etf = m[code]?.etf_code || ''
    setMapInput(etf)
    setIntradayDay(0)
    void fetchIntraday(etf)
    await fetchKline(etf)
  }, [etfMap, loadEtfMap, fetchKline, fetchIntraday])

  const saveEtfMap = async (etfCode: string) => {
    if (!activeCode) return
    try {
      const j = await req<{ etf_code: string; etf_name?: string; source: string }>('/etf-map', { method: 'POST', body: JSON.stringify({ fund_code: activeCode, etf_code: etfCode.trim() }) })
      toast(j.etf_code ? `已设为场内参考：${j.etf_name || ''}（${j.etf_code}）` : '已清除手动映射，恢复自动匹配')
      const m = await loadEtfMap(true)
      const next = m[activeCode]?.etf_code || ''
      setMapInput(next)
      setIntradayDay(0)
      void fetchIntraday(next)
      await fetchKline(next)
    } catch (e: any) { toast(`设置失败：${e.message}`) }
  }

  const onCodeInput = (v: string) => {
    setFCode(v); setFName('')
    if (sugTimer.current) window.clearTimeout(sugTimer.current)
    const q = v.trim()
    if (!q) { setSug([]); return }
    sugTimer.current = window.setTimeout(async () => {
      try {
        const j = await req<{ items: { code: string; name: string; type?: string; company?: string }[] }>(`/search?q=${encodeURIComponent(q)}`)
        setSug(j.items || [])
      } catch { setSug([]) }
    }, 260)
  }

  const saveFund = async () => {
    const code = fCode.trim()
    if (!/^\d{6}$/.test(code)) { toast('请输入 6 位基金代码，或从搜索结果里选择'); return }
    try {
      const j = await req<{ action: string; name: string }>('/funds', {
        method: 'POST',
        body: JSON.stringify({ code, name: fName || undefined, shares: Number(fShares || 0), cost: Number(fCost || 0), note: fNote.trim(), watch: fWatch }),
      })
      toast(`${j.action === 'updated' ? '已更新' : '已添加'}：${j.name || code}`)
      setFCode(''); setFName(''); setFShares(''); setFCost(''); setFNote(''); setFWatch(false); setSug([])
      await loadFunds()
      await loadEtfMap()
    } catch (e: any) { toast(`保存失败：${e.message}`) }
  }

  const editFund = (f: FundRow) => {
    setFCode(f.code); setFName(f.name); setFShares(String(f.shares)); setFCost(String(f.cost)); setFNote(f.note || ''); setFWatch(!!f.watch)
  }

  const delFund = async (f: FundRow) => {
    if (!window.confirm(`确认删除自选 ${f.name}（${f.code}）？`)) return
    try {
      await req('/funds/delete', { method: 'POST', body: JSON.stringify({ code: f.code }) })
      toast('已删除'); if (activeCode === f.code) { setActiveCode(null); setHistory([]) }
      await loadFunds()
    } catch (e: any) { toast(`删除失败：${e.message}`) }
  }

  const saveSnapshot = async () => {
    try {
      const j = await req<{ date: string; indices: unknown[]; funds: unknown[] }>('/snapshot', { method: 'POST', body: '{}' })
      toast(`已存档 ${j.date} 快照：${j.indices.length} 个指数、${j.funds.length} 只基金`)
      await loadSnaps(j.date)
    } catch (e: any) { toast(`存档失败：${e.message}`) }
  }

  const saveAdvice = async () => {
    if (!aContent.trim()) { toast('请填写正文'); return }
    try {
      const j = await req<{ id: number }>('/advices', {
        method: 'POST',
        body: JSON.stringify({ agent: aAgent, role: aRole.trim(), title: aTitle.trim(), content: aContent.trim() }),
      })
      toast(`已保存（#${j.id}）`); setATitle(''); setARole(''); setAContent(''); setAdvDate('')
      await loadAdvices()
    } catch (e: any) { toast(`保存失败：${e.message}`) }
  }

  const delAdvice = async (a: Advice) => {
    if (!window.confirm('删除这条建议？')) return
    try { await req('/advices/delete', { method: 'POST', body: JSON.stringify({ id: a.id }) }); await loadAdvices(); toast('已删除') }
    catch (e: any) { toast(`删除失败：${e.message}`) }
  }

  const setAdviceStatus = async (a: Advice, status: 'pending' | 'adopted' | 'ignored' | 'executed') => {
    try {
      await req('/advices/status', { method: 'POST', body: JSON.stringify({ id: a.id, status }) })
      const label = { pending: '待定', adopted: '已采纳', ignored: '已忽略', executed: '已执行(手工)' }[status]
      toast(`建议 #${a.id} 已标记为「${label}」`)
      await loadAdvices()
    } catch (e: any) { toast(`标记失败：${e.message}`) }
  }

  const runRebalancePreview = async () => {
    const changes = rebRows
      .filter(r => r.code && Number(r.amount) !== 0 && !Number.isNaN(Number(r.amount)))
      .map(r => ({ code: r.code, delta_amount: Number(r.amount) }))
    if (changes.length === 0) { toast('请选择基金并填写金额（正数=买入，负数=卖出，单位元）'); return }
    setRebBusy(true); setRebResult(null)
    try {
      const j = await req<any>('/rebalance/preview', { method: 'POST', body: JSON.stringify({ changes }) })
      setRebResult(j)
    } catch (e: any) { toast(`测算失败：${e.message}`) } finally { setRebBusy(false) }
  }

  const runDsh = async () => {
    if (dshRunning) return
    const experts = Object.keys(dshPicked).filter(k => dshPicked[k])
    if (experts.length === 0) { toast('至少选择一位专家'); return }
    setDshRunning(true)
    setDshResult(null)
    setDshStage('提交任务…')
    try {
      // 异步任务 + 轮询：一次研判 60~120 秒，不再用一个长请求等结果（浏览器/代理会判「请求超时」）
      const res = await fetch(`${API}/dsh/run`, {
        method: 'POST', credentials: 'include',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ question: dshQuestion.trim(), experts, save_advice: true }),
      })
      const start = await res.json().catch(() => null)
      if (!start?.job_id) throw new Error(start?.detail || start?.error || `${res.status} ${res.statusText}`)
      const jobId = start.job_id as string
      const deadline = Date.now() + 10 * 60 * 1000
      let finalJob: DshRun | null = null
      while (Date.now() < deadline) {
        await new Promise(r => window.setTimeout(r, 1500))
        const r2 = await fetch(`${API}/dsh/run/${jobId}`, { credentials: 'include' })
        const j2 = await r2.json().catch(() => null)
        if (!r2.ok || !j2 || j2.ok === false) throw new Error(j2?.error || j2?.detail || `${r2.status} ${r2.statusText}`)
        if (j2.stage) setDshStage(j2.stage)
        if (Array.isArray(j2.tool_calls) && j2.tool_calls.length) {
          setDshResult({ status: 'running', tool_calls: j2.tool_calls, created_at: j2.created_at })
        }
        if (j2.status && j2.status !== 'running') { finalJob = j2 as DshRun; break }
      }
      if (!finalJob) throw new Error('等待超过 10 分钟仍未完成，请稍后查看后端日志或运行记录')
      setDshResult(finalJob)
      if (finalJob.status === 'ok') {
        toast('dsh 内核研判完成，已写入今日调仓建议')
        await loadAdvices()
      } else {
        toast(`dsh 运行未成功：${finalJob.error || finalJob.status || '未知错误'}`)
      }
    } catch (e: any) {
      setDshResult({ status: 'error', error: e?.message || '网络异常' })
      toast(`dsh 运行失败：${e?.message || '网络异常'}`)
    } finally {
      setDshRunning(false)
      setDshStage('')
    }
  }

  const activeFund = useMemo(() => funds.find(f => f.code === activeCode) || null, [funds, activeCode])
  const visibleHistory = useMemo(() => history.slice(-range), [history, range])

  return (
    <div className="flex h-full flex-col overflow-hidden">
      <PageHeader
        title="基金工作台"
        subtitle="自选基金 · 每日市场快照 · 投研 Agent 调仓建议（数据：腾讯行情 / 东方财富，仅供参考不构成投资建议）"
        right={(
          <div className="flex items-center gap-2">
            <span className="hidden text-[11px] text-muted md:inline">{fetchedAt ? `更新于 ${fetchedAt}` : ''}</span>
            <button onClick={() => void loadAll(true)} disabled={loading} className="rounded-btn border border-border px-3 py-1.5 text-xs hover:border-accent/40 disabled:opacity-50">{loading ? '加载中…' : '刷新行情'}</button>
            <button onClick={() => void saveSnapshot()} className="rounded-btn bg-accent px-3 py-1.5 text-xs font-medium text-white hover:bg-accent/90">存档今日快照</button>
          </div>
        )}
      />

      <div className="flex-1 space-y-3 overflow-auto p-4">
        {/* 指数卡片 */}
        <div className="grid grid-cols-2 gap-2 md:grid-cols-4 xl:grid-cols-8">
          {indices.length === 0 && <div className="col-span-full py-4 text-center text-xs text-muted">指数行情加载中或暂不可用</div>}
          {indices.map(x => (
            <div key={x.code} className="relative overflow-hidden rounded-card border border-border bg-surface px-3 py-2">
              <div className="flex justify-between text-[11px] text-muted"><span>{x.name}</span><span>{x.code.slice(2)}</span></div>
              <div className={cn('font-mono text-lg font-semibold', upDown(x.pct))}>{fmt(x.price)}</div>
              <div className={cn('flex gap-2 font-mono text-[11.5px]', upDown(x.pct))}><span>{sign(x.change)}</span><span>{sign(x.pct)}%</span></div>
              <div className="mt-0.5 text-[10.5px] text-muted">成交 {fmtAmt(x.amount_wan)}</div>
              <Sparkline values={(recent[x.code] || []).map(p => p.close)} up={x.pct == null ? null : x.pct > 0} />
            </div>
          ))}
        </div>

        {/* 汇总（含现金，口径对齐 market-app 账本） */}
        <div className="grid grid-cols-2 gap-2 md:grid-cols-4 xl:grid-cols-7">
          {[
            { k: '总资产（含现金）', v: fmtMoney(summary?.total_assets), c: '', sub: '' },
            { k: '持仓市值', v: fmtMoney(summary?.total_market_value), c: '', sub: '' },
            {
              k: '当日盈亏',
              v: summary?.total_day_pnl == null ? '—' : fmtMoney(summary.total_day_pnl),
              c: upDown(summary?.total_day_pnl),
              sub: summary ? `${summary.total_day_pnl_pct == null ? '' : `${sign(summary.total_day_pnl_pct)}% · `}已覆盖 ${summary.day_pnl_covered ?? 0}/${summary.count} 只${(summary.day_pnl_estimated_count || 0) > 0 ? `（${summary.day_pnl_estimated_count} 只估算）` : ''}` : '',
            },
            { k: '现金', v: `${fmtMoney(summary?.cash_amount)}${summary?.cash_pct != null ? ` · ${fmt(summary.cash_pct, 1)}%` : ''}`, c: '', sub: '' },
            { k: '浮动盈亏', v: fmtMoney(summary?.total_pnl), c: upDown(summary?.total_pnl), sub: '' },
            { k: '累计收益率', v: summary?.total_pnl_pct == null ? '—' : `${sign(summary.total_pnl_pct)}%`, c: upDown(summary?.total_pnl_pct), sub: '' },
            { k: '自选数量 / 仓位', v: `${summary?.count ?? '—'} 只${summary?.invested_pct != null ? ` · ${fmt(summary.invested_pct, 1)}%` : ''}`, c: '', sub: '' },
          ].map(s => (
            <div key={s.k} className="rounded-card border border-border bg-surface px-3 py-2" title={s.k === '当日盈亏' ? '口径：场内现价 > 今日已公布净值 > 盘中估值 > 映射场内 ETF 涨跌估算；未覆盖的场外基金待当晚净值公布后更新' : undefined}>
              <div className="text-[11px] text-muted">{s.k}</div>
              <div className={cn('font-mono text-lg font-semibold', s.c)}>{s.v}</div>
              {s.sub && <div className="truncate text-[10.5px] text-muted">{s.sub}</div>}
            </div>
          ))}
        </div>

        {/* 篮子配置 vs 目标方案 */}
        {baskets.length > 0 && (
          <section className="rounded-card border border-border bg-surface">
            <div className="flex flex-wrap items-center justify-between gap-2 border-b border-border px-4 py-2.5">
              <h2 className="text-sm font-semibold">六篮子配置 vs 目标方案 {profile?.plan?.name || ''} <span className="ml-1 text-[11px] font-normal text-muted">（含现金总资产口径，仅持仓占比）</span></h2>
              <span className="text-[11px] text-muted">{profile?.source ? `${profile.source} · as_of ${profile.as_of || ''}` : ''}</span>
            </div>
            <div className="overflow-auto">
              <table className="w-full text-xs">
                <thead>
                  <tr className="border-b border-border text-[11px] text-muted">
                    <th className="px-3 py-1.5 text-left font-normal">篮子</th>
                    <th className="px-2 py-1.5 text-right font-normal">当前市值</th>
                    <th className="px-2 py-1.5 text-right font-normal">当前占比</th>
                    <th className="px-2 py-1.5 text-right font-normal">目标占比</th>
                    <th className="px-2 py-1.5 text-right font-normal">偏离</th>
                    <th className="px-3 py-1.5 text-left font-normal">状态</th>
                  </tr>
                </thead>
                <tbody>
                  {baskets.map(b => {
                    const diff = b.diff_pt
                    const state = b.is_watch ? '观察仓' : diff == null ? '—' : Math.abs(diff) <= 3 ? '均衡' : diff > 0 ? '超配' : '低配'
                    const stateCls = state === '观察仓' ? 'bg-violet-500/15 text-violet-400' : state === '超配' ? 'bg-amber-500/15 text-amber-500' : state === '低配' ? 'bg-sky-500/15 text-sky-400' : state === '均衡' ? 'bg-emerald-500/15 text-emerald-500' : 'bg-elevated text-muted'
                    return (
                      <tr key={b.group} className="border-b border-border/50">
                        <td className="px-3 py-1.5 text-foreground">{b.group}</td>
                        <td className="px-2 py-1.5 text-right font-mono">{fmtMoney(b.amount)}</td>
                        <td className="px-2 py-1.5 text-right font-mono">{b.actual_pct == null ? '—' : `${fmt(b.actual_pct, 1)}%`}</td>
                        <td className="px-2 py-1.5 text-right font-mono text-muted">{b.target_pct == null ? '—' : `${fmt(b.target_pct, 1)}%`}</td>
                        <td className={cn('px-2 py-1.5 text-right font-mono', diff == null || diff === 0 ? 'text-muted' : diff > 0 ? 'text-amber-500' : 'text-sky-400')}>{diff == null ? '—' : `${sign(diff, 1)}pt`}</td>
                        <td className="px-3 py-1.5"><span className={cn('rounded-full px-2 py-0.5 text-[10.5px]', stateCls)}>{state}</span></td>
                      </tr>
                    )
                  })}
                </tbody>
              </table>
            </div>
            <div className="px-3 py-1.5 text-[11px] text-muted">偏离 = 当前占比 − 目标占比（目标为 N1 归一化：债/固收+ 31.8% · 红利 22.7% · 黄金 13.6% · 美股 13.6% · 宽基 9.1% · 卫星 9.1%，卫星档含半导体设备与卫星创新药）；|偏离| ≤ 3pt 视为均衡，仅供参考。标为「观察仓」的基金单列，不参与目标偏离计算。</div>
          </section>
        )}

        <div className="grid grid-cols-1 gap-3 xl:grid-cols-[minmax(0,1.65fr)_minmax(0,1fr)]">
          <div className="space-y-3">
            {/* 自选基金 */}
            <section className="rounded-card border border-border bg-surface">
              <div className="flex items-center justify-between border-b border-border px-4 py-2.5">
                <h2 className="text-sm font-semibold">我的自选基金 <span className="ml-1 text-[11px] font-normal text-muted">{funds.length ? `（${funds.length} 只${summary?.watch_count ? ` · 观察仓 ${summary.watch_count} 只` : ''}）` : ''}</span></h2>
                <span className="text-[11px] text-muted">场外按最新净值 · 场内 ETF/LOF 按实时现价 · 当日盈亏「估」= 按映射场内 ETF 涨跌估算，待净值公布后为准</span>
              </div>
              <div className="overflow-auto">
                <table className="w-full text-xs">
                  <thead>
                    <tr className="border-b border-border text-[11px] text-muted">
                      <th className="px-3 py-2 text-left font-normal">基金 / 代码</th>
                      <th className="px-2 py-2 text-left font-normal">类型</th>
                      <th className="px-2 py-2 text-left font-normal">篮子</th>
                      <th className="px-2 py-2 text-right font-normal">持有份额</th>
                      <th className="px-2 py-2 text-right font-normal">成本价</th>
                      <th className="px-2 py-2 text-right font-normal">最新净值 / 现价</th>
                      <th className="px-2 py-2 text-right font-normal">净值日</th>
                      <th className="px-2 py-2 text-right font-normal">当日涨跌</th>
                      <th className="px-2 py-2 text-right font-normal">当日盈亏</th>
                      <th className="px-2 py-2 text-right font-normal">市值</th>
                      <th className="px-2 py-2 text-right font-normal">浮动盈亏</th>
                      <th className="px-2 py-2 text-right font-normal">收益率</th>
                      <th className="px-2 py-2 text-right font-normal">仓位</th>
                      <th className="px-2 py-2 text-right font-normal">操作</th>
                    </tr>
                  </thead>
                  <tbody>
                    {funds.length === 0 && (
                      <tr><td colSpan={14} className="px-3 py-8 text-center text-muted">还没有关注的基金，在下方输入代码或名称添加第一只。</td></tr>
                    )}
                    {funds.map(f => {
                      const pctDay = f.category === 'etf' && f.price_pct != null ? f.price_pct : (f.est_pct ?? f.nav_pct)
                      const tag = f.price_src === '场内现价' ? '现价' : (f.est_nav ? '估算' : '净值')
                      return (
                        <tr key={f.code} onClick={() => void selectFund(f.code)} className={cn('cursor-pointer border-b border-border/50 hover:bg-elevated/40', activeCode === f.code && 'bg-accent/10')}>
                          <td className="px-3 py-2">
                            <div className="font-medium text-foreground">{f.name}</div>
                            <div className="font-mono text-[11px] text-muted">{f.code}</div>
                          </td>
                          <td className="px-2 py-2">
                            <span className={cn('rounded px-1.5 py-0.5 text-[10.5px]', f.category === 'etf' ? 'bg-sky-500/15 text-sky-400' : 'bg-violet-500/15 text-violet-400')}>{f.category === 'etf' ? '场内' : '场外'}</span>
                            {f.watch && <span className="ml-1 rounded bg-fuchsia-500/15 px-1.5 py-0.5 text-[10.5px] text-fuchsia-400">观察仓</span>}
                          </td>
                          <td className="px-2 py-2 text-[11px] text-muted" title={f.note || ''}>{f.basket || '—'}</td>
                          <td className="px-2 py-2 text-right font-mono">{fmt(f.shares)}</td>
                          <td className="px-2 py-2 text-right font-mono">{fmt(f.cost, 4)}</td>
                          <td className="px-2 py-2 text-right font-mono">{f.price == null ? <span className="text-muted">[缺失]</span> : <>{fmt(f.price, 4)} <span className="text-[10.5px] text-muted">{tag}</span></>}</td>
                          <td className="px-2 py-2 text-right font-mono text-[11px] text-muted">{f.price_date || '—'}</td>
                          <td className={cn('px-2 py-2 text-right font-mono', upDown(pctDay))}>{pctDay == null ? '—' : `${sign(pctDay)}%`}</td>
                          <td className={cn('px-2 py-2 text-right font-mono', upDown(f.day_pnl))} title={f.day_pnl_src ? `${f.day_pnl_src} · ${f.day_pnl_date || ''}` : '待今日净值公布'}>
                            {f.day_pnl == null ? <span className="text-muted">—</span> : <>{fmtMoney(f.day_pnl)}{f.day_pnl_estimated && <span className="ml-0.5 text-[10px] text-muted">估</span>}</>}
                          </td>
                          <td className="px-2 py-2 text-right font-mono">{fmtMoney(f.market_value)}</td>
                          <td className={cn('px-2 py-2 text-right font-mono', upDown(f.pnl))}>{fmtMoney(f.pnl)}</td>
                          <td className={cn('px-2 py-2 text-right font-mono', upDown(f.pnl_pct))}>{f.pnl_pct == null ? '—' : `${sign(f.pnl_pct)}%`}</td>
                          <td className="px-2 py-2 text-right font-mono text-muted">{f.weight == null ? '—' : `${fmt(f.weight, 1)}%`}</td>
                          <td className="px-2 py-2 text-right whitespace-nowrap">
                            <button onClick={e => { e.stopPropagation(); editFund(f) }} className="rounded-btn border border-border px-1.5 py-0.5 text-[11px] hover:border-accent/40">编辑</button>
                            <button onClick={e => { e.stopPropagation(); void delFund(f) }} className="ml-1 rounded-btn border border-border px-1.5 py-0.5 text-[11px] text-muted hover:text-bear">删除</button>
                          </td>
                        </tr>
                      )
                    })}
                  </tbody>
                </table>
              </div>
              {/* 添加表单 */}
              <div className="grid grid-cols-1 items-end gap-2 border-t border-border p-3 md:grid-cols-[1.5fr_1fr_1fr_1.3fr_auto_auto]">
                <div className="relative">
                  <label className="text-[11px] text-muted">基金代码 / 名称（自动搜索）</label>
                  <input value={fCode} onChange={e => onCodeInput(e.target.value)} placeholder="如 161725 或输入“沪深300”" className="mt-1 w-full rounded-btn border border-border bg-base px-3 py-1.5 text-sm outline-none focus:border-accent/50" />
                  {sug.length > 0 && (
                    <div className="absolute left-0 right-0 top-full z-30 mt-1 max-h-60 overflow-auto rounded-btn border border-border bg-surface shadow-lg">
                      {sug.map(it => (
                        <button key={it.code} onMouseDown={e => { e.preventDefault(); setFCode(it.code); setFName(it.name); setSug([]) }} className="block w-full px-3 py-1.5 text-left text-xs hover:bg-elevated">
                          <b>{it.name}</b><span className="ml-1.5 text-muted">{it.code}{it.type ? ` · ${it.type}` : ''}{it.company ? ` · ${it.company}` : ''}</span>
                        </button>
                      ))}
                    </div>
                  )}
                </div>
                <div><label className="text-[11px] text-muted">持有份额</label><input value={fShares} onChange={e => setFShares(e.target.value)} type="number" min="0" step="0.01" placeholder="0" className="mt-1 w-full rounded-btn border border-border bg-base px-3 py-1.5 font-mono text-sm outline-none focus:border-accent/50" /></div>
                <div><label className="text-[11px] text-muted">成本价（元/份）</label><input value={fCost} onChange={e => setFCost(e.target.value)} type="number" min="0" step="0.0001" placeholder="0" className="mt-1 w-full rounded-btn border border-border bg-base px-3 py-1.5 font-mono text-sm outline-none focus:border-accent/50" /></div>
                <div><label className="text-[11px] text-muted">备注</label><input value={fNote} onChange={e => setFNote(e.target.value)} placeholder="选填" className="mt-1 w-full rounded-btn border border-border bg-base px-3 py-1.5 text-sm outline-none focus:border-accent/50" /></div>
                <label className="flex cursor-pointer items-center gap-1.5 pb-2 text-xs text-secondary" title="观察仓只跟踪/小仓试水，单列不参与六篮子目标偏离">
                  <input type="checkbox" checked={fWatch} onChange={e => setFWatch(e.target.checked)} className="accent-violet-500" />观察仓
                </label>
                <button onClick={() => void saveFund()} className="rounded-btn bg-accent px-4 py-1.5 text-sm font-medium text-white hover:bg-accent/90">保存到自选</button>
              </div>
              <div className="px-3 pb-3 text-[11px] text-muted">同一代码再次保存即为编辑份额与成本；份额/成本不清楚可填 0 仅跟踪净值；勾选「观察仓」后该基金单列在篮子表「观察仓」行，不算目标偏离。</div>
            </section>

            {/* 净值 / 场内 K 线 */}
            <section className="rounded-card border border-border bg-surface p-4">
              <div className="mb-2 flex flex-wrap items-center justify-between gap-2">
                <div>
                  <div className="text-sm font-semibold">{activeFund ? `${activeFund.name} · ${chartTab === 'kline' ? '对应场内 ETF 日K线' : chartTab === 'intraday' ? '对应场内 ETF 当日分时' : '单位净值走势'}` : '基金走势'}</div>
                  <div className="text-[11px] text-muted">{activeFund ? (chartTab === 'kline' ? '前复权日K · MA5/10/20 · 成交量 · 盘中含今日实时K线（场内参考，非场外净值）' : chartTab === 'intraday' ? '当日 1 分钟分时 · 价格/均价 · 分钟成交量 · 可切 5 分钟 K 线 · 可回看近 5 个交易日（场内参考，非场外净值）' : histMeta) : '点击上表任意一行查看'}</div>
                </div>
                <div className="flex flex-wrap items-center gap-2">
                  <div className="inline-flex overflow-hidden rounded-btn border border-border">
                    {[{ k: 'nav' as const, l: '场外净值' }, { k: 'intraday' as const, l: '当日分时' }, { k: 'kline' as const, l: '场内K线' }].map(t => (
                      <button key={t.k} onClick={() => setChartTab(t.k)} className={cn('px-2.5 py-1 text-[11px]', chartTab === t.k ? 'bg-accent text-white' : 'text-secondary hover:bg-elevated')}>{t.l}</button>
                    ))}
                  </div>
                  {chartTab === 'kline' && (
                    <button
                      onClick={() => void runAiAdvice()}
                      disabled={aiAdv?.status === 'running'}
                      className="inline-flex items-center gap-1 rounded-btn border border-amber-500/50 bg-amber-500/10 px-2.5 py-1 text-[11px] font-medium text-amber-400 hover:bg-amber-500/20 disabled:opacity-60"
                      title="根据当前实时行情 + 日K量价 + 技术指标，由 dsh 内核从股票技术层面给建议（仅供参考）"
                    >{aiAdv?.status === 'running' ? 'AI 分析中…' : '✦ AI 技术建议'}</button>
                  )}
                  {chartTab !== 'intraday' && <div className="inline-flex overflow-hidden rounded-btn border border-border">
                    {[{ n: 30, l: '近1月' }, { n: 90, l: '近3月' }, { n: 180, l: '近半年' }, { n: 365, l: '近1年' }].map(r => (
                      <button key={r.n} onClick={() => setRange(r.n)} className={cn('px-2.5 py-1 text-[11px]', range === r.n ? 'bg-accent text-white' : 'text-secondary hover:bg-elevated')}>{r.l}</button>
                    ))}
                  </div>}
                </div>
              </div>
              {chartTab === 'nav' && <NavChart points={visibleHistory} cost={activeFund?.cost || 0} />}
              {chartTab === 'intraday' && (
                activeFund ? (() => {
                  const mp = etfMap[activeFund.code]
                  if (!mp?.etf_code) return <div className="py-14 text-center text-xs text-muted">未匹配场内参考 ETF：请先在「场内K线」页签填一个 ETF 代码（如 510310、515180）作为分时参考。</div>
                  const days = intraday?.days || []
                  const sel = days[Math.min(intradayDay, Math.max(0, days.length - 1))]
                  const pts = sel?.points || []
                  const last = pts[pts.length - 1]
                  const pc = sel?.prev_close ?? null
                  const rt = sel?.is_today ? intraday?.realtime : null
                  const hi = pts.length ? Math.max(...pts.map(p => p.price)) : null
                  const lo = pts.length ? Math.min(...pts.map(p => p.price)) : null
                  const cumVol = last?.cum_vol ?? null
                  const cumAmt = last?.cum_amount ?? null
                  const amp = pc && hi != null && lo != null ? ((hi - lo) / pc) * 100 : null
                  const pctLast = last && pc ? ((last.price - pc) / pc) * 100 : null
                  const cells: [string, string, string][] = [
                    ['现价', last ? fmt(last.price, 3) : '—', last && pc ? upDown(last.price - pc) : ''],
                    ['涨跌幅', pctLast == null ? '—' : `${sign(pctLast)}%`, upDown(pctLast)],
                    ['均价', last?.avg == null ? '—' : fmt(last.avg, 4), ''],
                    ['今开', fmt(rt?.open || pts[0]?.price || null, 3), ''],
                    ['最高', fmt(hi, 3), 'text-rose-400'],
                    ['最低', fmt(lo, 3), 'text-emerald-500'],
                    ['昨收', fmt(pc, 3), ''],
                    ['振幅', amp == null ? '—' : `${fmt(amp, 2)}%`, ''],
                    ['成交量', cumVol == null ? '—' : `${fmt(cumVol / 10000, 2)}万手`, ''],
                    ['成交额', cumAmt == null ? '—' : `${fmt(cumAmt / 1e8, 2)}亿`, ''],
                    ['换手', rt?.turnover ? `${fmt(rt.turnover, 2)}%` : '—', ''],
                    ['时间', rt?.raw_time ? `${String(rt.raw_time).slice(8, 10)}:${String(rt.raw_time).slice(10, 12)}:${String(rt.raw_time).slice(12, 14)}` : (last?.t || '—'), ''],
                  ]
                  return (
                    <>
                      <div className="mb-2 flex flex-wrap items-center gap-x-2 gap-y-1 text-[11px]">
                        <span className="text-muted">对应场内参考：</span>
                        <b className="text-foreground">{mp.etf_name || intraday?.name || ''} <span className="font-mono">{mp.etf_code}</span></b>
                        {sel && <span className={cn('rounded px-1.5 py-0.5 text-[10px]', sel.is_today ? 'bg-amber-500/15 text-amber-400' : 'bg-elevated text-muted')}>{sel.is_today ? `今日 ${sel.date}` : `${sel.date}（历史）`}</span>}
                        <span className="ml-auto flex items-center gap-1">
                          {days.map((d, i) => (
                            <button key={d.date} onClick={() => setIntradayDay(i)} className={cn('rounded-btn border px-1.5 py-0.5 text-[10.5px]', i === Math.min(intradayDay, Math.max(0, days.length - 1)) ? 'border-accent/60 bg-accent/15 text-accent' : 'border-border text-muted hover:border-accent/40')}>{d.is_today ? '今日' : d.date.slice(5)}</button>
                          ))}
                        </span>
                        <span className="inline-flex overflow-hidden rounded-btn border border-border">
                          {[{ k: 'line' as const, l: '分时' }, { k: 'm5' as const, l: '5分钟K' }].map(t => (
                            <button key={t.k} onClick={() => setIntradayMode(t.k)} className={cn('px-2 py-0.5 text-[10.5px]', intradayMode === t.k ? 'bg-accent text-white' : 'text-secondary hover:bg-elevated')}>{t.l}</button>
                          ))}
                        </span>
                        <button onClick={() => void fetchIntraday(mp.etf_code)} className="rounded border border-border px-1.5 py-0.5 text-[10.5px] text-muted hover:border-accent/40 hover:text-accent">刷新</button>
                      </div>
                      <div className="mb-2 grid grid-cols-3 gap-1.5 sm:grid-cols-6 xl:grid-cols-12">
                        {cells.map(c => (
                          <div key={c[0]} className="rounded-btn border border-border bg-base/40 px-2 py-1">
                            <div className="text-[10px] text-muted">{c[0]}</div>
                            <div className={cn('font-mono text-[12.5px] font-semibold text-foreground', c[2])}>{c[1]}</div>
                          </div>
                        ))}
                      </div>
                      {intradayLoading && <div className="py-14 text-center text-xs text-muted">分时加载中…</div>}
                      {!intradayLoading && intradayErr && <div className="py-14 text-center text-xs text-bear">{intradayErr}</div>}
                      {!intradayLoading && !intradayErr && pts.length > 0 && <IntradayChart points={pts} prevClose={pc} mode={intradayMode} />}
                      {!intradayLoading && !intradayErr && pts.length === 0 && !intraday && <div className="py-14 text-center text-xs text-muted">暂无分时数据</div>}
                      {pts.length > 0 && (
                        <div className="mt-1 flex flex-wrap items-center justify-between gap-2 text-[10.5px] text-muted">
                          <span>{intradayMode === 'line' ? '1 分钟分时：红线为价格、橙线为均价、灰虚线为昨收；下方为每分钟成交量。' : '5 分钟 K 线：由当日 1 分钟数据聚合（开/高/低/收/量）。'} 数据：腾讯分时{intradayAt ? ` · 拉取 ${intradayAt}` : ''} · 交易时段每20秒自动刷新</span>
                          <span>场内参考，非场外净值；分时与5分钟K来自免费行情，可能有 1 分钟左右延迟，仅供参考不构成投资建议</span>
                        </div>
                      )}
                    </>
                  )
                })() : <div className="py-14 text-center text-xs text-muted">点击上表任意一行查看</div>
              )}
              {chartTab === 'kline' && (
                activeFund ? (() => {
                  const mp = etfMap[activeFund.code]
                  return (
                    <>
                      <div className="mb-2 flex flex-wrap items-center gap-x-2 gap-y-1 text-[11px]">
                        <span className="text-muted">对应场内参考：</span>
                        {mp?.etf_code
                          ? <b className="text-foreground">{mp.etf_name || ''} <span className="font-mono">{mp.etf_code}</span></b>
                          : <span className="text-muted">未自动匹配（债券/主动/QDII 等没有同指数 ETF）</span>}
                        {mp?.source === 'manual' && <span className="rounded bg-accent/15 px-1.5 py-0.5 text-[10px] text-accent">手动指定</span>}
                        {mp?.source === 'auto' && mp?.tracked_index && <span className="text-muted">跟踪 {mp.tracked_index}{mp.note ? ` · ${mp.note}` : ''}</span>}
                        <span className="ml-auto inline-flex items-center gap-1">
                          <input value={mapInput} onChange={e => setMapInput(e.target.value)} placeholder="场内代码 如 515180" className="w-[132px] rounded-btn border border-border bg-base px-2 py-0.5 font-mono text-[11px] outline-none focus:border-accent/50" />
                          <button onClick={() => void saveEtfMap(mapInput)} className="rounded-btn border border-border px-2 py-0.5 text-[11px] hover:border-accent/40">设为参考</button>
                          {mp?.source === 'manual' && <button onClick={() => void saveEtfMap('')} className="rounded-btn border border-border px-2 py-0.5 text-[11px] text-muted hover:text-accent">恢复自动</button>}
                        </span>
                      </div>
                      {(() => {
                        const baseTc = techMap[activeFund.code]
                        const tc = (klineTech && klineTech._code === baseTc?.etf_code) ? klineTech : baseTc
                        if (!tc || tc.last == null) return null
                        const mac = tc.macd || {}
                        const chips: [string, string, string][] = [
                          ['均线', tc.ma_align || '—', tc.ma_align === '多头排列' ? 'bg-rose-500/15 text-rose-400' : tc.ma_align === '空头排列' ? 'bg-emerald-500/15 text-emerald-500' : 'bg-elevated text-muted'],
                          ['RSI14', tc.rsi14 == null ? '—' : `${fmt(tc.rsi14, 1)}`, (tc.rsi14 ?? 50) >= 70 ? 'bg-amber-500/15 text-amber-500' : (tc.rsi14 ?? 50) <= 30 ? 'bg-sky-500/15 text-sky-400' : 'bg-elevated text-secondary'],
                          ['MACD', mac.dif != null ? `${mac.dif >= mac.dea ? '多头' : '空头'} 柱 ${sign(mac.hist, 3)}` : '—', (mac.dif ?? 0) >= (mac.dea ?? 0) ? 'bg-rose-500/15 text-rose-400' : 'bg-emerald-500/15 text-emerald-500'],
                          ['量比/5日', tc.vol_ratio5 == null ? '—' : fmt(tc.vol_ratio5, 2), 'bg-elevated text-secondary'],
                          ['近20日', tc.ret20 == null ? '—' : `${sign(tc.ret20)}%`, tc.ret20 == null ? 'bg-elevated text-muted' : tc.ret20 > 0 ? 'bg-rose-500/15 text-rose-400' : 'bg-emerald-500/15 text-emerald-500'],
                          ['20日区间', tc.pos20_pct == null ? '—' : `${fmt(tc.pos20_pct, 0)}%`, 'bg-elevated text-secondary'],
                          ['支撑/压力', `${tc.low20 ?? '—'} / ${tc.high20 ?? '—'}`, 'bg-elevated text-secondary'],
                        ]
                        return (
                          <div className="mb-2 flex flex-wrap gap-1" title="日K前复权，盘中含今日实时bar；点击「AI 技术建议」时一并发送给 dsh">
                            {chips.map(c => <span key={c[0]} className={cn('rounded px-1.5 py-0.5 font-mono text-[10.5px]', c[2])}>{c[0]} {c[1]}</span>)}
                          </div>
                        )
                      })()}
                      {klineRt && (
                        <div className="mb-2 flex flex-wrap items-center gap-x-4 gap-y-1 rounded-btn border border-border bg-base/40 px-2.5 py-1.5 text-[11px]">
                          <span className="inline-flex items-center gap-1 font-semibold text-foreground">
                            <span className={cn('inline-block h-1.5 w-1.5 rounded-full', klineLive ? 'animate-pulse bg-amber-400' : 'bg-muted')} />
                            实时 {fmt(klineRt.price, 3)}
                            <span className={upDown(klineRt.pct)}>{sign(klineRt.pct)}%</span>
                            <span className={upDown(klineRt.pct)}>{sign(klineRt.change, 3)}</span>
                          </span>
                          <span className="text-muted">今开 <b className="font-mono text-secondary">{fmt(klineRt.open || null, 3)}</b></span>
                          <span className="text-muted">最高 <b className="font-mono text-rose-400">{fmt(klineRt.high || null, 3)}</b></span>
                          <span className="text-muted">最低 <b className="font-mono text-emerald-500">{fmt(klineRt.low || null, 3)}</b></span>
                          <span className="text-muted">昨收 <b className="font-mono text-secondary">{fmt(klineRt.prev_close, 3)}</b></span>
                          <span className="text-muted">成交量 <b className="font-mono text-secondary">{klineRt.volume ? `${fmt(klineRt.volume / 10000, 2)}万手` : '—'}</b></span>
                          <span className="text-muted">成交额 <b className="font-mono text-secondary">{klineRt.amount_wan ? `${fmt(klineRt.amount_wan / 10000, 2)}亿` : '—'}</b></span>
                          <span className="text-muted">换手 <b className="font-mono text-secondary">{klineRt.turnover ? `${fmt(klineRt.turnover, 2)}%` : '—'}</b></span>
                          <span className="ml-auto text-[10px] text-muted">
                            {klineLive ? '盘中 · 最后一根为今日实时K线' : (klineRt.is_today ? '未开盘 · 显示上一交易日K线' : `非交易日 · 最新行情 ${klineRt.time || ''}`)}
                            {klineAt ? ` · 拉取 ${klineAt}` : ''} · 交易时段每20秒自动刷新
                          </span>
                          <button onClick={() => mp?.etf_code && void fetchKline(mp.etf_code)} className="rounded border border-border px-1.5 py-0.5 text-[10.5px] text-muted hover:border-accent/40 hover:text-accent">刷新</button>
                        </div>
                      )}
                      {aiAdv && (
                        <div className={cn('mb-2 rounded-btn border p-3', aiAdv.status === 'error' ? 'border-bear/40 bg-bear/5' : 'border-amber-500/40 bg-amber-500/5')}>
                          <div className="mb-1 flex items-center justify-between gap-2 text-xs">
                            <b className="text-amber-400">✦ AI 技术建议 · {kline?.name || ''} {kline?.code || ''}{activeFund ? ` · 参考 ${activeFund.name}` : ''}</b>
                            <span className="flex items-center gap-2 text-[10.5px] text-muted">
                              {aiAdv.status === 'ok' && <span>生成于 {aiAdvAt} · 已存入「Agent 建议」待处理</span>}
                              <button onClick={() => setAiAdv(null)} className="hover:text-accent">收起</button>
                            </span>
                          </div>
                          {aiAdv.status === 'running' && <div className="py-2 text-xs text-muted">dsh 内核正在读取实时行情、日K量价与技术指标并生成技术面分析（通常 30–90 秒）…</div>}
                          {aiAdv.status === 'error' && <div className="text-xs text-bear">{aiAdv.error}</div>}
                          {aiAdv.status === 'ok' && <MdLite text={aiAdv.content || ''} />}
                        </div>
                      )}
                      {klineLoading && <div className="py-14 text-center text-xs text-muted">K 线加载中…</div>}
                      {!klineLoading && klineErr && <div className="py-14 text-center text-xs text-bear">{klineErr}</div>}
                      {!klineLoading && !klineErr && kline && kline.klines?.length > 0 && (
                        <>
                          <div className="mb-1 flex items-center gap-3 text-[11px] text-muted">
                            <span>{kline.name}（{kline.code}）</span>
                            <span className="font-mono">最新 {kline.klines[kline.klines.length - 1].date}{kline.klines[kline.klines.length - 1].live ? '（实时）' : ''} 收 {fmt(kline.klines[kline.klines.length - 1].close, 3)}</span>
                            <span className={upDown(kline.klines[kline.klines.length - 1].pct)}>{sign(kline.klines[kline.klines.length - 1].pct)}%</span>
                            <span>显示近 {Math.min(range, kline.klines.length)} 个交易日 / 共 {kline.klines.length} 天</span>
                          </div>
                          <KlineChart points={kline.klines} days={range} />
                        </>
                      )}
                      {!klineLoading && !klineErr && !kline && <div className="py-14 text-center text-xs text-muted">暂无场内参考：可在上方填一个跟踪同指数的 ETF 代码（如 510310、515180）作为走势参考。</div>}
                    </>
                  )
                })() : <div className="py-14 text-center text-xs text-muted">点击上表任意一行查看</div>
              )}
            </section>

            {/* 每日快照 */}
            <section className="rounded-card border border-border bg-surface">
              <div className="flex items-center justify-between border-b border-border px-4 py-2.5">
                <h2 className="text-sm font-semibold">每日市场快照（已存档）</h2>
                <span className="text-[11px] text-muted">每个交易日收盘后存档一次；Agent 建议引用快照日期</span>
              </div>
              <div className="p-3">
                <div className="grid grid-cols-1 gap-2 md:grid-cols-[220px_1fr]">
                  <div className="max-h-56 space-y-1 overflow-auto">
                    {snaps.length === 0 && <div className="py-6 text-center text-xs text-muted">还没有存档，点右上角“存档今日快照”。</div>}
                    {snaps.map(s => (
                      <button key={s.date} onClick={() => void showSnap(s.date)} className={cn('flex w-full items-center justify-between rounded-btn border px-2.5 py-1.5 text-xs', activeSnap === s.date ? 'border-accent/50 bg-accent/10' : 'border-border hover:border-accent/30')}>
                        <span>📅 {s.date}</span><span className="text-[10.5px] text-muted">{s.index_count} 指数{s.summary ? ` · ${s.summary.count} 只` : ''}</span>
                      </button>
                    ))}
                  </div>
                  <div className="rounded-btn border border-border bg-base/40 p-3">
                    {!snapDetail && <div className="py-6 text-center text-xs text-muted">选择左侧日期查看当日快照</div>}
                    {snapDetail && (
                      <>
                        <div className="mb-2 flex items-center justify-between text-xs"><b>{snapDetail.date} 收盘快照</b><span className="text-[11px] text-muted">存档于 {snapDetail.created_at}</span></div>
                        <div className="mb-2 grid grid-cols-2 gap-1.5 md:grid-cols-4">
                          {snapDetail.indices.map(x => (
                            <div key={x.code} className="rounded-btn border border-border px-2 py-1">
                              <div className="text-[11px] text-muted">{x.name}</div>
                              <div className="font-mono text-xs font-semibold">{fmt(x.close)} <span className={upDown(x.pct)}>{sign(x.pct)}%</span></div>
                            </div>
                          ))}
                        </div>
                        {snapDetail.funds?.length > 0 && (
                          <div className="max-h-40 overflow-auto">
                            <table className="w-full text-[11.5px]">
                              <thead><tr className="text-muted"><th className="py-1 text-left font-normal">基金</th><th className="text-right font-normal">净值/现价</th><th className="text-right font-normal">日期</th><th className="text-right font-normal">涨跌</th><th className="text-right font-normal">当日盈亏</th><th className="text-right font-normal">市值</th></tr></thead>
                              <tbody>
                                {snapDetail.funds.map(f => (
                                  <tr key={f.code} className="border-t border-border/50">
                                    <td className="py-1">{f.name}</td>
                                    <td className="py-1 text-right font-mono">{fmt(f.price, 4)}</td>
                                    <td className="py-1 text-right font-mono text-muted">{f.price_date || '—'}</td>
                                    <td className={cn('py-1 text-right font-mono', upDown(f.price_pct))}>{f.price_pct == null ? '—' : `${sign(f.price_pct)}%`}</td>
                                    <td className={cn('py-1 text-right font-mono', upDown(f.day_pnl))} title={f.day_pnl_src || ''}>{f.day_pnl == null ? '—' : `${fmtMoney(f.day_pnl)}${f.day_pnl_estimated ? ' 估' : ''}`}</td>
                                    <td className="py-1 text-right font-mono">{fmtMoney(f.market_value)}</td>
                                  </tr>
                                ))}
                              </tbody>
                            </table>
                          </div>
                        )}
                      </>
                    )}
                  </div>
                </div>
              </div>
            </section>
          </div>

          {/* 右侧：建议 */}
          <div className="space-y-3">
            <section className="rounded-card border border-border bg-surface">
              <div className="flex flex-wrap items-center justify-between gap-2 border-b border-border px-4 py-2.5">
                <h2 className="text-sm font-semibold">我的策略 <span className="ml-1 text-[11px] font-normal text-muted">（注入 dsh 事实包 strategy 字段）</span></h2>
                <span className="text-[11px] text-muted">
                  {strategyDirty ? '有未保存修改' : strategyMeta?.is_default ? '当前为默认初稿' : strategyMeta?.updated_at ? `已保存 ${strategyMeta.updated_at}` : ''}
                </span>
              </div>
              <div className="space-y-2 p-3">
                <textarea
                  value={strategyText}
                  onChange={e => { setStrategyText(e.target.value); setStrategyDirty(true) }}
                  rows={14}
                  spellCheck={false}
                  placeholder="写下你的投资目标、篮子配比、加减仓规则、观察仓规则、风控红线、执行纪律…每次 dsh 研判都会把这段文字带上，专家草案冲突时以它为准。"
                  className="w-full resize-y rounded-btn border border-border bg-base p-2.5 font-mono text-[11.5px] leading-relaxed outline-none focus:border-accent/50"
                />
                <div className="flex items-center gap-2">
                  <button onClick={() => void saveStrategy()} disabled={strategySaving || !strategyDirty} className="rounded-btn bg-accent px-3 py-1.5 text-xs font-medium text-white hover:bg-accent/90 disabled:opacity-50">{strategySaving ? '保存中…' : '保存策略'}</button>
                  <button onClick={() => void loadStrategy()} disabled={strategySaving} className="rounded-btn border border-border px-3 py-1.5 text-xs text-muted hover:text-accent">重新载入</button>
                  <span className="text-[11px] text-muted">保存到 data/fund_desk/strategy.md</span>
                </div>
                <div className="text-[11px] leading-relaxed text-muted">修改会让下一次 dsh 运行生效：事实包带 strategy、专家「调仓策略」按策略原文出草案、风控按策略红线复核。观察仓（watch=true）不参与六篮子目标偏离。</div>
              </div>
            </section>

            <section className="rounded-card border border-border bg-surface">
              <div className="flex items-center justify-between gap-2 border-b border-border px-4 py-2.5">
                <h2 className="text-sm font-semibold">dsh 内核 · 投研专家会诊</h2>
                {(() => {
                  const ready = !!dshStatus && dshStatus.cli_exists && dshStatus.key_present
                  const label = !dshStatus ? '检测中…' : ready ? '内核就绪' : !dshStatus.cli_exists ? '缺少 dsh CLI' : '缺少 API Key'
                  return (
                    <span className={cn('rounded-full px-2 py-0.5 text-[10.5px]', !dshStatus ? 'bg-elevated text-muted' : ready ? 'bg-emerald-500/15 text-emerald-500' : 'bg-rose-500/15 text-rose-400')}>{label}</span>
                  )
                })()}
              </div>
              <div className="space-y-2.5 p-3">
                <div className="text-[11px] leading-relaxed text-muted">
                  官方 DeepSeek Harness（headless profile + MCP）调度：每位专家是独立 MCP 工具，由 dsh 自行决定调用并汇总；事实包含上方「我的策略」，只做研判与建议，不下单、不承诺收益。
                </div>
                <div className="grid grid-cols-2 gap-1.5">
                  {(dshStatus?.experts || []).map(e => {
                    const on = dshPicked[e.id] !== false
                    return (
                      <button
                        key={e.id}
                        type="button"
                        onClick={() => setDshPicked(p => ({ ...p, [e.id]: !on }))}
                        title={e.desc}
                        className={cn('rounded-btn border px-2 py-1.5 text-left text-[11px]', on ? 'border-accent/50 bg-accent/10 text-foreground' : 'border-border text-muted hover:border-accent/30')}
                      >
                        <div className="flex items-center gap-1.5">
                          <span className={cn('inline-block h-1.5 w-1.5 rounded-full', on ? 'bg-accent' : 'bg-border')} />
                          <b>{e.name}</b>
                        </div>
                        <div className="mt-0.5 truncate text-[10px] text-muted">{e.desc}</div>
                      </button>
                    )
                  })}
                </div>
                <textarea
                  value={dshQuestion}
                  onChange={e => setDshQuestion(e.target.value)}
                  rows={2}
                  placeholder="想问什么？留空则默认：基于今日事实包给出调仓建议"
                  className="w-full rounded-btn border border-border bg-base px-2 py-1.5 text-xs outline-none focus:border-accent/50"
                />
                <button
                  onClick={() => void runDsh()}
                  disabled={dshRunning || !dshStatus?.cli_exists || !dshStatus?.key_present}
                  className="w-full rounded-btn bg-accent py-1.5 text-xs font-medium text-white hover:bg-accent/90 disabled:opacity-50"
                >
                  {dshRunning ? 'dsh 运行中…（约 1 分钟）' : '运行 dsh 内核'}
                </button>
                {dshRunning && <div className="text-[11px] text-accent">dsh 运行中：{dshStage || '启动中…'}（可关闭页面，稍后回来看结果）</div>}
                {dshResult && (
                  <div className="rounded-btn border border-border bg-base/40 p-3">
                    <div className="mb-1 flex flex-wrap items-center gap-1.5 text-[11px]">
                      <span className={cn('rounded-full px-2 py-0.5', dshResult.status === 'ok' ? 'bg-emerald-500/15 text-emerald-500' : dshResult.status === 'running' ? 'bg-accent/15 text-accent' : 'bg-rose-500/15 text-rose-400')}>
                        {dshResult.status === 'ok' ? 'dsh 运行完成' : dshResult.status === 'running' ? 'dsh 运行中…' : `未成功（${dshResult.status || 'error'}）`}
                      </span>
                      {dshResult.duration_s != null && <span className="text-muted">耗时 {dshResult.duration_s}s</span>}
                      {dshResult.created_at && <span className="ml-auto text-[10.5px] text-muted">{dshResult.created_at}</span>}
                    </div>
                    {dshResult.error && <div className="mb-1 break-all text-[11.5px] text-bear">{dshResult.error}</div>}
                    {(dshResult.tool_calls || []).length > 0 && (
                      <div className="mb-2 flex flex-wrap gap-1">
                        {(dshResult.tool_calls || []).filter(t => t.kind === 'call').map((t, i) => (
                          <span key={i} title={t.args || ''} className="rounded bg-elevated px-1.5 py-0.5 font-mono text-[10.5px] text-secondary">{t.name}</span>
                        ))}
                      </div>
                    )}
                    {(dshResult.expert_outputs?.length ?? 0) > 0 && (
                      <details className="mb-2 rounded-btn border border-border bg-surface/50 px-2 py-1 text-[11px]">
                        <summary className="cursor-pointer text-muted">五位专家分项输出（{dshResult.expert_outputs!.length} 位，点击展开）</summary>
                        <div className="mt-1.5 space-y-2">
                          {dshResult.expert_outputs!.map((o, i) => (
                            <div key={i} className="rounded-btn border border-border/60 bg-base/40 p-2">
                              <div className="mb-0.5 font-semibold text-foreground">{o.name}</div>
                              <div className="whitespace-pre-wrap text-secondary">{o.text}</div>
                            </div>
                          ))}
                        </div>
                      </details>
                    )}
                    {dshResult.final && <MdLite text={dshResult.final} />}
                    {dshResult.advice_id != null && <div className="mt-2 text-[10.5px] text-muted">已同步写入下方「今日调仓建议」#{dshResult.advice_id}</div>}
                  </div>
                )}
                <div className="text-[11px] text-muted">运行记录存于 data/fund_desk/dsh_runs.json；完整结论同时写入下方「今日调仓建议」。</div>
              </div>
            </section>

            <section className="rounded-card border border-border bg-surface">
              <div className="flex items-center justify-between gap-2 border-b border-border px-4 py-2.5">
                <h2 className="text-sm font-semibold">今日调仓建议</h2>
                <div className="flex items-center gap-1.5">
                  <input type="date" value={advDate} onChange={e => setAdvDate(e.target.value)} className="rounded-btn border border-border bg-base px-2 py-1 text-[11px]" />
                  <button onClick={() => setAdvDate('')} className="rounded-btn border border-border px-2 py-1 text-[11px] text-muted hover:text-accent">全部日期</button>
                </div>
              </div>
              <div className="flex flex-wrap items-center gap-1 border-b border-border px-3 py-2">
                {([['all', '全部'], ['pending', '待定'], ['adopted', '已采纳'], ['ignored', '已忽略'], ['executed', '已执行']] as const).map(([k, label]) => (
                  <button key={k} onClick={() => setAdvFilter(k)} className={cn('rounded-full border px-2 py-0.5 text-[10.5px]', advFilter === k ? 'border-accent/60 bg-accent/10 text-accent' : 'border-border text-muted hover:border-accent/30')}>
                    {label}{k !== 'all' ? ` ${advices.filter(a => (a.status || 'pending') === k).length}` : ` ${advices.length}`}
                  </button>
                ))}
              </div>
              <div className="max-h-[520px] space-y-2 overflow-auto p-3">
                {advices.length === 0 && <div className="py-8 text-center text-xs text-muted">暂无建议。dsh 里的投研 Agent 会把结论写到这里，或在下方手动记录。</div>}
                {advices.length > 0 && advices.filter(a => advFilter === 'all' || (a.status || 'pending') === advFilter).length === 0 && <div className="py-6 text-center text-xs text-muted">该状态下暂无建议</div>}
                {advices.filter(a => advFilter === 'all' || (a.status || 'pending') === advFilter).map(a => {
                  const st = a.status || 'pending'
                  const stCls = st === 'adopted' ? 'bg-sky-500/15 text-sky-400' : st === 'executed' ? 'bg-emerald-500/15 text-emerald-500' : st === 'ignored' ? 'bg-elevated text-muted' : 'bg-amber-500/15 text-amber-500'
                  const stLabel = st === 'adopted' ? '已采纳' : st === 'executed' ? '已执行(手工)' : st === 'ignored' ? '已忽略' : '待定'
                  return (
                    <div key={a.id} className={cn('rounded-btn border border-border bg-base/40 p-3', st === 'ignored' && 'opacity-60')}>
                      <div className="mb-1 flex flex-wrap items-center gap-1.5">
                        <span className="text-xs font-semibold">{a.agent || '未命名 Agent'}</span>
                        {a.role && <span className={cn('rounded-full px-2 py-0.5 text-[10.5px]', ROLE_COLOR[a.role] || 'bg-accent/15 text-accent')}>{a.role}</span>}
                        {a.action && <span className="rounded-full bg-accent/15 px-2 py-0.5 text-[10.5px] text-accent">{a.action}</span>}
                        <span className={cn('rounded-full px-2 py-0.5 text-[10.5px]', stCls)}>{stLabel}</span>
                        <span className="text-[11px] text-muted">{a.date}</span>
                        <span className="ml-auto text-[10.5px] text-muted">{a.created_at}</span>
                        <button onClick={() => void delAdvice(a)} className="rounded-btn border border-border px-1.5 py-0.5 text-[10.5px] text-muted hover:text-bear">删除</button>
                      </div>
                      {a.title && <div className="mb-1 text-[13px] font-semibold text-foreground">{a.title}</div>}
                      {(a.expert_outputs?.length ?? 0) > 0 && (
                        <details className="mb-2 rounded-btn border border-border/70 bg-surface/60 px-2 py-1 text-[11px]">
                          <summary className="cursor-pointer text-muted">专家分项输出（{a.expert_outputs!.length} 位）</summary>
                          <div className="mt-1 space-y-1.5">
                            {a.expert_outputs!.map((o, i) => (
                              <div key={i}><div className="font-semibold text-foreground">{o.name}</div><div className="whitespace-pre-wrap text-secondary">{o.text}</div></div>
                            ))}
                          </div>
                        </details>
                      )}
                      <MdLite text={a.content} />
                      <div className="mt-2 flex flex-wrap items-center gap-1 border-t border-border/60 pt-1.5 text-[10.5px]">
                        <span className="text-muted">标记：</span>
                        {([['adopted', '采纳'], ['executed', '已执行(手工)'], ['ignored', '忽略'], ['pending', '恢复待定']] as const).map(([k, label]) => (
                          <button key={k} disabled={st === k} onClick={() => void setAdviceStatus(a, k)} className={cn('rounded-btn border px-1.5 py-0.5', st === k ? 'border-accent/50 text-accent opacity-60' : 'border-border text-muted hover:text-accent')}>{label}</button>
                        ))}
                        {a.status_at && <span className="ml-auto text-muted">更新于 {a.status_at}</span>}
                      </div>
                    </div>
                  )
                })}
              </div>
            </section>

            <section className="rounded-card border border-border bg-surface">
              <div className="flex items-center justify-between gap-2 border-b border-border px-4 py-2.5">
                <h2 className="text-sm font-semibold">调仓假设测算 <span className="ml-1 text-[11px] font-normal text-muted">（只测算，不改真实持仓）</span></h2>
                <span className="text-[11px] text-muted">正数=买入 / 负数=卖出（元）</span>
              </div>
              <div className="space-y-2 p-3">
                {rebRows.map((r, i) => (
                  <div key={i} className="grid grid-cols-[1fr_110px_auto] items-center gap-1.5">
                    <select value={r.code} onChange={e => setRebRows(rows => rows.map((x, k) => k === i ? { ...x, code: e.target.value } : x))} className="rounded-btn border border-border bg-base px-2 py-1 text-[11px] outline-none focus:border-accent/50">
                      <option value="">选择基金…</option>
                      {funds.map(f => <option key={f.code} value={f.code}>{f.name.slice(0, 12)} {f.code}</option>)}
                    </select>
                    <input type="number" value={r.amount} onChange={e => setRebRows(rows => rows.map((x, k) => k === i ? { ...x, amount: e.target.value } : x))} placeholder="如 3000 / -2000" className="rounded-btn border border-border bg-base px-2 py-1 font-mono text-[11px] outline-none focus:border-accent/50" />
                    <button onClick={() => setRebRows(rows => rows.length > 1 ? rows.filter((_, k) => k !== i) : [{ code: '', amount: '' }])} className="rounded-btn border border-border px-1.5 py-1 text-[11px] text-muted hover:text-bear">删</button>
                  </div>
                ))}
                <div className="flex flex-wrap items-center gap-1.5">
                  <button onClick={() => setRebRows(rows => [...rows, { code: '', amount: '' }])} className="rounded-btn border border-border px-2 py-1 text-[11px] text-muted hover:text-accent">+ 加一行</button>
                  <button onClick={() => void runRebalancePreview()} disabled={rebBusy} className="rounded-btn bg-accent px-3 py-1 text-[11px] font-medium text-white hover:bg-accent/90 disabled:opacity-50">{rebBusy ? '测算中…' : '测算调仓前后偏离'}</button>
                </div>
                {rebResult && (
                  <div className="space-y-2 rounded-btn border border-border bg-base/40 p-2 text-[11px]">
                    {rebResult.cash_shortfall && <div className="rounded bg-rose-500/10 px-2 py-1 text-rose-400">注意：测算后现金为负（{fmtMoney(rebResult.after.cash_amount)}），超出可用现金。</div>}
                    <div className="grid grid-cols-3 gap-1.5 text-center">
                      <div><div className="text-muted">调仓前现金</div><div className="font-mono">{fmtMoney(rebResult.before.cash_amount)} · {fmt(rebResult.before.cash_pct, 1)}%</div></div>
                      <div><div className="text-muted">调仓后现金</div><div className="font-mono">{fmtMoney(rebResult.after.cash_amount)} · {fmt(rebResult.after.cash_pct, 1)}%</div></div>
                      <div><div className="text-muted">仓位变化</div><div className="font-mono">{fmt(rebResult.before.invested_pct, 1)}% → {fmt(rebResult.after.invested_pct, 1)}%</div></div>
                    </div>
                    <table className="w-full text-[11px]">
                      <thead><tr className="text-muted"><th className="py-0.5 text-left font-normal">篮子</th><th className="text-right font-normal">调仓前</th><th className="text-right font-normal">调仓后</th><th className="text-right font-normal">目标</th><th className="text-right font-normal">偏离变化</th></tr></thead>
                      <tbody>
                        {(rebResult.after.baskets || []).map((ab: BasketRow) => {
                          const bb = (rebResult.before.baskets || []).find((x: BasketRow) => x.group === ab.group)
                          const delta = (ab.diff_pt != null && bb?.diff_pt != null) ? ab.diff_pt - bb.diff_pt : null
                          return (
                            <tr key={ab.group} className="border-t border-border/50">
                              <td className="py-0.5">{ab.group}</td>
                              <td className="py-0.5 text-right font-mono text-muted">{bb?.actual_pct == null ? '—' : `${fmt(bb.actual_pct, 1)}%`}</td>
                              <td className="py-0.5 text-right font-mono">{ab.actual_pct == null ? '—' : `${fmt(ab.actual_pct, 1)}%`}</td>
                              <td className="py-0.5 text-right font-mono text-muted">{ab.target_pct == null ? '—' : `${fmt(ab.target_pct, 1)}%`}</td>
                              <td className={cn('py-0.5 text-right font-mono', delta == null || Math.abs(delta) < 0.005 ? 'text-muted' : delta > 0 ? 'text-amber-500' : 'text-sky-400')}>{delta == null ? '—' : `${sign(delta, 1)}pt`}</td>
                            </tr>
                          )
                        })}
                      </tbody>
                    </table>
                    {rebResult.applied?.length > 0 && (
                      <div className="text-muted">测算明细：{rebResult.applied.map((x: any) => `${x.name}(${x.code}) ${x.delta_amount > 0 ? '+' : ''}${x.delta_amount}元${x.shares_after != null ? ` → 份额约 ${x.shares_after}` : ''}`).join('；')}</div>
                    )}
                    <div className="text-[10.5px] text-muted">{rebResult.note}</div>
                  </div>
                )}
              </div>
            </section>

            <section className="rounded-card border border-border bg-surface">
              <div className="border-b border-border px-4 py-2.5"><h2 className="text-sm font-semibold">手动记录一条判断</h2></div>
              <div className="space-y-2 p-3">
                <div className="grid grid-cols-2 gap-2">
                  <div>
                    <label className="text-[11px] text-muted">Agent</label>
                    <select value={aAgent} onChange={e => setAAgent(e.target.value)} className="mt-1 w-full rounded-btn border border-border bg-base px-2 py-1.5 text-xs outline-none focus:border-accent/50">
                      <option value="市场研判">市场研判 Agent</option>
                      <option value="基金诊断">基金诊断 Agent</option>
                      <option value="调仓策略">调仓策略 Agent</option>
                      <option value="风控复核">风控复核 Agent</option>
                      <option value="手动">手动</option>
                    </select>
                  </div>
                  <div><label className="text-[11px] text-muted">角色</label><input value={aRole} onChange={e => setARole(e.target.value)} placeholder="市场研判 / 基金诊断 / 调仓策略 / 风控复核" className="mt-1 w-full rounded-btn border border-border bg-base px-2 py-1.5 text-xs outline-none focus:border-accent/50" /></div>
                </div>
                <div><label className="text-[11px] text-muted">标题</label><input value={aTitle} onChange={e => setATitle(e.target.value)} placeholder="一句话结论" className="mt-1 w-full rounded-btn border border-border bg-base px-2 py-1.5 text-xs outline-none focus:border-accent/50" /></div>
                <div><label className="text-[11px] text-muted">正文（支持简单 Markdown）</label><textarea value={aContent} onChange={e => setAContent(e.target.value)} rows={5} placeholder="写下判断，或粘贴 Agent 结论…" className="mt-1 w-full rounded-btn border border-border bg-base px-2 py-1.5 text-xs outline-none focus:border-accent/50" /></div>
                <button onClick={() => void saveAdvice()} className="w-full rounded-btn bg-accent py-1.5 text-xs font-medium text-white hover:bg-accent/90">保存到今日建议</button>
              </div>
            </section>

            <section className="rounded-card border border-border bg-surface p-4 text-[12px] leading-relaxed text-secondary">
              <div className="mb-1 text-sm font-semibold text-foreground">数据入口与 dsh 内核</div>
              <div className="font-mono text-[11.5px]">GET http://127.0.0.1:3018/api/custom/fund-desk/export/daily</div>
              <div className="font-mono text-[11.5px]">POST http://127.0.0.1:3018/api/custom/fund-desk/advices</div>
              <div className="font-mono text-[11.5px]">GET http://127.0.0.1:3018/api/custom/fund-desk/dsh/status</div>
              <div className="font-mono text-[11.5px]">POST http://127.0.0.1:3018/api/custom/fund-desk/dsh/run</div>
              <div className="font-mono text-[11.5px]">GET /api/custom/fund-desk/etf-map · GET /api/custom/fund-desk/kline?code=515180</div>
              <div className="font-mono text-[11.5px]">GET /api/custom/fund-desk/strategy · POST /api/custom/fund-desk/strategy</div>
              <div className="mt-1 text-[11px] text-muted">dsh 内核 = 官方 @deepseek-ai/dsh CLI（headless）+ 专家 MCP server（backend/dsh_bridge/fund_experts.py）；无需手动配 profile，点上方按钮即可运行。</div>
            </section>
          </div>
        </div>
      </div>

      {notice && (
        <div className="pointer-events-none fixed bottom-6 left-1/2 z-[200] -translate-x-1/2 rounded-btn bg-foreground px-4 py-2 text-xs text-base shadow-lg">{notice}</div>
      )}
    </div>
  )
}