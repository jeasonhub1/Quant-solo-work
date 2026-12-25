import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import * as echarts from 'echarts'

const API = '/api/custom/market-system'
const MUTED = '#8a94a6'
const GRID_LINE = 'rgba(138,148,166,0.14)'
const UP = '#f04438'
const DOWN = '#12b76a'
const ACCENT = '#f59e0b'
const BLUE = '#60a5fa'
const PURPLE = '#a78bfa'
const CYAN = '#22d3ee'

interface Signal { key: string; title: string; value: string; state: string; label: string; tone: string; desc: string }
interface Verdict { score: number; label: string; tone: string; summary: string }
interface Divergence { type: 'top' | 'bottom' | 'none'; label: string; tone: string; detail: string }
interface LatestRow { [k: string]: any }
interface History { [k: string]: (number | null)[] }
interface OverviewData {
  ok: boolean; updated_at: string; built_at: string; data_latest: string
  range: { days: number; start: string; end: string }
  latest_indices: { symbol: string; name: string; close: number; pct: number | null; date: string }[]
  latest: LatestRow
  signals: Signal[]
  divergence: Divergence | null
  verdict: Verdict
  history: History
  margin?: MarginData | null
  futures?: FuturesData | null
  notes?: { history_days: number; warmup: string }
}
interface FuturesItem { code: string; name: string; spot_name: string; fut_price: number; spot_price: number; prev_close: number | null; fut_pct: number | null; high: number; low: number; oi: number | null; basis: number; basis_pct: number | null; basis_pct_prev: number | null; basis_chg: number | null; state: string }
interface FuturesData {
  ok: boolean; error?: string; at?: string; trade_date?: string | null; trade_time?: string | null
  items?: FuturesItem[]; avg_basis_pct?: number | null
  history?: { dates: string[]; IF?: (number | null)[]; IC?: (number | null)[]; IM?: (number | null)[]; IH?: (number | null)[] }
}
interface MarginLatest { date: string; rzye_yi: number; rzjme_yi: number | null; rzjme5_yi: number | null; rqye_yi: number | null; rzrqye_yi: number | null; rzyezb: number | null }
interface MarginData {
  available: boolean; error?: string | null; fetched_at?: string | null
  latest?: MarginLatest | null
  history?: { dates: string[]; rzye_yi: (number | null)[]; rzjme_yi: (number | null)[]; rzyezb: (number | null)[] }
}
interface RealtimeData { ok: boolean; at?: string; up?: number; down?: number; flat?: number; total?: number; up_ratio?: number | null; amount_yi?: number | null; arms_live?: number | null; limit_up_est?: number; limit_down_est?: number; src?: string; elapsed_s?: number; error?: string }
interface SectorItem { code: string; name: string; count?: number | null; pct: number; amount_yi?: number | null; main_net_yi: number | null; up: number | null; down: number | null; leader: string | null; leader_pct: number | null }
interface SectorsData { ok: boolean; at?: string; industry?: SectorItem[]; concept?: SectorItem[]; errors?: string[] }

function fmtPct(v: number | null | undefined, d = 2): string {
  if (v === null || v === undefined || Number.isNaN(v)) return '—'
  return `${v >= 0 ? '+' : ''}${v.toFixed(d)}%`
}
function pctCls(v: number | null | undefined): string {
  if (v === null || v === undefined) return 'text-muted'
  return v > 0 ? 'text-rose-400' : v < 0 ? 'text-emerald-400' : 'text-secondary'
}
function toneCls(tone: string): string {
  if (tone === 'bull') return 'border-rose-500/40 bg-rose-500/10 text-rose-400'
  if (tone === 'bear') return 'border-emerald-500/40 bg-emerald-500/10 text-emerald-400'
  if (tone === 'warn') return 'border-amber-500/40 bg-amber-500/10 text-amber-400'
  return 'border-border bg-surface text-secondary'
}

function useEchart(build: (ch: echarts.ECharts) => void, deps: unknown[]) {
  const boxRef = useRef<HTMLDivElement | null>(null)
  const chartRef = useRef<echarts.ECharts | null>(null)
  useEffect(() => {
    const el = boxRef.current
    if (!el) return
    if (!chartRef.current) chartRef.current = echarts.init(el)
    build(chartRef.current)
  // eslint-disable-next-line react-hooks/exhaustive-deps
  }, deps)
  useEffect(() => {
    const onResize = () => chartRef.current?.resize()
    window.addEventListener('resize', onResize)
    return () => { window.removeEventListener('resize', onResize); chartRef.current?.dispose(); chartRef.current = null }
  }, [])
  return boxRef
}

const AXIS = {
  axisLine: { lineStyle: { color: 'rgba(138,148,166,0.25)' } },
  axisLabel: { color: MUTED, fontSize: 10 },
  axisTick: { show: false },
  splitLine: { lineStyle: { color: GRID_LINE } },
}
const TOOLTIP: any = {
  trigger: 'axis', axisPointer: { type: 'cross' }, backgroundColor: 'rgba(20,22,28,0.94)', borderColor: '#333a46',
  textStyle: { color: '#e5e7eb', fontSize: 11 },
}

/** 1) 上证指数 vs 腾落线 ADL */
function IndexAdlChart({ h }: { h: History }) {
  const ref = useEchart(ch => {
    const dates = h.dates || []
    ch.setOption({
      animation: false, backgroundColor: 'transparent',
      legend: { top: 0, left: 4, itemWidth: 14, itemHeight: 8, textStyle: { color: MUTED, fontSize: 11 } },
      tooltip: { ...TOOLTIP },
      grid: { left: 56, right: 64, top: 28, bottom: 24 },
      xAxis: { type: 'category', data: dates, boundaryGap: false, ...AXIS },
      yAxis: [
        { type: 'value', scale: true, name: '上证', nameTextStyle: { color: MUTED, fontSize: 10 }, ...AXIS },
        { type: 'value', scale: true, name: 'ADL', nameTextStyle: { color: MUTED, fontSize: 10 }, axisLabel: { color: MUTED, fontSize: 10, formatter: (v: number) => (Math.abs(v) >= 10000 ? `${(v / 10000).toFixed(1)}万` : `${v}`) }, splitLine: { show: false }, axisLine: { lineStyle: { color: 'rgba(138,148,166,0.25)' } } },
      ],
      series: [
        { name: '上证指数', type: 'line', data: h.index_close || [], yAxisIndex: 0, showSymbol: false, lineStyle: { width: 1.6, color: BLUE }, itemStyle: { color: BLUE } },
        { name: '腾落线 ADL（累计涨跌家数）', type: 'line', data: h.adl || [], yAxisIndex: 1, showSymbol: false, lineStyle: { width: 1.4, color: ACCENT }, itemStyle: { color: ACCENT } },
      ],
    }, true)
  }, [h])
  return <div ref={ref} className="h-[240px] w-full" />
}

/** 2) MCL 麦克连指标柱 + 累积和线 */
function MclChart({ h }: { h: History }) {
  const ref = useEchart(ch => {
    const dates = h.dates || []
    const mcl = h.mcl || []
    ch.setOption({
      animation: false, backgroundColor: 'transparent',
      legend: { top: 0, left: 4, itemWidth: 14, itemHeight: 8, textStyle: { color: MUTED, fontSize: 11 } },
      tooltip: { ...TOOLTIP },
      grid: { left: 52, right: 64, top: 28, bottom: 24 },
      xAxis: { type: 'category', data: dates, boundaryGap: true, ...AXIS },
      yAxis: [
        { type: 'value', scale: true, name: 'MCL', nameTextStyle: { color: MUTED, fontSize: 10 }, ...AXIS },
        { type: 'value', scale: true, name: '累积和', nameTextStyle: { color: MUTED, fontSize: 10 }, axisLabel: { color: MUTED, fontSize: 10, formatter: (v: number) => (Math.abs(v) >= 1000 ? `${(v / 1000).toFixed(0)}k` : `${v}`) }, splitLine: { show: false }, axisLine: { lineStyle: { color: 'rgba(138,148,166,0.25)' } } },
      ],
      series: [
        {
          name: 'MCL', type: 'bar', data: mcl.map((v: number | null) => (v === null ? null : { value: v, itemStyle: { color: v >= 0 ? UP : DOWN } })), yAxisIndex: 0, barMaxWidth: 6,
          markLine: { silent: true, symbol: 'none', label: { color: MUTED, fontSize: 9, position: 'insideEndTop' }, lineStyle: { type: 'dashed', color: 'rgba(138,148,166,0.45)' }, data: [{ yAxis: 35, name: '+35 极端超买' }, { yAxis: 25, name: '+25 超买' }, { yAxis: -25, name: '-25 超卖' }, { yAxis: -35, name: '-35 极端超卖' }] },
        },
        { name: 'MCL 累积和（McClellan Summation）', type: 'line', data: h.mcl_sum || [], yAxisIndex: 1, showSymbol: false, lineStyle: { width: 1.4, color: PURPLE }, itemStyle: { color: PURPLE } },
      ],
    }, true)
  }, [h])
  return <div ref={ref} className="h-[240px] w-full" />
}

/** 3) ARMS 阿姆氏指标 */
function ArmsChart({ h }: { h: History }) {
  const ref = useEchart(ch => {
    const dates = h.dates || []
    ch.setOption({
      animation: false, backgroundColor: 'transparent',
      legend: { top: 0, left: 4, itemWidth: 14, itemHeight: 8, textStyle: { color: MUTED, fontSize: 11 } },
      tooltip: { ...TOOLTIP },
      grid: { left: 48, right: 16, top: 28, bottom: 24 },
      xAxis: { type: 'category', data: dates, boundaryGap: false, ...AXIS },
      yAxis: [{ type: 'value', scale: true, name: 'ARMS', nameTextStyle: { color: MUTED, fontSize: 10 }, ...AXIS }],
      series: [
        { name: 'ARMS 当日', type: 'line', data: h.arms_raw || [], showSymbol: false, lineStyle: { width: 0.8, color: 'rgba(138,148,166,0.6)' }, itemStyle: { color: MUTED } },
        {
          name: '4日均（短线）', type: 'line', data: h.arms4 || [], showSymbol: false, lineStyle: { width: 1.8, color: ACCENT }, itemStyle: { color: ACCENT },
          markLine: { silent: true, symbol: 'none', label: { color: MUTED, fontSize: 9, position: 'insideEndTop' }, lineStyle: { type: 'dashed', color: 'rgba(138,148,166,0.45)' }, data: [{ yAxis: 1.25, name: '1.25 恐慌' }, { yAxis: 1.1, name: '1.1' }, { yAxis: 0.85, name: '0.85' }, { yAxis: 0.7, name: '0.7 超买' }] },
        },
        { name: '21日均（中期）', type: 'line', data: h.arms21 || [], showSymbol: false, lineStyle: { width: 1.4, color: BLUE }, itemStyle: { color: BLUE } },
        { name: '55日均（长期）', type: 'line', data: h.arms55 || [], showSymbol: false, lineStyle: { width: 1.2, color: CYAN }, itemStyle: { color: CYAN } },
      ],
    }, true)
  }, [h])
  return <div ref={ref} className="h-[240px] w-full" />
}

/** 4) 涨跌家数 + 站上MA20占比 + 成交额 */
function BreadthChart({ h }: { h: History }) {
  const ref = useEchart(ch => {
    const dates = h.dates || []
    ch.setOption({
      animation: false, backgroundColor: 'transparent',
      legend: { top: 0, left: 4, itemWidth: 14, itemHeight: 8, textStyle: { color: MUTED, fontSize: 11 } },
      tooltip: { ...TOOLTIP },
      grid: [
        { left: 48, right: 52, top: 28, height: '38%' },
        { left: 48, right: 52, top: '58%', bottom: 34 },
      ],
      xAxis: [
        { type: 'category', data: dates, boundaryGap: true, gridIndex: 0, ...AXIS, axisLabel: { show: false } },
        { type: 'category', data: dates, boundaryGap: true, gridIndex: 1, ...AXIS },
      ],
      yAxis: [
        { type: 'value', gridIndex: 0, name: '家数', nameTextStyle: { color: MUTED, fontSize: 10 }, ...AXIS },
        { type: 'value', gridIndex: 0, min: 0, max: 100, name: 'MA20上方%', nameTextStyle: { color: MUTED, fontSize: 10 }, axisLabel: { color: MUTED, fontSize: 10, formatter: '{value}%' }, splitLine: { show: false }, axisLine: { lineStyle: { color: 'rgba(138,148,166,0.25)' } } },
        { type: 'value', gridIndex: 1, name: '成交额(亿)', nameTextStyle: { color: MUTED, fontSize: 10 }, ...AXIS },
      ],
      series: [
        { name: '上涨家数', type: 'bar', stack: 'b', xAxisIndex: 0, yAxisIndex: 0, data: h.up || [], itemStyle: { color: UP }, barMaxWidth: 6 },
        { name: '下跌家数', type: 'bar', stack: 'b', xAxisIndex: 0, yAxisIndex: 0, data: h.down || [], itemStyle: { color: DOWN }, barMaxWidth: 6 },
        { name: '站上MA20占比', type: 'line', xAxisIndex: 0, yAxisIndex: 1, data: h.above_ma20_pct || [], showSymbol: false, lineStyle: { width: 1.5, color: ACCENT }, itemStyle: { color: ACCENT } },
        { name: '成交额(亿)', type: 'bar', xAxisIndex: 1, yAxisIndex: 2, data: h.amount_yi || [], itemStyle: { color: 'rgba(96,165,250,0.65)' }, barMaxWidth: 5 },
      ],
    }, true)
  }, [h])
  return <div ref={ref} className="h-[280px] w-full" />
}

/** 5) 涨跌停 / 连板高度 / 晋级率 / 炸板率 */
function LimitChart({ h }: { h: History }) {
  const ref = useEchart(ch => {
    const dates = h.dates || []
    ch.setOption({
      animation: false, backgroundColor: 'transparent', color: [UP, DOWN, ACCENT, '#60a5fa', '#a78bfa'],
      legend: { top: 0, left: 4, itemWidth: 14, itemHeight: 8, textStyle: { color: MUTED, fontSize: 11 } },
      tooltip: { ...TOOLTIP },
      grid: [{ left: 46, right: 52, top: 28, bottom: 30 }],
      xAxis: [{ type: 'category', data: dates, boundaryGap: true, ...AXIS }],
      yAxis: [
        { type: 'value', name: '家数/板', nameTextStyle: { color: MUTED, fontSize: 10 }, ...AXIS },
        { type: 'value', name: '%', min: 0, max: 100, nameTextStyle: { color: MUTED, fontSize: 10 }, axisLabel: { color: MUTED, fontSize: 10, formatter: '{value}%' }, splitLine: { show: false }, axisLine: { lineStyle: { color: 'rgba(138,148,166,0.25)' } } },
      ],
      series: [
        { name: '涨停家数', type: 'bar', yAxisIndex: 0, data: h.limit_up || [], itemStyle: { color: UP }, barMaxWidth: 6 },
        { name: '跌停家数', type: 'bar', yAxisIndex: 0, data: (h.limit_down || []).map((v: number | null) => (v == null ? null : -v)), itemStyle: { color: DOWN }, barMaxWidth: 6 },
        { name: '最高连板', type: 'line', yAxisIndex: 0, data: h.max_boards || [], showSymbol: false, step: 'end', lineStyle: { width: 1.5, color: ACCENT }, itemStyle: { color: ACCENT } },
        { name: '晋级率%', type: 'line', yAxisIndex: 1, data: h.promote_rate || [], showSymbol: false, lineStyle: { width: 1.5, color: '#60a5fa' }, itemStyle: { color: '#60a5fa' } },
        { name: '炸板率%(主板估算)', type: 'line', yAxisIndex: 1, data: h.broken_rate || [], showSymbol: false, lineStyle: { width: 1.2, type: 'dashed', color: '#a78bfa' }, itemStyle: { color: '#a78bfa' } },
      ],
    }, true)
  }, [h])
  return <div ref={ref} className="h-[260px] w-full" />
}

/** 6) 两融余额 / 融资净买入 */
function MarginChart({ m }: { m: MarginData }) {
  const ref = useEchart(ch => {
    const hist = m.history
    const dates = hist?.dates || []
    const jme = hist?.rzjme_yi || []
    ch.setOption({
      animation: false, backgroundColor: 'transparent',
      legend: { top: 0, left: 4, itemWidth: 14, itemHeight: 8, textStyle: { color: MUTED, fontSize: 11 } },
      tooltip: { ...TOOLTIP },
      grid: [{ left: 56, right: 56, top: 28, bottom: 30 }],
      xAxis: [{ type: 'category', data: dates, boundaryGap: true, ...AXIS }],
      yAxis: [
        { type: 'value', name: '融资余额(亿)', scale: true, nameTextStyle: { color: MUTED, fontSize: 10 }, ...AXIS },
        { type: 'value', name: '净买入(亿)', nameTextStyle: { color: MUTED, fontSize: 10 }, ...AXIS, splitLine: { show: false }, axisLabel: { color: MUTED, fontSize: 10 }, axisLine: { lineStyle: { color: 'rgba(138,148,166,0.25)' } } },
      ],
      series: [
        { name: '融资余额(亿)', type: 'line', yAxisIndex: 0, data: hist?.rzye_yi || [], showSymbol: false, lineStyle: { width: 1.8, color: ACCENT }, itemStyle: { color: ACCENT }, areaStyle: { color: 'rgba(245,158,11,0.10)' } },
        { name: '融资净买入(亿)', type: 'bar', yAxisIndex: 1, data: jme, barMaxWidth: 5, itemStyle: { color: (p: any) => ((p.value ?? 0) >= 0 ? UP : DOWN) } },
      ],
    }, true)
  }, [m])
  return <div ref={ref} className="h-[260px] w-full" />
}

/** 7) 股指期货基差率历史（每日快照累积） */
function BasisChart({ f }: { f: FuturesData }) {
  const ref = useEchart(ch => {
    const hist = f.history
    const dates = hist?.dates || []
    const mk = (code: string, color: string, name: string) => ({
      name, type: 'line' as const, data: (hist as any)?.[code] || [], showSymbol: dates.length <= 12, symbolSize: 5,
      lineStyle: { width: 1.6, color }, itemStyle: { color },
    })
    ch.setOption({
      animation: false, backgroundColor: 'transparent',
      legend: { top: 0, left: 4, itemWidth: 14, itemHeight: 8, textStyle: { color: MUTED, fontSize: 11 } },
      tooltip: { ...TOOLTIP },
      grid: [{ left: 48, right: 20, top: 28, bottom: 30 }],
      xAxis: [{ type: 'category', data: dates, boundaryGap: dates.length <= 12, ...AXIS }],
      yAxis: [{ type: 'value', name: '基差率%', nameTextStyle: { color: MUTED, fontSize: 10 }, ...AXIS, axisLabel: { color: MUTED, fontSize: 10, formatter: '{value}%' } }],
      series: [
        mk('IF', '#f59e0b', 'IF 沪深300'),
        mk('IC', '#60a5fa', 'IC 中证500'),
        mk('IM', '#a78bfa', 'IM 中证1000'),
        mk('IH', '#34d399', 'IH 上证50'),
      ],
    }, true)
  }, [f])
  return <div ref={ref} className="h-[220px] w-full" />
}

function SignalBadge({ tone, label }: { tone: string; label: string }) {
  return <span className={`inline-flex shrink-0 items-center rounded border px-2 py-0.5 text-[11px] font-medium ${toneCls(tone)}`}>{label}</span>
}

function SectorCard({ title, items }: { title: string; items: SectorItem[] }) {
  const top = items.slice(0, 8)
  const bottom = [...items].reverse().slice(0, 6)
  const flow = (s: SectorItem) => (s.main_net_yi != null ? s.main_net_yi.toFixed(2) : (s.amount_yi != null ? s.amount_yi.toFixed(0) : '—'))
  const flowCls = (s: SectorItem) => (s.main_net_yi != null ? pctCls(s.main_net_yi) : 'text-secondary')
  return (
    <div className="rounded-card border border-border">
      <div className="border-b border-border px-3 py-2 text-xs font-medium text-primary">{title} <span className="ml-1 text-[10px] font-normal text-muted">实时（新浪，东财兜底）· 共 {items.length} 个 · 按涨幅排序</span></div>
      <div className="grid grid-cols-1 gap-0 md:grid-cols-2">
        <table className="w-full text-xs">
          <thead className="bg-surface text-secondary"><tr><th className="px-2 py-1 text-left">领涨</th><th className="px-1 py-1 text-right">涨幅</th><th className="px-1 py-1 text-right">成交额(亿)</th><th className="px-2 py-1 text-left">领涨股</th></tr></thead>
          <tbody>
            {top.map(s => (
              <tr key={s.code} className="border-t border-border">
                <td className="px-2 py-1 text-primary">{s.name}</td>
                <td className={`px-1 py-1 text-right ${pctCls(s.pct)}`}>{fmtPct(s.pct)}</td>
                <td className={`px-1 py-1 text-right ${flowCls(s)}`}>{flow(s)}</td>
                <td className="px-2 py-1 text-secondary">{s.leader || '—'}{s.leader_pct != null && <span className={`ml-1 ${pctCls(s.leader_pct)}`}>{fmtPct(s.leader_pct)}</span>}</td>
              </tr>
            ))}
          </tbody>
        </table>
        <table className="w-full text-xs md:border-l md:border-border">
          <thead className="bg-surface text-secondary"><tr><th className="px-2 py-1 text-left">领跌</th><th className="px-1 py-1 text-right">跌幅</th><th className="px-1 py-1 text-right">成交额(亿)</th><th className="px-2 py-1 text-left">成分家数</th></tr></thead>
          <tbody>
            {bottom.map(s => (
              <tr key={s.code} className="border-t border-border">
                <td className="px-2 py-1 text-primary">{s.name}</td>
                <td className={`px-1 py-1 text-right ${pctCls(s.pct)}`}>{fmtPct(s.pct)}</td>
                <td className={`px-1 py-1 text-right ${flowCls(s)}`}>{flow(s)}</td>
                <td className="px-2 py-1 text-secondary">{s.count ?? '—'}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </div>
  )
}

export function MarketSystem() {
  const [data, setData] = useState<OverviewData | null>(null)
  const [live, setLive] = useState<RealtimeData | null>(null)
  const [sectors, setSectors] = useState<SectorsData | null>(null)
  const [loading, setLoading] = useState(true)
  const [busy, setBusy] = useState('')
  const [err, setErr] = useState('')
  const [days, setDays] = useState(250)

  const load = useCallback(async (d = days) => {
    setLoading(true); setErr('')
    try {
      const r = await fetch(`${API}/overview?days=${d}`, { credentials: 'include' })
      const j: OverviewData = await r.json()
      if (!j.ok) throw new Error((j as any).error || '加载失败')
      setData(j)
    } catch (e: any) { setErr(e?.message || String(e)) } finally { setLoading(false) }
  }, [days])

  const loadLive = useCallback(async (force = false) => {
    try {
      const r = await fetch(`${API}/realtime${force ? '?force=1' : ''}`, { credentials: 'include' })
      const j: RealtimeData = await r.json()
      setLive(j)
    } catch (e: any) { setLive({ ok: false, error: e?.message || String(e) }) }
  }, [])

  const loadSectors = useCallback(async (force = false) => {
    try {
      const r = await fetch(`${API}/sectors${force ? '?force=1' : ''}`, { credentials: 'include' })
      setSectors(await r.json())
    } catch { /* ignore */ }
  }, [])

  useEffect(() => { void load(250) }, []) // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => { void loadLive(); void loadSectors() }, [loadLive, loadSectors])

  const rebuild = async () => {
    setBusy('正在用最新本地日K重算全市场广度/MCL/ARMS…'); setErr('')
    try {
      const r = await fetch(API + '/rebuild', { method: 'POST', credentials: 'include' })
      const j = await r.json()
      if (!j.ok) throw new Error(j.error || '重算失败')
      await load(days)
      setBusy(`已重算（${j.rows} 个交易日，数据截至 ${j.data_latest}）`)
    } catch (e: any) { setErr(e?.message || String(e)); setBusy('') }
  }

  const l = data?.latest
  const v = data?.verdict
  const h = data?.history || {}

  const kpis = useMemo(() => {
    if (!l) return []
    const cards: { label: string; value: string; sub?: string; cls?: string }[] = [
      { label: '涨跌家数', value: `${l.up ?? '—'} / ${l.down ?? '—'}`, sub: `平 ${l.flat ?? '—'} · 上涨占比 ${l.up_ratio ?? '—'}% · ADR10 ${l.adr10 ?? '—'}` },
      { label: 'MCL 麦克连', value: l.mcl == null ? '—' : `${l.mcl > 0 ? '+' : ''}${Number(l.mcl).toFixed(2)}`, sub: `EMA19 ${l.mcl_ema19 ?? '—'} / EMA39 ${l.mcl_ema39 ?? '—'} · 累积和 ${l.mcl_sum ?? '—'}`, cls: l.mcl >= 0 ? 'text-rose-400' : 'text-emerald-400' },
      { label: 'ARMS 阿姆氏（4/21/55日）', value: l.arms4 == null ? '—' : `${l.arms4}`, sub: `当日 ${l.arms_raw ?? '—'} · 21日 ${l.arms21 ?? '—'} · 55日 ${l.arms55 ?? '—'}` },
      { label: '站上均线占比', value: l.above_ma20_pct == null ? '—' : `${l.above_ma20_pct}%`, sub: `MA20 上方 · MA60 上方 ${l.above_ma60_pct ?? '—'}%` },
      { label: '60日新高 / 新低', value: `${l.nh60 ?? '—'} / ${l.nl60 ?? '—'}`, sub: l.nh60 + l.nl60 > 0 ? `新高占比 ${((l.nh60 / (l.nh60 + l.nl60)) * 100).toFixed(0)}%` : '' },
      { label: '成交额（20日均量比）', value: l.amount_yi == null ? '—' : `${l.amount_yi} 亿`, sub: l.amount_ratio == null ? '' : `均量比 ${l.amount_ratio} · ${l.amount_ratio >= 1.15 ? '放量' : l.amount_ratio <= 0.85 ? '缩量' : '平量'}` },
      { label: '涨停 / 跌停', value: `${l.limit_up ?? '—'} / ${l.limit_down ?? '—'}`, sub: `连板 ${l.lianban ?? '—'} 家 · 最高 ${l.max_boards ?? '—'} 板 · 晋级率 ${l.promote_rate ?? '—'}% · 炸板率 ${l.broken_rate ?? '—'}%` },
      { label: '上证指数', value: l.index_close == null ? '—' : `${l.index_close}`, sub: `当日 ${fmtPct(l.index_pct)} · 近20日 ${fmtPct(l.index_20d)}`, cls: pctCls(l.index_pct) },
    ]
    return cards
  }, [l])

  return (
    <div className="flex h-full min-h-0 flex-col overflow-hidden bg-base">
      <div className="flex flex-wrap items-center justify-between gap-2 border-b border-border px-4 py-3">
        <div>
          <h1 className="text-base font-semibold text-primary">市场交易系统</h1>
          <p className="mt-0.5 text-[11px] text-muted">
            用本地全市场日K自算的市场内部结构仪表盘：市场宽度（涨跌家数/腾落线 ADL/站上MA20占比/新高新低）、MCL 麦克连指标、ARMS 阿姆氏指标（TRIN）、量能与涨跌停情绪（含晋级率/炸板率），叠加新浪行业/概念实时板块；所有标签为机械统计描述，不构成投资建议
          </p>
        </div>
        <div className="flex items-center gap-2 text-[11px] text-secondary">
          {data && <span>数据截至 <span className="text-primary">{data.data_latest}</span> · 区间 {data.range.start} ~ {data.range.end}（{data.range.days} 个交易日）</span>}
          <button onClick={() => void rebuild()} disabled={!!busy && !busy.startsWith('已')} className="rounded-btn border border-border px-2.5 py-1.5 text-xs text-secondary hover:bg-surface disabled:opacity-60">重算指标</button>
        </div>
      </div>

      <div className="min-h-0 flex-1 space-y-3 overflow-auto px-4 py-3">
        {err && <div className="rounded-btn border border-rose-500/40 bg-rose-500/10 px-3 py-1.5 text-xs text-rose-400">{err}</div>}
        {busy && <div className="text-[11px] text-secondary">{busy}</div>}
        {loading && !data && <div className="py-10 text-center text-sm text-muted">正在计算全市场广度指标（首次约数秒）…</div>}

        {data && (
          <>
            {/* 指数条 */}
            <div className="flex flex-wrap gap-2">
              {data.latest_indices.map(it => (
                <div key={it.symbol} className="flex items-center gap-2 rounded-btn border border-border bg-surface/60 px-2.5 py-1 text-xs">
                  <span className="text-secondary">{it.name}</span>
                  <span className="font-mono text-primary">{it.close}</span>
                  <span className={pctCls(it.pct)}>{fmtPct(it.pct)}</span>
                </div>
              ))}
            </div>

            {/* 今日盘中实时（新浪） */}
            <div className="flex flex-wrap items-center gap-x-4 gap-y-1 rounded-card border border-border bg-surface/40 px-3 py-2 text-xs">
              <span className="font-medium text-primary">今日盘中实时</span>
              {live?.ok ? (
                <>
                  <span className="text-secondary">上涨 <span className="text-rose-400">{live.up}</span> / 下跌 <span className="text-emerald-400">{live.down}</span> / 平 {live.flat}</span>
                  <span className="text-secondary">上涨占比 <span className="text-primary">{live.up_ratio ?? '—'}%</span></span>
                  <span className="text-secondary">成交额 <span className="text-primary">{live.amount_yi ?? '—'} 亿</span></span>
                  <span className="text-secondary">实时 ARMS <span className="text-primary">{live.arms_live ?? '—'}</span></span>
                  <span className="text-secondary">涨停/跌停估算 {live.limit_up_est} / {live.limit_down_est}</span>
                  <span className="text-muted">快照 {live.at}（新浪 hs_a，{live.total} 只；估算口径为 |涨跌幅|≥9.8%）</span>
                  <button onClick={() => void loadLive(true)} className="rounded-btn border border-border px-2 py-0.5 text-[11px] text-secondary hover:bg-surface">刷新</button>
                </>
              ) : (
                live?.error ? <span className="text-[11px] text-muted">实时快照获取失败：{live.error}</span> : <span className="text-[11px] text-muted">加载中…</span>
              )}
            </div>

            {/* 股指期货基差（新浪实时） */}
            {data.futures?.ok && (data.futures.items?.length || 0) > 0 && (
              <div className="rounded-card border border-border bg-surface/40 p-2">
                <div className="mb-1 flex flex-wrap items-center gap-x-4 gap-y-1 px-1 text-[11px] text-secondary">
                  <span className="font-medium text-primary">股指期货基差（升贴水）</span>
                  {(data.futures.items || []).map(it => (
                    <span key={it.code}>
                      {it.code} <span className={pctCls(it.fut_pct)}>{it.fut_price}</span>
                      <span className="text-muted"> / 现货 {it.spot_price}</span>
                      <span className="text-muted"> · 基差 </span><span className={pctCls(it.basis)}>{it.basis > 0 ? '+' : ''}{it.basis}</span>
                      <span className={pctCls(it.basis_pct)}>（{fmtPct(it.basis_pct)}）</span>
                      {it.basis_chg != null && <span className="text-muted"> 较昨收{it.basis_chg < 0 ? '扩大' : '收窄'}{Math.abs(it.basis_chg)}pct</span>}
                    </span>
                  ))}
                  <span className="text-muted">截至 {data.futures.trade_date} {data.futures.trade_time}（新浪期货主力连续 vs 现货指数；每日快照累积 {data.futures.history?.dates.length || 0} 天）</span>
                </div>
                {(data.futures.history?.dates.length || 0) > 1
                  ? <BasisChart f={data.futures} />
                  : <div className="px-1 pb-1 text-[10px] text-muted">基差率历史曲线将从今天起每日自动存一份快照，累积 2 天以上后显示趋势图。</div>}
              </div>
            )}

            {/* 综合状态 + 信号列表 */}
            <div className="grid grid-cols-1 gap-3 lg:grid-cols-3">
              <div className={`flex flex-col rounded-card border p-3 ${toneCls(v?.tone || 'neutral')}`}>
                <div className="text-[11px] opacity-80">综合状态（五维温度 ±10）</div>
                <div className="mt-1 flex items-baseline gap-2">
                  <span className="text-2xl font-semibold">{v?.label}</span>
                  <span className="font-mono text-sm">{(v?.score ?? 0) > 0 ? `+${v?.score}` : v?.score}</span>
                </div>
                <div className="mt-2 text-[11px] leading-4 opacity-90">{v?.summary}</div>
                {data.divergence && (
                  <div className="mt-2 rounded border border-current/20 bg-black/10 px-2 py-1.5 text-[11px] leading-4">
                    <span className="font-medium">{data.divergence.label}：</span>{data.divergence.detail}
                  </div>
                )}
              </div>
              <div className="overflow-hidden rounded-card border border-border lg:col-span-2">
                <table className="w-full text-xs">
                  <thead className="bg-surface text-secondary"><tr><th className="px-3 py-1.5 text-left">观测项</th><th className="px-2 py-1.5 text-left">状态</th><th className="px-2 py-1.5 text-left">最新读数</th><th className="px-3 py-1.5 text-left">口径/阈值</th></tr></thead>
                  <tbody>
                    {data.signals.map(s => (
                      <tr key={s.key} className="border-t border-border align-top">
                        <td className="whitespace-nowrap px-3 py-1.5 text-primary">{s.title}</td>
                        <td className="px-2 py-1.5"><SignalBadge tone={s.tone} label={s.label} /></td>
                        <td className="px-2 py-1.5 text-secondary">{s.value}</td>
                        <td className="px-3 py-1.5 text-[10px] leading-4 text-muted">{s.desc}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </div>

            {/* KPI 卡片 */}
            <div className="grid grid-cols-2 gap-2 md:grid-cols-4">
              {kpis.map(k => (
                <div key={k.label} className="rounded-card border border-border bg-surface/40 px-3 py-2">
                  <div className="text-[11px] text-muted">{k.label}</div>
                  <div className={`mt-0.5 text-base font-semibold ${k.cls || 'text-primary'}`}>{k.value}</div>
                  {k.sub && <div className="mt-0.5 text-[10px] leading-4 text-secondary">{k.sub}</div>}
                </div>
              ))}
            </div>

            {/* 图表区 */}
            <div className="flex items-center gap-2 text-xs text-secondary">
              区间
              {[60, 120, 250].map(d => (
                <button key={d} onClick={() => { setDays(d); void load(d) }} className={`rounded-btn border px-2 py-1 text-[11px] ${days === d ? 'border-accent/60 bg-accent/10 text-accent' : 'border-border text-secondary hover:bg-surface'}`}>{d} 日</button>
              ))}
              {data.notes && <span className="text-[10px] text-muted">{data.notes.warmup}</span>}
            </div>

            <div className="grid grid-cols-1 gap-3 xl:grid-cols-2">
              <div className="rounded-card border border-border bg-surface/40 p-2">
                <div className="mb-1 px-1 text-[11px] text-secondary">上证指数 vs 腾落线 ADL（价格与广度的同步性 / 背离）</div>
                <IndexAdlChart h={h} />
              </div>
              <div className="rounded-card border border-border bg-surface/40 p-2">
                <div className="mb-1 px-1 text-[11px] text-secondary">MCL 麦克连指标（EMA19−EMA39，红正绿负）＋ MCL 累积和；虚线 ±25 / ±35 为超买超卖区</div>
                <MclChart h={h} />
              </div>
              <div className="rounded-card border border-border bg-surface/40 p-2">
                <div className="mb-1 px-1 text-[11px] text-secondary">ARMS 阿姆氏指标（TRIN）当日 / 4日 / 21日 / 55日均线；虚线 0.7 / 0.85 / 1.1 / 1.25</div>
                <ArmsChart h={h} />
              </div>
              <div className="rounded-card border border-border bg-surface/40 p-2">
                <div className="mb-1 px-1 text-[11px] text-secondary">市场宽度：上涨/下跌家数（柱）＋ 站上MA20占比（线）＋ 成交额（下格）</div>
                <BreadthChart h={h} />
              </div>
              <div className="rounded-card border border-border bg-surface/40 p-2 xl:col-span-2">
                <div className="mb-1 px-1 text-[11px] text-secondary">短线情绪：涨停/跌停家数（跌停向下画）＋ 最高连板（阶梯线）＋ 晋级率 / 炸板率（主板估算，右轴%）</div>
                <LimitChart h={h} />
              </div>
              {data.margin?.available && data.margin.latest && data.margin.history && (
                <>
                  <div className="rounded-card border border-border bg-surface/40 p-2 xl:col-span-2">
                    <div className="mb-1 flex flex-wrap items-center gap-x-4 gap-y-1 px-1 text-[11px] text-secondary">
                      <span className="text-secondary">两融杠杆资金：融资余额（线）＋ 融资净买入（柱，红正绿负，右轴亿）</span>
                      <span>两融余额 <span className="text-primary">{data.margin.latest.rzrqye_yi} 亿</span></span>
                      <span>融资余额 <span className="text-primary">{data.margin.latest.rzye_yi} 亿</span></span>
                      <span>当日融资净买入 <span className={pctCls(data.margin.latest.rzjme_yi)}>{data.margin.latest.rzjme_yi ?? '—'} 亿</span></span>
                      <span>近5日累计 <span className={pctCls(data.margin.latest.rzjme5_yi)}>{data.margin.latest.rzjme5_yi ?? '—'} 亿</span></span>
                      <span>占流通市值 <span className="text-primary">{data.margin.latest.rzyezb ?? '—'}%</span></span>
                      <span className="text-muted">截至 {data.margin.latest.date}（东财两融，通常滞后 1 个交易日）</span>
                    </div>
                    <MarginChart m={data.margin} />
                  </div>
                </>
              )}
            </div>

            {/* 板块实时（东财） */}
            <div className="space-y-2">
              <div className="flex items-center justify-between">
                <div className="text-xs font-medium text-primary">板块热度（实时 · 补齐原看板空白的板块数据）</div>
                <div className="flex items-center gap-2 text-[11px] text-muted">
                  {sectors?.at && <span>更新 {sectors.at}</span>}
                  <button onClick={() => void loadSectors(true)} className="rounded-btn border border-border px-2 py-0.5 text-[11px] text-secondary hover:bg-surface">刷新板块</button>
                </div>
              </div>
              {sectors?.ok && (sectors.industry?.length || 0) > 0 && <SectorCard title="行业板块" items={sectors.industry || []} />}
              {sectors?.ok && (sectors.concept?.length || 0) > 0 && <SectorCard title="概念板块" items={sectors.concept || []} />}
              {sectors?.errors && sectors.errors.length > 0 && sectors.errors.map((e, i) => <div key={i} className="text-[11px] text-rose-400">{e}</div>)}
            </div>

            <div className="text-[11px] text-muted">
              口径：本地 kline_daily 全市场 A 股（含北交所）自算，MCL = EMA19(上涨−下跌家数)−EMA39(…)，累积和从样本首日起算；ARMS = (上涨/下跌)/(上涨量/下跌量)；今日盘中实时为新浪 hs_a 快照。仅客观统计，不构成投资建议。
            </div>
          </>
        )}
      </div>
    </div>
  )
}