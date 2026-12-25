import { useCallback, useEffect, useMemo, useRef, useState, type ReactNode } from 'react'
import { PageHeader } from '@/components/PageHeader'
import { cn } from '@/lib/cn'
import { KlineChart, IntradayChart, type KlinePoint, type KlineRealtime, type IntradayData } from '../shared/kline-charts'

/** 后端字段（与 backend/app/custom/stock_desk.py 对齐） */
interface Quote {
  name?: string; price: number | null; prev_close?: number | null; open?: number | null; high?: number | null; low?: number | null
  change: number | null; pct: number | null; amount_wan?: number | null; turnover?: number | null; time?: string | null
}
interface Tech {
  as_of?: string; bars?: number; last?: number | null; pct?: number | null
  ma5?: number | null; ma10?: number | null; ma20?: number | null; ma60?: number | null; ma_align?: string | null
  vs_ma20_pct?: number | null; vs_ma60_pct?: number | null; rsi14?: number | null
  macd?: { dif?: number | null; dea?: number | null; hist?: number | null; hist_prev?: number | null } | null
  vol_ratio5?: number | null; ret5?: number | null; ret20?: number | null; ret60?: number | null
  high20?: number | null; low20?: number | null; pos20_pct?: number | null; high60?: number | null; low60?: number | null
  recent?: { date: string; close: number; pct?: number | null }[]
  src?: string
}
interface StockRow {
  code: string; name: string; note?: string; created_at?: string
  quote: Quote | null; tech: Tech | null
  last_analysis?: { date?: string; id?: number; created_at?: string } | null
}
interface Analysis {
  id: number; date: string; code: string; name: string; content: string; created_at: string; snippet?: string
}
interface AutoCfg { auto_enabled: boolean; auto_time: string; last_auto_date?: string }
interface JobResult { code: string; name: string; id: number; content: string }
interface Job {
  job_id?: string; status?: string; stage?: string; error?: string; warnings?: string[]; duration_s?: number
  results?: JobResult[]; missing?: string[]; date?: string; source?: string
}

const API = '/api/custom/stock-desk'

async function req<T>(path: string, init?: RequestInit): Promise<T> {
  const res = await fetch(`${API}${path}`, { credentials: 'include', headers: { 'Content-Type': 'application/json', ...(init?.headers || {}) }, ...init })
  const text = await res.text()
  let json: any = {}
  try { json = text ? JSON.parse(text) : {} } catch { /* ignore */ }
  if (!res.ok || json?.ok === false) throw new Error(json?.detail || json?.error || `${res.status} ${res.statusText}`)
  return json as T
}

const fmt = (v: number | null | undefined, d = 2) => (v == null || Number.isNaN(v) ? '—' : v.toLocaleString('zh-CN', { minimumFractionDigits: d, maximumFractionDigits: d }))
const sign = (v: number | null | undefined, d = 2) => (v == null ? '—' : `${v > 0 ? '+' : ''}${Number(v).toFixed(d)}`)
const fmtAmt = (wan: number | null | undefined) => {
  if (wan == null) return '—'
  const yi = wan / 10000
  if (yi >= 1) return `${yi.toFixed(2)}亿`
  return `${wan.toFixed(0)}万`
}
const upDown = (v: number | null | undefined) => (v == null || v === 0 ? 'text-muted' : v > 0 ? 'text-bull' : 'text-bear')

/** 极简 Markdown 渲染：标题 / 列表 / 表格行 / 加粗 */
function MdLite({ text }: { text: string }) {
  const lines = (text || '').split(/\r?\n/)
  const inline = (s: string) => s.split(/(\*\*[^*]+\*\*)/g).map((seg, i) => (seg.startsWith('**') && seg.endsWith('**') ? <b key={i}>{seg.slice(2, -2)}</b> : <span key={i}>{seg}</span>))
  const out: ReactNode[] = []
  let list: string[] = []
  const flush = () => { if (list.length) { out.push(<ul key={`ul-${out.length}`} className="my-1 list-disc space-y-0.5 pl-5">{list.map((t, i) => <li key={i}>{inline(t)}</li>)}</ul>); list = [] } }
  lines.forEach((raw, i) => {
    const line = raw.trim()
    if (/^[-*]\s+/.test(line)) { list.push(line.replace(/^[-*]\s+/, '')); return }
    flush()
    if (!line) return
    if (/^#{1,4}\s+/.test(line)) out.push(<h4 key={i} className="mb-1 mt-2 text-[13px] font-semibold text-foreground">{inline(line.replace(/^#{1,4}\s+/, ''))}</h4>)
    else if (/^\|/.test(line)) { if (/^\|[\s:\-|]+\|$/.test(line)) return; out.push(<div key={i} className="border-b border-border/60 py-0.5 font-mono text-[11.5px]">{inline(line)}</div>) }
    else out.push(<p key={i} className="my-1">{inline(line)}</p>)
  })
  flush()
  return <div className="text-[12.5px] leading-relaxed text-secondary">{out}</div>
}

const VERDICT_COLOR = (text: string) => {
  if (text.includes('偏强观察')) return 'bg-rose-500/15 text-rose-400'
  if (text.includes('偏弱回避')) return 'bg-emerald-500/15 text-emerald-500'
  if (text.includes('中性观察')) return 'bg-elevated text-secondary'
  return 'bg-elevated text-muted'
}

export function StockDesk() {
  const [stocks, setStocks] = useState<StockRow[]>([])
  const [analyses, setAnalyses] = useState<Analysis[]>([])
  const [loading, setLoading] = useState(true)
  const [fetchedAt, setFetchedAt] = useState('')
  const [notice, setNotice] = useState('')
  const [code, setCode] = useState('')
  const [note, setNote] = useState('')
  const [running, setRunning] = useState(false)
  const [stage, setStage] = useState('')
  const [jobRes, setJobRes] = useState<Job | null>(null)
  const [activeDate, setActiveDate] = useState('')
  const [activeCode, setActiveCode] = useState('')
  const [cfg, setCfg] = useState<AutoCfg>({ auto_enabled: false, auto_time: '15:10' })
  const [cfgSaving, setCfgSaving] = useState(false)
  const [query, setQuery] = useState('')
  const [sugs, setSugs] = useState<{ code: string; name: string }[]>([])
  const [runs, setRuns] = useState<{ job_id: string; date: string; source: string; status: string; duration_s?: number | null; created_at?: string; error?: string; warnings?: string[] }[]>([])
  const [jobStage, setJobStage] = useState('')
  // ---- K线面板 ----
  const [chartCode, setChartCode] = useState('')
  const [kTab, setKTab] = useState<'day' | 'intraday'>('day')
  const [kRange, setKRange] = useState(180)
  const [kl, setKl] = useState<{ code: string; name: string; klines: KlinePoint[] } | null>(null)
  const [klRt, setKlRt] = useState<KlineRealtime | null>(null)
  const [klLive, setKlLive] = useState(false)
  const [klLoading, setKlLoading] = useState(false)
  const [klErr, setKlErr] = useState('')
  const [klAt, setKlAt] = useState('')
  const [intr, setIntr] = useState<IntradayData | null>(null)
  const [intrLoading, setIntrLoading] = useState(false)
  const [intrErr, setIntrErr] = useState('')
  const [intrDay, setIntrDay] = useState(0)
  const [intrMode, setIntrMode] = useState<'line' | 'm5'>('line')
  const [intrAt, setIntrAt] = useState('')
  const [aiAdv, setAiAdv] = useState<{ status: 'running' | 'ok' | 'error'; content?: string; error?: string } | null>(null)
  const [aiAdvAt, setAiAdvAt] = useState('')
  const aiPollRef = useRef(0)

  const toast = useCallback((msg: string) => {
    setNotice(msg)
    window.setTimeout(() => setNotice(prev => (prev === msg ? '' : prev)), 3600)
  }, [])

  const loadStocks = useCallback(async () => {
    try {
      const j = await req<{ items: StockRow[]; fetched_at: string }>('/stocks')
      setStocks(j.items || []); setFetchedAt(j.fetched_at || '')
    } catch (e: any) { toast(`加载观察股失败：${e.message}`) }
  }, [toast])

  const loadAnalyses = useCallback(async () => {
    try {
      const j = await req<{ items: Analysis[] }>('/analyses?limit=120')
      setAnalyses(j.items || [])
    } catch { /* ignore */ }
  }, [])

  const loadCfg = useCallback(async () => {
    try { setCfg(await req<AutoCfg>('/config')) } catch { /* ignore */ }
  }, [])

  const fetchStockKline = useCallback(async (code: string, silent = false) => {
    if (!code) { setKl(null); setKlErr(''); setKlRt(null); setKlLive(false); return }
    if (!silent) { setKlLoading(true); setKlErr('') }
    try {
      const j = await req<{ code: string; name: string; klines: KlinePoint[]; realtime?: KlineRealtime | null; live_bar?: boolean }>(`/kline?code=${code}&days=365`)
      setKl(j); setKlRt(j.realtime || null); setKlLive(!!j.live_bar)
      setKlAt(new Date().toLocaleTimeString('zh-CN', { hour12: false }))
    } catch (e: any) {
      if (!silent) { setKl(null); setKlErr(e?.message || 'K线加载失败'); setKlRt(null); setKlLive(false) }
    } finally { if (!silent) setKlLoading(false) }
  }, [])

  const fetchStockIntraday = useCallback(async (code: string, silent = false) => {
    if (!code) { setIntr(null); setIntrErr(''); return }
    if (!silent) { setIntrLoading(true); setIntrErr('') }
    try {
      const j = await req<IntradayData>(`/intraday?code=${code}&days=5`)
      setIntr(j); setIntrAt(new Date().toLocaleTimeString('zh-CN', { hour12: false }))
    } catch (e: any) {
      if (!silent) { setIntr(null); setIntrErr(e?.message || '分时加载失败') }
    } finally { if (!silent) setIntrLoading(false) }
  }, [])

  const loadRuns = useCallback(async () => {
    try { const j = await req<{ items: typeof runs }>('/runs?limit=10'); setRuns(j.items || []) } catch { /* ignore */ }
  }, [])

  const loadAll = useCallback(async (manual = false) => {
    setLoading(true)
    await Promise.all([loadStocks(), loadAnalyses(), loadCfg(), loadRuns()])
    setLoading(false)
    if (manual) toast('已刷新')
  }, [loadStocks, loadAnalyses, loadCfg, loadRuns, toast])

  useEffect(() => { void loadAll() }, [loadAll])

  // 默认展示第一只观察股的K线；列表变化后若当前选中不存在则回退
  useEffect(() => {
    if (stocks.length && !stocks.some(s => s.code === chartCode)) setChartCode(stocks[0].code)
    if (!stocks.length && chartCode) setChartCode('')
  }, [stocks, chartCode])

  useEffect(() => { setAiAdv(null); setAiAdvAt('') }, [chartCode])

  useEffect(() => {
    if (!chartCode) return
    setIntrDay(0)
    if (kTab === 'day') void fetchStockKline(chartCode)
    else void fetchStockIntraday(chartCode)
  }, [chartCode, kTab, fetchStockKline, fetchStockIntraday])

  const runStockAiAdvice = useCallback(async () => {
    if (!chartCode) return
    const cur = stocks.find(x => x.code === chartCode)
    const pollId = ++aiPollRef.current
    setAiAdv({ status: 'running' })
    try {
      const j = await req<{ ok: boolean; job_id: string }>('/kline/advice', { method: 'POST', body: JSON.stringify({ code: chartCode, name: cur?.name || '', note: cur?.note || '' }) })
      for (let i = 0; i < 120; i++) {
        await new Promise(r => window.setTimeout(r, 2000))
        if (aiPollRef.current !== pollId) return
        const st = await req<{ status: string; content?: string; error?: string }>(`/kline/advice/${j.job_id}`)
        if (aiPollRef.current !== pollId) return
        if (st.status === 'ok') { setAiAdv({ status: 'ok', content: st.content }); setAiAdvAt(new Date().toLocaleTimeString('zh-CN', { hour12: false })); void loadAnalyses(); return }
        if (st.status === 'error') { setAiAdv({ status: 'error', error: st.error || 'AI 分析失败' }); return }
      }
      setAiAdv({ status: 'error', error: '分析超时（超过 4 分钟），请稍后重试' })
    } catch (e: any) { setAiAdv({ status: 'error', error: e?.message || 'AI 分析请求失败' }) }
  }, [chartCode, stocks, loadAnalyses])

  // 交易时段每 20 秒静默刷新当前K线/分时
  useEffect(() => {
    if (!chartCode) return
    const timer = window.setInterval(() => {
      const d = new Date(); const wd = d.getDay(); const hm = d.getHours() * 100 + d.getMinutes()
      const trading = wd >= 1 && wd <= 5 && ((hm >= 925 && hm <= 1132) || (hm >= 1300 && hm <= 1502))
      if (!trading) return
      if (kTab === 'day') void fetchStockKline(chartCode, true)
      else void fetchStockIntraday(chartCode, true)
    }, 20000)
    return () => window.clearInterval(timer)
  }, [chartCode, kTab, fetchStockKline, fetchStockIntraday])

  // 输入名称/拼音/代码 → 腾讯 smartbox 搜索 A 股候选（250ms 防抖）
  useEffect(() => {
    const q = query.trim()
    if (!q) { setSugs([]); return }
    const t = window.setTimeout(() => {
      void req<{ items: { code: string; name: string }[] }>(`/search?q=${encodeURIComponent(q)}`)
        .then(j => setSugs(j.items || []))
        .catch(() => setSugs([]))
    }, 250)
    return () => window.clearTimeout(t)
  }, [query])

  const pickSug = (it: { code: string; name: string }) => {
    setCode(it.code); setQuery(`${it.name} ${it.code}`); setSugs([])
  }

  const addStock = async () => {
    const picked = sugs.find(it => query.includes(it.code))
    const c = (code.trim() || picked?.code || query.match(/\d{6}/)?.[0] || '').trim()
    if (!/^\d{6}$/.test(c)) { toast('请输入股票名称/拼音或 6 位代码，并从候选中选择（如 茅台 → 600519）'); return }
    try {
      const j = await req<{ action: string; name: string }>('/stocks', { method: 'POST', body: JSON.stringify({ code: c, note: note.trim() }) })
      toast(`${j.action === 'updated' ? '已更新' : '已添加'}观察股：${j.name}（${c}）`)
      setCode(''); setQuery(''); setSugs([]); setNote('')
      await loadStocks()
    } catch (e: any) { toast(`添加失败：${e.message}`) }
  }

  const delStock = async (s: StockRow) => {
    if (!window.confirm(`确认从观察列表移除 ${s.name}（${s.code}）？（历史分析记录保留）`)) return
    try {
      await req('/stocks/delete', { method: 'POST', body: JSON.stringify({ code: s.code }) })
      toast('已移除'); if (activeCode === s.code) setActiveCode(''); if (chartCode === s.code) setChartCode('')
      await loadStocks()
    } catch (e: any) { toast(`移除失败：${e.message}`) }
  }

  const runAnalyze = async (codes?: string[]) => {
    if (running) return
    if (stocks.length === 0) { toast('请先添加观察股'); return }
    setRunning(true); setJobRes(null); setStage('提交任务…')
    try {
      const res = await fetch(`${API}/analyze`, { method: 'POST', credentials: 'include', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(codes?.length ? { codes } : {}) })
      const start = await res.json().catch(() => null)
      if (!start?.job_id) throw new Error(start?.detail || start?.error || `${res.status} ${res.statusText}`)
      const jobId = start.job_id as string
      const deadline = Date.now() + 15 * 60 * 1000
      let finalJob: Job | null = null
      while (Date.now() < deadline) {
        await new Promise(r => window.setTimeout(r, 2000))
        const r2 = await fetch(`${API}/analyze/${jobId}`, { credentials: 'include' })
        const j2 = await r2.json().catch(() => null)
        if (!r2.ok || !j2 || j2.ok === false) throw new Error(j2?.error || j2?.detail || `${r2.status} ${r2.statusText}`)
        if (j2.stage) setStage(j2.stage)
        if (j2.status && j2.status !== 'running') { finalJob = j2 as Job; break }
      }
      if (!finalJob) throw new Error('等待超过 15 分钟仍未完成')
      setJobRes(finalJob)
      if (finalJob.status === 'ok') {
        toast(`今日逐股分析完成：${finalJob.results?.length || 0} 只${finalJob.missing?.length ? `，缺 ${finalJob.missing.length} 只` : ''}`)
        await Promise.all([loadStocks(), loadAnalyses(), loadRuns()])
        if (finalJob.date) { setActiveDate(finalJob.date); setActiveCode('') }
      } else {
        toast(`分析未成功：${finalJob.error || finalJob.status || '未知错误'}`)
      }
    } catch (e: any) {
      setJobRes({ status: 'error', error: e?.message || '网络异常' })
      toast(`分析失败：${e?.message || '网络异常'}`)
    } finally { setRunning(false); setStage(''); setJobStage(''); void loadRuns() }
  }

  const saveCfg = async (next: AutoCfg) => {
    setCfgSaving(true)
    try {
      const j = await req<AutoCfg>('/config', { method: 'POST', body: JSON.stringify({ auto_enabled: next.auto_enabled, auto_time: next.auto_time }) })
      setCfg({ auto_enabled: j.auto_enabled, auto_time: j.auto_time, last_auto_date: j.last_auto_date })
      toast(j.auto_enabled ? `已开启：交易日 ${j.auto_time} 自动逐股分析` : '已关闭自动分析')
    } catch (e: any) { toast(`保存设置失败：${e.message}`) } finally { setCfgSaving(false) }
  }

  useEffect(() => {
    if (!running) { setJobStage(''); return }
    const t = window.setInterval(() => {
      void req<{ items: { status: string; stage?: string }[] }>('/runs?limit=1').then(j => {
        const last = j.items?.[0]
        if (last?.status === 'running' && last.stage) setJobStage(last.stage)
      }).catch(() => { /* ignore */ })
    }, 3000)
    return () => window.clearInterval(t)
  }, [running])

  const dates = useMemo(() => Array.from(new Set(analyses.map(a => a.date))).sort().reverse(), [analyses])
  const today = new Date(Date.now() + 8 * 3600 * 1000).toISOString().slice(0, 10)
  const todayCount = useMemo(() => new Set(analyses.filter(a => a.date === today).map(a => a.code)).size, [analyses, today])
  const showDate = activeDate || dates[0] || ''
  const shown = useMemo(
    () => analyses.filter(a => a.date === showDate && (!activeCode || a.code === activeCode)),
    [analyses, showDate, activeCode],
  )
  const lastAnalysisAt = useMemo(() => analyses[0]?.created_at || '', [analyses])

  return (
    <div className="flex h-full flex-col overflow-hidden">
      <PageHeader
        title="个股观察台"
        subtitle="观察股行情 · 日K技术面 · dsh 内核每日逐股分析（数据：腾讯行情 / 东财，仅供参考不构成投资建议）"
        right={(
          <div className="flex items-center gap-2">
            <span className="hidden text-[11px] text-muted md:inline">{fetchedAt ? `行情更新于 ${fetchedAt}` : ''}</span>
            <button onClick={() => void loadAll(true)} disabled={loading} className="rounded-btn border border-border px-3 py-1.5 text-xs hover:border-accent/40 disabled:opacity-50">{loading ? '加载中…' : '刷新行情'}</button>
            <button onClick={() => void runAnalyze()} disabled={running || stocks.length === 0} className="rounded-btn bg-accent px-3 py-1.5 text-xs font-medium text-white hover:bg-accent/90 disabled:opacity-50">{running ? 'dsh 逐股分析中…' : '运行今日逐股分析'}</button>
          </div>
        )}
      />

      <div className="flex-1 space-y-3 overflow-auto p-4">
        {running && (
          <div className="rounded-card border border-accent/40 bg-accent/10 px-3 py-2 text-xs text-accent">
            dsh 内核运行中：{stage || '准备数据…'}（每批最多 4 只依次分析，可关闭页面稍后回来看结果）
          </div>
        )}

        {/* 汇总 */}
        <div className="grid grid-cols-2 gap-2 md:grid-cols-4">
          {[
            { k: '观察股', v: `${stocks.length} 只` },
            { k: '今日已分析', v: `${todayCount} / ${stocks.length} 只` },
            { k: '最近一次分析', v: lastAnalysisAt || '—' },
            { k: '每日自动分析', v: cfg.auto_enabled ? `交易日 ${cfg.auto_time}${cfg.last_auto_date ? ` · 上次 ${cfg.last_auto_date}` : ''}` : '未开启' },
          ].map(s => (
            <div key={s.k} className="rounded-card border border-border bg-surface px-3 py-2">
              <div className="text-[11px] text-muted">{s.k}</div>
              <div className="font-mono text-[15px] font-semibold">{s.v}</div>
            </div>
          ))}
        </div>

        {/* 观察股列表 */}
        <section className="rounded-card border border-border bg-surface">
          <div className="flex flex-wrap items-center justify-between gap-2 border-b border-border px-4 py-2.5">
            <h2 className="text-sm font-semibold">我的观察股 <span className="ml-1 text-[11px] font-normal text-muted">（技术指标用日K前复权 120 根实时计算）</span></h2>
            <span className="text-[11px] text-muted">点某一行可只看该股的分析</span>
          </div>
          <div className="overflow-auto">
            <table className="w-full text-xs">
              <thead>
                <tr className="border-b border-border text-[11px] text-muted">
                  <th className="px-3 py-2 text-left font-normal">代码 / 名称</th>
                  <th className="px-2 py-2 text-right font-normal">现价</th>
                  <th className="px-2 py-2 text-right font-normal">今日涨跌</th>
                  <th className="px-2 py-2 text-right font-normal">成交额</th>
                  <th className="px-2 py-2 text-right font-normal">换手率</th>
                  <th className="px-2 py-2 text-left font-normal">均线排列</th>
                  <th className="px-2 py-2 text-right font-normal">RSI14</th>
                  <th className="px-2 py-2 text-left font-normal">MACD</th>
                  <th className="px-2 py-2 text-right font-normal">近5日</th>
                  <th className="px-2 py-2 text-right font-normal">近20日</th>
                  <th className="px-2 py-2 text-right font-normal">20日低 / 高</th>
                  <th className="px-2 py-2 text-right font-normal">20日位置</th>
                  <th className="px-2 py-2 text-left font-normal">最新分析</th>
                  <th className="px-2 py-2 text-right font-normal">操作</th>
                </tr>
              </thead>
              <tbody>
                {stocks.length === 0 && (
                  <tr><td colSpan={14} className="px-3 py-8 text-center text-muted">还没有观察股，在下方输入 6 位股票代码添加，例如 600519。</td></tr>
                )}
                {stocks.map(s => {
                  const q = s.quote, t = s.tech
                  const mac = t?.macd || {}
                  const alignCls = t?.ma_align === '多头排列' ? 'bg-rose-500/15 text-rose-400' : t?.ma_align === '空头排列' ? 'bg-emerald-500/15 text-emerald-500' : 'bg-elevated text-muted'
                  return (
                    <tr key={s.code} onClick={() => { setActiveCode(prev => (prev === s.code ? '' : s.code)); setChartCode(s.code) }} className={cn('cursor-pointer border-b border-border/50 hover:bg-elevated/40', activeCode === s.code && 'bg-accent/10')}>
                      <td className="px-3 py-2">
                        <div className="font-medium text-foreground">{s.name}</div>
                        <div className="font-mono text-[11px] text-muted">{s.code}{s.note ? ` · ${s.note}` : ''}</div>
                      </td>
                      <td className="px-2 py-2 text-right font-mono">{fmt(q?.price)}</td>
                      <td className={cn('px-2 py-2 text-right font-mono', upDown(q?.pct))}>{q?.pct == null ? '—' : `${sign(q.pct)}%`}</td>
                      <td className="px-2 py-2 text-right font-mono text-muted">{fmtAmt(q?.amount_wan)}</td>
                      <td className="px-2 py-2 text-right font-mono text-muted">{q?.turnover == null ? '—' : `${fmt(q.turnover)}%`}</td>
                      <td className="px-2 py-2">{t?.ma_align ? <span className={cn('rounded px-1.5 py-0.5 text-[10.5px]', alignCls)}>{t.ma_align}</span> : <span className="text-muted">—</span>}</td>
                      <td className="px-2 py-2 text-right font-mono">{t?.rsi14 == null ? '—' : fmt(t.rsi14, 1)}</td>
                      <td className="px-2 py-2 font-mono text-[11px]">{mac.dif == null ? <span className="text-muted">—</span> : <span className={cn((mac.dif ?? 0) >= (mac.dea ?? 0) ? 'text-rose-400' : 'text-emerald-500')}>{(mac.dif ?? 0) >= (mac.dea ?? 0) ? '多头' : '空头'} 柱{sign(mac.hist, 3)}</span>}</td>
                      <td className={cn('px-2 py-2 text-right font-mono', upDown(t?.ret5))}>{t?.ret5 == null ? '—' : `${sign(t.ret5)}%`}</td>
                      <td className={cn('px-2 py-2 text-right font-mono', upDown(t?.ret20))}>{t?.ret20 == null ? '—' : `${sign(t.ret20)}%`}</td>
                      <td className="px-2 py-2 text-right font-mono text-[11px] text-muted">{t ? `${fmt(t.low20)} / ${fmt(t.high20)}` : '—'}</td>
                      <td className="px-2 py-2 text-right font-mono text-muted">{t?.pos20_pct == null ? '—' : `${fmt(t.pos20_pct, 0)}%`}</td>
                      <td className="px-2 py-2 text-[11px] text-muted">{s.last_analysis?.date || '未分析'}</td>
                      <td className="px-2 py-2 text-right whitespace-nowrap">
                        <button onClick={e => { e.stopPropagation(); setActiveCode(s.code); void runAnalyze([s.code]) }} disabled={running} className="rounded-btn border border-border px-1.5 py-0.5 text-[11px] hover:border-accent/40 disabled:opacity-40">单独分析</button>
                        <button onClick={e => { e.stopPropagation(); void delStock(s) }} className="ml-1 rounded-btn border border-border px-1.5 py-0.5 text-[11px] text-muted hover:text-bear">移除</button>
                      </td>
                    </tr>
                  )
                })}
              </tbody>
            </table>
          </div>
          {/* 添加表单 */}
          <div className="grid grid-cols-1 items-end gap-2 border-t border-border p-3 md:grid-cols-[1fr_1.4fr_auto]">
            <div>
              <label className="text-[11px] text-muted">股票名称 / 拼音 / 6 位代码（搜索选择）</label>
              <div className="relative">
                <input value={query} onChange={e => { const v = e.target.value; setQuery(v); setCode(v.replace(/[^\d]/g, '').slice(0, 6)) }} onKeyDown={e => { if (e.key === 'Enter') void addStock() }} placeholder="如 茅台 / gzmt / 600519" className="mt-1 w-full rounded-btn border border-border bg-base px-3 py-1.5 font-mono text-sm outline-none focus:border-accent/50" />
                {sugs.length > 0 && (
                  <div className="absolute left-0 right-0 top-full z-30 mt-1 max-h-56 overflow-auto rounded-btn border border-border bg-surface shadow-lg">
                    {sugs.map(it => (
                      <button key={it.code} type="button" onMouseDown={e => { e.preventDefault(); pickSug(it) }} className="flex w-full items-center justify-between px-3 py-1.5 text-left text-xs hover:bg-elevated/60">
                        <span>{it.name}</span>
                        <span className="ml-2 font-mono text-[11px] text-muted">{it.code}</span>
                      </button>
                    ))}
                  </div>
                )}
              </div>
            </div>
            <div>
              <label className="text-[11px] text-muted">备注（观察理由 / 关注点，会带进个股分析）</label>
              <input value={note} onChange={e => setNote(e.target.value)} placeholder="选填，如：等回踩MA20观察" className="mt-1 w-full rounded-btn border border-border bg-base px-3 py-1.5 text-sm outline-none focus:border-accent/50" />
            </div>
            <button onClick={() => void addStock()} className="rounded-btn bg-accent px-4 py-1.5 text-sm font-medium text-white hover:bg-accent/90">添加观察</button>
          </div>
        </section>

        {/* 观察股 K 线 */}
        <section className="rounded-card border border-border bg-surface p-4">
          <div className="mb-2 flex flex-wrap items-center justify-between gap-2">
            <div>
              <div className="text-sm font-semibold">观察股 K 线{chartCode ? ` · ${(stocks.find(x => x.code === chartCode)?.name) || ''} ${chartCode}` : ''}</div>
              <div className="text-[11px] text-muted">{kTab === 'day' ? '前复权日K · MA5/10/20 · 成交量 · 盘中含今日实时K线' : '当日 1 分钟分时 · 价格/均价 · 分钟成交量 · 可切 5 分钟K · 可回看近 5 个交易日'}</div>
            </div>
            <div className="flex flex-wrap items-center gap-2">
              {chartCode && (
                <button
                  onClick={() => void runStockAiAdvice()}
                  disabled={aiAdv?.status === 'running'}
                  className="inline-flex items-center gap-1 rounded-btn border border-amber-500/50 bg-amber-500/10 px-2.5 py-1 text-[11px] font-medium text-amber-400 hover:bg-amber-500/20 disabled:opacity-60"
                  title="根据实时行情 + 当日分时 + 日K量价 + 技术指标，由 dsh 内核从股票技术层面给建议（仅供参考，不构成投资建议）"
                >{aiAdv?.status === 'running' ? 'AI 分析中…' : '✦ AI 技术建议'}</button>
              )}
              <div className="inline-flex overflow-hidden rounded-btn border border-border">
                {[{ k: 'day' as const, l: '日K线' }, { k: 'intraday' as const, l: '当日分时' }].map(t => (
                  <button key={t.k} onClick={() => setKTab(t.k)} className={cn('px-2.5 py-1 text-[11px]', kTab === t.k ? 'bg-accent text-white' : 'text-secondary hover:bg-elevated')}>{t.l}</button>
                ))}
              </div>
              {kTab === 'day' && (
                <div className="inline-flex overflow-hidden rounded-btn border border-border">
                  {[{ n: 30, l: '近1月' }, { n: 90, l: '近3月' }, { n: 180, l: '近半年' }, { n: 365, l: '近1年' }].map(r => (
                    <button key={r.n} onClick={() => setKRange(r.n)} className={cn('px-2.5 py-1 text-[11px]', kRange === r.n ? 'bg-accent text-white' : 'text-secondary hover:bg-elevated')}>{r.l}</button>
                  ))}
                </div>
              )}
            </div>
          </div>
          {stocks.length > 1 && (
            <div className="mb-2 flex flex-wrap items-center gap-1 text-[11px]">
              <span className="text-muted">切换观察股：</span>
              {stocks.map(x => (
                <button key={x.code} onClick={() => setChartCode(x.code)} className={cn('rounded-btn border px-1.5 py-0.5 text-[10.5px]', chartCode === x.code ? 'border-accent/60 bg-accent/15 text-accent' : 'border-border text-muted hover:border-accent/40')}>{x.name} <span className="font-mono">{x.code}</span></button>
              ))}
            </div>
          )}
          {aiAdv && (
            <div className={cn('mb-2 rounded-btn border p-3', aiAdv.status === 'error' ? 'border-bear/40 bg-bear/5' : 'border-amber-500/40 bg-amber-500/5')}>
              <div className="mb-1 flex flex-wrap items-center justify-between gap-2 text-xs">
                <b className="text-amber-400">✦ AI 技术建议 · {stocks.find(x => x.code === chartCode)?.name || ''} {chartCode}</b>
                <span className="flex items-center gap-2 text-[10.5px] text-muted">
                  {aiAdv.status === 'ok' && <span>生成于 {aiAdvAt} · 已存入下方「逐股分析」</span>}
                  <button onClick={() => setAiAdv(null)} className="hover:text-accent">收起</button>
                </span>
              </div>
              {aiAdv.status === 'running' && <div className="py-2 text-xs text-muted">dsh 内核正在读取实时行情、当日分时、日K量价与技术指标并生成技术面分析（通常 30–90 秒）…</div>}
              {aiAdv.status === 'error' && <div className="text-xs text-bear">{aiAdv.error}</div>}
              {aiAdv.status === 'ok' && <MdLite text={aiAdv.content || ''} />}
            </div>
          )}
          {!chartCode && <div className="py-12 text-center text-xs text-muted">添加观察股后，点观察列表任意一行即可查看它的 K 线与当日分时。</div>}
          {chartCode && kTab === 'day' && (
            <>
              {klRt && (
                <div className="mb-2 flex flex-wrap items-center gap-x-4 gap-y-1 rounded-btn border border-border bg-base/40 px-2.5 py-1.5 text-[11px]">
                  <span className="inline-flex items-center gap-1 font-semibold text-foreground">
                    <span className={cn('inline-block h-1.5 w-1.5 rounded-full', klLive ? 'animate-pulse bg-amber-400' : 'bg-muted')} />
                    实时 {fmt(klRt.price)} <span className={upDown(klRt.pct)}>{sign(klRt.pct)}%</span> <span className={upDown(klRt.pct)}>{sign(klRt.change)}</span>
                  </span>
                  <span className="text-muted">今开 <b className="font-mono text-secondary">{fmt(klRt.open || null)}</b></span>
                  <span className="text-muted">最高 <b className="font-mono text-rose-400">{fmt(klRt.high || null)}</b></span>
                  <span className="text-muted">最低 <b className="font-mono text-emerald-500">{fmt(klRt.low || null)}</b></span>
                  <span className="text-muted">昨收 <b className="font-mono text-secondary">{fmt(klRt.prev_close)}</b></span>
                  <span className="text-muted">成交量 <b className="font-mono text-secondary">{klRt.volume ? `${fmt(klRt.volume / 10000)}万手` : '—'}</b></span>
                  <span className="text-muted">成交额 <b className="font-mono text-secondary">{klRt.amount_wan ? fmtAmt(klRt.amount_wan) : '—'}</b></span>
                  <span className="text-muted">换手 <b className="font-mono text-secondary">{klRt.turnover ? `${fmt(klRt.turnover)}%` : '—'}</b></span>
                  <span className="ml-auto text-[10px] text-muted">
                    {klLive ? '盘中 · 最后一根为今日实时K线' : (klRt.is_today ? '未开盘 · 显示上一交易日K线' : `非交易日 · 最新行情 ${klRt.time || ''}`)}{klAt ? ` · 拉取 ${klAt}` : ''} · 交易时段每20秒自动刷新
                  </span>
                </div>
              )}
              {klLoading && <div className="py-14 text-center text-xs text-muted">K 线加载中…</div>}
              {!klLoading && klErr && <div className="py-14 text-center text-xs text-bear">{klErr}</div>}
              {!klLoading && !klErr && kl && kl.klines?.length > 0 && (
                <>
                  <div className="mb-1 flex flex-wrap items-center gap-3 text-[11px] text-muted">
                    <span>{kl.name}（{kl.code}）</span>
                    <span className="font-mono">最新 {kl.klines[kl.klines.length - 1].date}{kl.klines[kl.klines.length - 1].live ? '（实时）' : ''} 收 {fmt(kl.klines[kl.klines.length - 1].close)}</span>
                    <span className={upDown(kl.klines[kl.klines.length - 1].pct)}>{sign(kl.klines[kl.klines.length - 1].pct)}%</span>
                    <span>显示近 {Math.min(kRange, kl.klines.length)} 个交易日 / 共 {kl.klines.length} 天</span>
                  </div>
                  <KlineChart points={kl.klines} days={kRange} />
                </>
              )}
              {!klLoading && !klErr && !kl && <div className="py-14 text-center text-xs text-muted">暂无K线数据</div>}
            </>
          )}
          {chartCode && kTab === 'intraday' && (() => {
            const days = intr?.days || []
            const sel = days[Math.min(intrDay, Math.max(0, days.length - 1))]
            const pts = sel?.points || []
            const last = pts[pts.length - 1]
            const pc = sel?.prev_close ?? null
            const rt = sel?.is_today ? intr?.realtime : null
            const hi = pts.length ? Math.max(...pts.map(p => p.price)) : null
            const lo = pts.length ? Math.min(...pts.map(p => p.price)) : null
            const cumVol = last?.cum_vol ?? null
            const cumAmt = last?.cum_amount ?? null
            const pctLast = last && pc ? ((last.price - pc) / pc) * 100 : null
            const cells: [string, string, string][] = [
              ['现价', last ? fmt(last.price) : '—', last && pc ? upDown(last.price - pc) : ''],
              ['涨跌幅', pctLast == null ? '—' : `${sign(pctLast)}%`, upDown(pctLast)],
              ['均价', last?.avg == null ? '—' : fmt(last.avg, 3), ''],
              ['今开', fmt(rt?.open || pts[0]?.price || null), ''],
              ['最高', fmt(hi), 'text-rose-400'],
              ['最低', fmt(lo), 'text-emerald-500'],
              ['昨收', fmt(pc), ''],
              ['振幅', pc && hi != null && lo != null ? `${fmt(((hi - lo) / pc) * 100)}%` : '—', ''],
              ['成交量', cumVol == null ? '—' : `${fmt(cumVol / 10000)}万手`, ''],
              ['成交额', cumAmt == null ? '—' : `${fmt(cumAmt / 1e8)}亿`, ''],
              ['换手', rt?.turnover ? `${fmt(rt.turnover)}%` : '—', ''],
              ['时间', rt?.raw_time ? `${String(rt.raw_time).slice(8, 10)}:${String(rt.raw_time).slice(10, 12)}:${String(rt.raw_time).slice(12, 14)}` : (last?.t || '—'), ''],
            ]
            return (
              <>
                <div className="mb-2 flex flex-wrap items-center gap-x-2 gap-y-1 text-[11px]">
                  <span className={cn('rounded px-1.5 py-0.5 text-[10px]', sel?.is_today ? 'bg-amber-500/15 text-amber-400' : 'bg-elevated text-muted')}>{sel ? (sel.is_today ? `今日 ${sel.date}` : `${sel.date}（历史）`) : '—'}</span>
                  <span className="flex items-center gap-1">
                    {days.map((d, i) => (
                      <button key={d.date} onClick={() => setIntrDay(i)} className={cn('rounded-btn border px-1.5 py-0.5 text-[10.5px]', i === Math.min(intrDay, Math.max(0, days.length - 1)) ? 'border-accent/60 bg-accent/15 text-accent' : 'border-border text-muted hover:border-accent/40')}>{d.is_today ? '今日' : d.date.slice(5)}</button>
                    ))}
                  </span>
                  <span className="inline-flex overflow-hidden rounded-btn border border-border">
                    {[{ k: 'line' as const, l: '分时' }, { k: 'm5' as const, l: '5分钟K' }].map(t => (
                      <button key={t.k} onClick={() => setIntrMode(t.k)} className={cn('px-2 py-0.5 text-[10.5px]', intrMode === t.k ? 'bg-accent text-white' : 'text-secondary hover:bg-elevated')}>{t.l}</button>
                    ))}
                  </span>
                  <button onClick={() => void fetchStockIntraday(chartCode)} className="rounded border border-border px-1.5 py-0.5 text-[10.5px] text-muted hover:border-accent/40 hover:text-accent">刷新</button>
                </div>
                <div className="mb-2 grid grid-cols-3 gap-1.5 sm:grid-cols-6 xl:grid-cols-12">
                  {cells.map(c => (
                    <div key={c[0]} className="rounded-btn border border-border bg-base/40 px-2 py-1">
                      <div className="text-[10px] text-muted">{c[0]}</div>
                      <div className={cn('font-mono text-[12.5px] font-semibold text-foreground', c[2])}>{c[1]}</div>
                    </div>
                  ))}
                </div>
                {intrLoading && <div className="py-14 text-center text-xs text-muted">分时加载中…</div>}
                {!intrLoading && intrErr && <div className="py-14 text-center text-xs text-bear">{intrErr}</div>}
                {!intrLoading && !intrErr && pts.length > 0 && <IntradayChart points={pts} prevClose={pc} mode={intrMode} />}
                {pts.length > 0 && (
                  <div className="mt-1 flex flex-wrap items-center justify-between gap-2 text-[10.5px] text-muted">
                    <span>{intrMode === 'line' ? '1 分钟分时：红线为价格、橙线为均价、灰虚线为昨收；下方为每分钟成交量。' : '5 分钟 K 线：由当日 1 分钟数据聚合。'} 数据：腾讯分时{intrAt ? ` · 拉取 ${intrAt}` : ''} · 交易时段每20秒自动刷新</span>
                    <span>免费行情，可能有 1 分钟左右延迟，仅供参考不构成投资建议</span>
                  </div>
                )}
              </>
            )
          })()}
        </section>

        {/* 每日自动分析设置 */}
        <section className="rounded-card border border-border bg-surface p-3">
          <div className="flex flex-wrap items-center gap-3 text-xs">
            <span className="text-sm font-semibold">每日自动逐股分析</span>
            <label className="flex cursor-pointer items-center gap-1.5">
              <input type="checkbox" checked={cfg.auto_enabled} onChange={e => setCfg({ ...cfg, auto_enabled: e.target.checked })} className="accent-accent" />
              开启（周一至周五，每天只自动跑一次）
            </label>
            <label className="flex items-center gap-1.5 text-muted">
              时间
              <input type="time" value={cfg.auto_time} onChange={e => setCfg({ ...cfg, auto_time: e.target.value })} className="rounded-btn border border-border bg-base px-2 py-0.5 font-mono text-xs" />
            </label>
            <button onClick={() => void saveCfg(cfg)} disabled={cfgSaving} className="rounded-btn border border-accent/50 px-3 py-1 text-xs text-accent hover:bg-accent/10 disabled:opacity-50">{cfgSaving ? '保存中…' : '保存设置'}</button>
            <span className="text-[11px] text-muted">建议收盘后 15:10 以后；依赖本服务（:3018）处于运行状态，触发时会自动保存每只股票的分析到本页。</span>
          </div>
        </section>

        {/* 最近运行记录 */}
        {runs.length > 0 && (
          <section className="rounded-card border border-border bg-surface">
            <div className="flex items-center justify-between border-b border-border px-4 py-2.5">
              <h2 className="text-sm font-semibold">最近运行记录 <span className="ml-1 text-[11px] font-normal text-muted">（最近 {runs.length} 次，自动任务失败自动重试 1 次；后端启动时对当天漏跑自动补跑）</span></h2>
              {jobStage && <span className="text-[11px] text-accent">{jobStage}</span>}
            </div>
            <div className="overflow-auto">
              <table className="w-full text-xs">
                <thead><tr className="border-b border-border text-[11px] text-muted">
                  <th className="px-3 py-1.5 text-left font-normal">发起时间</th>
                  <th className="px-2 py-1.5 text-left font-normal">日期</th>
                  <th className="px-2 py-1.5 text-left font-normal">来源</th>
                  <th className="px-2 py-1.5 text-left font-normal">状态</th>
                  <th className="px-2 py-1.5 text-right font-normal">耗时</th>
                  <th className="px-3 py-1.5 text-left font-normal">说明</th>
                </tr></thead>
                <tbody>
                  {runs.map(r => (
                    <tr key={r.job_id} className="border-b border-border/50">
                      <td className="px-3 py-1.5 font-mono text-[11px] text-muted">{r.created_at || '—'}</td>
                      <td className="px-2 py-1.5 font-mono text-[11px]">{r.date}</td>
                      <td className="px-2 py-1.5 text-[11px]">{r.source === 'auto' ? '定时' : '手动'}</td>
                      <td className="px-2 py-1.5"><span className={cn('rounded-full px-1.5 py-0.5 text-[10.5px]', r.status === 'ok' ? 'bg-emerald-500/15 text-emerald-500' : r.status === 'running' ? 'bg-sky-500/15 text-sky-400' : 'bg-rose-500/15 text-rose-400')}>{r.status === 'ok' ? '成功' : r.status === 'running' ? '进行中' : '失败'}</span></td>
                      <td className="px-2 py-1.5 text-right font-mono text-[11px] text-muted">{r.duration_s == null ? '—' : `${r.duration_s}s`}</td>
                      <td className="px-3 py-1.5 text-[11px] text-muted">{r.error || (r.warnings?.length ? r.warnings.join('；') : '—')}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </section>
        )}

        {/* 逐股分析结果 */}
        <section className="rounded-card border border-border bg-surface">
          <div className="flex flex-wrap items-center justify-between gap-2 border-b border-border px-4 py-2.5">
            <h2 className="text-sm font-semibold">逐股分析 <span className="ml-1 text-[11px] font-normal text-muted">{showDate ? `${showDate} · ${shown.length} 只` : ''}{activeCode ? ` · 只看 ${activeCode}` : ''}</span></h2>
            <div className="flex flex-wrap items-center gap-1">
              {dates.slice(0, 10).map(d => (
                <button key={d} onClick={() => { setActiveDate(d); setActiveCode('') }} className={cn('rounded-btn border px-2 py-0.5 text-[11px]', showDate === d ? 'border-accent/60 bg-accent/10 text-accent' : 'border-border text-muted hover:border-accent/30')}>{d === today ? `今天 ${d}` : d}</button>
              ))}
              {activeCode && <button onClick={() => setActiveCode('')} className="rounded-btn border border-border px-2 py-0.5 text-[11px] text-muted hover:text-accent">看全部股票</button>}
            </div>
          </div>
          <div className="space-y-3 p-3">
            {jobRes?.status === 'error' && <div className="rounded-btn border border-bear/40 bg-bear/10 px-3 py-2 text-xs text-bear">本次运行失败：{jobRes.error}</div>}
            {jobRes?.status === 'ok' && (jobRes.warnings?.length ?? 0) > 0 && <div className="text-[11px] text-amber-500">提示：{jobRes.warnings?.join('；')}</div>}
            {shown.length === 0 && (
              <div className="py-8 text-center text-xs text-muted">
                {stocks.length === 0 ? '先添加观察股，再点右上角「运行今日逐股分析」。' : '这一天还没有分析结果。点右上角「运行今日逐股分析」或表内「单独分析」。'}
              </div>
            )}
            {shown.map(a => {
              const head = a.content.split(/\r?\n/).slice(0, 4).join(' ')
              return (
                <div key={a.id} className="rounded-btn border border-border bg-base/40 p-3">
                  <div className="mb-1 flex flex-wrap items-center gap-2">
                    <span className="text-sm font-semibold text-foreground">{a.name} <span className="ml-1 font-mono text-[11px] font-normal text-muted">{a.code}</span></span>
                    <span className={cn('rounded-full px-2 py-0.5 text-[10.5px]', VERDICT_COLOR(head))}>{head.match(/(偏强观察|中性观察|偏弱回避)/)?.[1] || '分析'}</span>
                    <span className="text-[11px] text-muted">{a.date}</span>
                    <span className="ml-auto text-[10.5px] text-muted">{a.created_at}</span>
                    <button onClick={async () => { await req('/analyses/delete', { method: 'POST', body: JSON.stringify({ id: a.id }) }); await loadAnalyses(); toast('已删除该条') }} className="rounded-btn border border-border px-1.5 py-0.5 text-[10.5px] text-muted hover:text-bear">删除</button>
                  </div>
                  <MdLite text={a.content} />
                </div>
              )
            })}
          </div>
        </section>

        <section className="rounded-card border border-border bg-surface p-4 text-[12px] leading-relaxed text-secondary">
          <div className="mb-1 text-sm font-semibold text-foreground">数据入口与 dsh 内核</div>
          <div className="font-mono text-[11.5px]">GET /api/custom/stock-desk/stocks · POST /api/custom/stock-desk/stocks</div>
          <div className="font-mono text-[11.5px]">POST /api/custom/stock-desk/analyze · GET /api/custom/stock-desk/analyze/&#123;job_id&#125;</div>
          <div className="font-mono text-[11.5px]">GET /api/custom/stock-desk/analyses · GET/POST /api/custom/stock-desk/config</div>
          <div className="mt-1 text-[11px] text-muted">dsh 内核（headless profile，与基金工作台同一套 @deepseek-ai/dsh 与 Key）按批分析（每批≤4只），输出按【代码 名称】标题拆分为每只股票独立分析并分别存档；全部分析仅供参考，不构成投资建议。</div>
        </section>
      </div>

      {notice && (
        <div className="pointer-events-none fixed bottom-6 left-1/2 z-[200] -translate-x-1/2 rounded-btn bg-foreground px-4 py-2 text-xs text-base shadow-lg">{notice}</div>
      )}
    </div>
  )
}