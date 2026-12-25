import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import * as echarts from 'echarts'

const API = '/api/custom/etf-rotation'

interface Holding { code: string; name: string; weight: number }
interface Trade { date: string; from: Holding[]; to: Holding[]; turnover: number | null; fee: number | null }
interface TimelineLeg { date: string; end: string | null; weights: Holding[]; equity_at_open?: number; ret_after_fee?: number | null; turnover?: number | null }
interface ScoreRow { code: string; name: string; momentum: number; rank: number; selected: boolean }
interface Stats {
  total_return?: number; annual_return?: number; volatility?: number; sharpe?: number; max_drawdown?: number
  calmar?: number; daily_win_rate?: number; days?: number; start?: string; end?: string
}
interface Result {
  params: Record<string, any>
  stats: Stats
  benchmark: { curves: Record<string, number[]>; stats: Record<string, Stats> }
  curve: number[]
  drawdown: number[]
  dates: string[]
  timeline: TimelineLeg[]
  trades: Trade[]
  trade_count: number
  latest_scores: ScoreRow[]
  pool: { code: string; name: string }[]
  missing: string[]
  latest_date: string
  updated_at: string
}

interface OverviewResp { ok: boolean; ready?: boolean; result?: Result; error?: string; default_params?: Record<string, any> }

const COLORS: Record<string, string> = { '策略净值': '#f59e0b', '沪深300ETF': '#60a5fa', '6只等权持有': '#34d399' }
const MUTED = '#8a94a6'

function pct(v: number | null | undefined, digits = 2): string {
  if (v === null || v === undefined || Number.isNaN(v)) return '—'
  return `${v >= 0 ? '+' : ''}${(v * 100).toFixed(digits)}%`
}
function pctCls(v: number | null | undefined): string {
  if (v === null || v === undefined) return 'text-muted'
  return v > 0 ? 'text-rose-400' : v < 0 ? 'text-emerald-400' : 'text-secondary'
}

function EquityChart({ result }: { result: Result }) {
  const boxRef = useRef<HTMLDivElement | null>(null)
  const chartRef = useRef<echarts.ECharts | null>(null)
  useEffect(() => {
    const el = boxRef.current
    if (!el) return
    if (!chartRef.current) chartRef.current = echarts.init(el)
    const ch = chartRef.current
    const { dates, curve, benchmark, drawdown } = result
    const series: any[] = [
      {
        name: '策略净值', type: 'line', data: curve, xAxisIndex: 0, yAxisIndex: 0,
        showSymbol: false, lineStyle: { width: 2, color: COLORS['策略净值'] }, itemStyle: { color: COLORS['策略净值'] },
      },
    ]
    for (const [k, v] of Object.entries(benchmark?.curves || {})) {
      series.push({
        name: k, type: 'line', data: v, xAxisIndex: 0, yAxisIndex: 0,
        showSymbol: false, lineStyle: { width: 1.2, color: COLORS[k] || '#94a3b8', type: k === '沪深300ETF' ? 'dashed' : 'solid' },
        itemStyle: { color: COLORS[k] || '#94a3b8' },
      })
    }
    series.push({
      name: '回撤', type: 'line', data: drawdown, xAxisIndex: 1, yAxisIndex: 1,
      showSymbol: false, lineStyle: { width: 1, color: '#f04438' }, areaStyle: { color: 'rgba(240,68,56,0.22)' }, itemStyle: { color: '#f04438' },
    })
    ch.setOption({
      animation: false,
      backgroundColor: 'transparent',
      legend: { top: 0, left: 4, itemWidth: 14, itemHeight: 8, textStyle: { color: MUTED, fontSize: 11 } },
      tooltip: {
        trigger: 'axis', axisPointer: { type: 'cross' }, backgroundColor: 'rgba(20,22,28,0.94)', borderColor: '#333a46',
        textStyle: { color: '#e5e7eb', fontSize: 11 },
        valueFormatter: (v: any) => (typeof v === 'number' ? v.toFixed(3) : String(v)),
      },
      grid: [
        { left: 52, right: 16, top: 28, height: '52%' },
        { left: 52, right: 16, top: '72%', bottom: 26 },
      ],
      xAxis: [
        { type: 'category', data: dates, boundaryGap: false, axisLine: { lineStyle: { color: 'rgba(138,148,166,0.25)' } }, axisLabel: { color: MUTED, fontSize: 10 }, axisTick: { show: false } },
        { type: 'category', gridIndex: 1, data: dates, boundaryGap: false, axisLine: { lineStyle: { color: 'rgba(138,148,166,0.25)' } }, axisLabel: { show: false }, axisTick: { show: false } },
      ],
      yAxis: [
        { type: 'value', scale: true, axisLabel: { color: MUTED, fontSize: 10 }, splitLine: { lineStyle: { color: 'rgba(138,148,166,0.14)' } } },
        { type: 'value', gridIndex: 1, max: 0, axisLabel: { color: MUTED, fontSize: 10, formatter: (v: number) => `${(v * 100).toFixed(0)}%` }, splitLine: { lineStyle: { color: 'rgba(138,148,166,0.10)' } } },
      ],
      axisPointer: { link: [{ xAxisIndex: 'all' }] },
      dataZoom: [{ type: 'inside', xAxisIndex: [0, 1] }],
      series,
    }, true)
  }, [result])
  useEffect(() => {
    const onResize = () => chartRef.current?.resize()
    window.addEventListener('resize', onResize)
    return () => {
      window.removeEventListener('resize', onResize)
      chartRef.current?.dispose()
      chartRef.current = null
    }
  }, [])
  return <div ref={boxRef} className="h-[360px] w-full" />
}

export function EtfRotation() {
  const [res, setRes] = useState<Result | null>(null)
  const [loading, setLoading] = useState(true)
  const [running, setRunning] = useState(false)
  const [err, setErr] = useState('')
  const [msg, setMsg] = useState('')
  const [lookback, setLookback] = useState(20)
  const [rebal, setRebal] = useState(5)
  const [topN, setTopN] = useState(2)
  const [trendMa, setTrendMa] = useState(20)
  const [absMom, setAbsMom] = useState(true)
  const [feeBps, setFeeBps] = useState(3)
  const [slipBps, setSlipBps] = useState(3)

  const load = useCallback(async () => {
    setLoading(true)
    setErr('')
    try {
      const r = await fetch(API + '/overview?auto=1', { credentials: 'include' })
      const j: OverviewResp = await r.json()
      if (!j.ok) throw new Error(j.error || '加载失败')
      if (j.result) {
        setRes(j.result)
        const p = j.result.params || {}
        if (p.lookback_days) setLookback(p.lookback_days)
        if (p.rebalance_days) setRebal(p.rebalance_days)
        if (p.top_n) setTopN(p.top_n)
        if (p.trend_ma !== undefined) setTrendMa(p.trend_ma)
        if (p.use_abs_momentum !== undefined) setAbsMom(!!p.use_abs_momentum)
      }
    } catch (e: any) {
      setErr(e?.message || String(e))
    } finally {
      setLoading(false)
    }
  }, [])

  useEffect(() => { void load() }, [load])

  const run = async () => {
    setRunning(true)
    setErr('')
    setMsg('正在拉取行情并回测…')
    try {
      const r = await fetch(API + '/run', {
        method: 'POST',
        credentials: 'include',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ lookback_days: lookback, rebalance_days: rebal, top_n: topN, trend_ma: trendMa, use_abs_momentum: absMom, fee_bps: feeBps, slippage_bps: slipBps }),
      })
      const j = await r.json()
      if (!j.ok) throw new Error(j.error || '回测失败')
      setRes(j.result)
      setMsg(`回测完成（${j.result.updated_at}）`)
    } catch (e: any) {
      setErr(e?.message || String(e))
      setMsg('')
    } finally {
      setRunning(false)
    }
  }

  const refreshData = async () => {
    setRunning(true)
    setErr('')
    setMsg('强制刷新 6 只 ETF 日K缓存…')
    try {
      const r = await fetch(API + '/refresh_data', { method: 'POST', credentials: 'include' })
      const j = await r.json()
      if (!j.ok) throw new Error(j.error || '刷新失败')
      await run()
    } catch (e: any) {
      setErr(e?.message || String(e))
      setRunning(false)
    }
  }

  const s = res?.stats
  const bench = res?.benchmark?.stats || {}
  const rows = useMemo(() => {
    const out: { name: string; st: Stats; cls: string }[] = []
    if (s) out.push({ name: '策略', st: s, cls: 'text-amber-400 font-semibold' })
    for (const k of Object.keys(bench)) out.push({ name: k, st: bench[k], cls: 'text-secondary' })
    return out
  }, [s, bench])

  const numCls = 'w-20 rounded-btn border border-border bg-surface px-2 py-1 text-xs text-primary outline-none focus:border-accent'

  return (
    <div className="flex h-full min-h-0 flex-col overflow-hidden bg-base">
      <div className="flex flex-wrap items-center justify-between gap-2 border-b border-border px-4 py-3">
        <div>
          <h1 className="text-base font-semibold text-primary">ETF 动量轮动</h1>
          <p className="mt-0.5 text-[11px] text-muted">
            用自选场外基金对应的 6 只场内 ETF 做横截面动量轮动：每隔 N 个交易日按过去 L 日涨幅排名买入前 K 只，跌破均线或动量为负时空仓；前复权日K（东财→腾讯→新浪），信号收盘计算、次日收盘成交
          </p>
        </div>
        <div className="flex items-center gap-2 text-[11px] text-secondary">
          {res && <span>数据截至 {res.latest_date} · 更新 {res.updated_at}</span>}
          <button onClick={() => void refreshData()} disabled={running} className="rounded-btn border border-border px-2.5 py-1.5 text-xs text-secondary hover:bg-surface disabled:opacity-60">刷新行情并重跑</button>
        </div>
      </div>

      <div className="flex flex-wrap items-end gap-3 border-b border-border px-4 py-2.5 text-xs">
        <label className="flex items-center gap-1.5 text-secondary">动量周期 L
          <input type="number" className={numCls} value={lookback} min={5} max={120} onChange={e => setLookback(Number(e.target.value))} />
        </label>
        <label className="flex items-center gap-1.5 text-secondary">调仓间隔(交易日)
          <input type="number" className={numCls} value={rebal} min={1} max={60} onChange={e => setRebal(Number(e.target.value))} />
        </label>
        <label className="flex items-center gap-1.5 text-secondary">持有只数 K
          <input type="number" className={numCls} value={topN} min={1} max={6} onChange={e => setTopN(Number(e.target.value))} />
        </label>
        <label className="flex items-center gap-1.5 text-secondary">趋势均线(0=关)
          <input type="number" className={numCls} value={trendMa} min={0} max={120} onChange={e => setTrendMa(Number(e.target.value))} />
        </label>
        <label className="flex items-center gap-1.5 text-secondary">
          <input type="checkbox" checked={absMom} onChange={e => setAbsMom(e.target.checked)} /> 动量为负不买
        </label>
        <label className="flex items-center gap-1.5 text-secondary">佣金bp
          <input type="number" className="w-16 rounded-btn border border-border bg-surface px-2 py-1 text-xs text-primary" value={feeBps} onChange={e => setFeeBps(Number(e.target.value))} />
        </label>
        <label className="flex items-center gap-1.5 text-secondary">滑点bp
          <input type="number" className="w-16 rounded-btn border border-border bg-surface px-2 py-1 text-xs text-primary" value={slipBps} onChange={e => setSlipBps(Number(e.target.value))} />
        </label>
        <button onClick={() => void run()} disabled={running || loading} className="rounded-btn border border-accent/50 bg-accent/10 px-3 py-1.5 font-medium text-accent hover:bg-accent/20 disabled:opacity-60">
          {running ? '运行中…' : '运行回测'}
        </button>
        {msg && <span className="text-[11px] text-secondary">{msg}</span>}
        {err && <span className="text-[11px] text-rose-400">{err}</span>}
      </div>

      <div className="min-h-0 flex-1 overflow-auto px-4 py-3">
        {loading && <div className="py-10 text-center text-sm text-muted">首次生成需拉取 6 只 ETF 多年日K，稍候…</div>}
        {!loading && res && (
          <div className="space-y-4">
            <div className="overflow-hidden rounded-card border border-border">
              <table className="w-full text-xs">
                <thead className="bg-surface text-secondary">
                  <tr>
                    <th className="px-3 py-1.5 text-left">对象</th>
                    <th className="px-2 py-1.5 text-right">总收益</th>
                    <th className="px-2 py-1.5 text-right">年化</th>
                    <th className="px-2 py-1.5 text-right">最大回撤</th>
                    <th className="px-2 py-1.5 text-right">夏普</th>
                    <th className="px-2 py-1.5 text-right">卡玛</th>
                    <th className="px-2 py-1.5 text-right">年化波动</th>
                    <th className="px-2 py-1.5 text-right">日胜率</th>
                    <th className="px-3 py-1.5 text-right">区间</th>
                  </tr>
                </thead>
                <tbody>
                  {rows.map(r => (
                    <tr key={r.name} className="border-t border-border">
                      <td className={`px-3 py-1.5 ${r.cls}`}>{r.name}</td>
                      <td className={`px-2 py-1.5 text-right ${pctCls(r.st.total_return)}`}>{pct(r.st.total_return)}</td>
                      <td className={`px-2 py-1.5 text-right ${pctCls(r.st.annual_return)}`}>{pct(r.st.annual_return)}</td>
                      <td className="px-2 py-1.5 text-right text-emerald-400">{pct(r.st.max_drawdown)}</td>
                      <td className="px-2 py-1.5 text-right text-primary">{r.st.sharpe ?? '—'}</td>
                      <td className="px-2 py-1.5 text-right text-primary">{r.st.calmar ?? '—'}</td>
                      <td className="px-2 py-1.5 text-right text-secondary">{pct(r.st.volatility)}</td>
                      <td className="px-2 py-1.5 text-right text-secondary">{r.st.daily_win_rate != null ? `${(r.st.daily_win_rate * 100).toFixed(1)}%` : '—'}</td>
                      <td className="px-3 py-1.5 text-right text-[10px] text-muted">{r.st.start} ~ {r.st.end}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>

            <div className="rounded-card border border-border bg-surface/40 p-2">
              <div className="mb-1 px-1 text-[11px] text-secondary">净值曲线（初始=1.0）与回撤 · 共 {res.trade_count} 次调仓 · 佣金+滑点 {(res.params.fee_bps ?? 0) + (res.params.slippage_bps ?? 0)}bp/单边</div>
              <EquityChart result={res} />
            </div>

            <div className="grid grid-cols-1 gap-4 lg:grid-cols-2">
              <div className="rounded-card border border-border">
                <div className="border-b border-border px-3 py-2 text-xs font-medium text-primary">最新信号（{res.dates[res.dates.length - 1]} 收盘计算，次日收盘执行）</div>
                <table className="w-full text-xs">
                  <thead className="bg-surface text-secondary">
                    <tr>
                      <th className="px-3 py-1.5 text-left">排名</th>
                      <th className="px-2 py-1.5 text-left">ETF</th>
                      <th className="px-2 py-1.5 text-left">名称</th>
                      <th className="px-2 py-1.5 text-right">过去 {res.params.lookback_days} 日涨幅</th>
                      <th className="px-3 py-1.5 text-right">是否入选</th>
                    </tr>
                  </thead>
                  <tbody>
                    {res.latest_scores.length === 0 && (
                      <tr><td colSpan={5} className="px-3 py-3 text-center text-muted">当日无 ETF 满足入选条件（全部空仓）</td></tr>
                    )}
                    {res.latest_scores.map(x => (
                      <tr key={x.code} className="border-t border-border">
                        <td className="px-3 py-1.5 text-secondary">#{x.rank}</td>
                        <td className="px-2 py-1.5 font-mono text-primary">{x.code}</td>
                        <td className="px-2 py-1.5 text-secondary">{x.name}</td>
                        <td className={`px-2 py-1.5 text-right ${pctCls(x.momentum)}`}>{pct(x.momentum)}</td>
                        <td className="px-3 py-1.5 text-right">{x.selected ? <span className="rounded bg-accent/15 px-1.5 py-0.5 text-accent">入选</span> : <span className="text-muted">未入选</span>}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
                {res.missing.length > 0 && <div className="px-3 py-2 text-[11px] text-rose-400">行情缺失未参与：{res.missing.join('、')}</div>}
              </div>

              <div className="rounded-card border border-border">
                <div className="border-b border-border px-3 py-2 text-xs font-medium text-primary">最近调仓记录</div>
                <div className="max-h-[260px] overflow-auto">
                  <table className="w-full text-xs">
                    <thead className="sticky top-0 bg-surface text-secondary">
                      <tr>
                        <th className="px-3 py-1.5 text-left">成交日</th>
                        <th className="px-2 py-1.5 text-left">卖出</th>
                        <th className="px-2 py-1.5 text-left">买入</th>
                      </tr>
                    </thead>
                    <tbody>
                      {[...res.trades].reverse().map((t, i) => (
                        <tr key={i} className="border-t border-border">
                          <td className="px-3 py-1.5 font-mono text-secondary">{t.date}</td>
                          <td className="px-2 py-1.5 text-emerald-400">{t.from.length ? t.from.map(h => h.name).join('、') : '—'}</td>
                          <td className="px-2 py-1.5 text-rose-400">{t.to.length ? t.to.map(h => h.name).join('、') : '空仓'}</td>
                        </tr>
                      ))}
                      {res.trades.length === 0 && <tr><td colSpan={3} className="px-3 py-3 text-center text-muted">区间内没有发生调仓</td></tr>}
                    </tbody>
                  </table>
                </div>
              </div>
            </div>

            <div className="text-[11px] text-muted">
              说明：回测为模型推演，不构成投资建议；QDII ETF（纳指科技/纳指100）存在溢价、汇率与美股休市日差异，实盘需额外考虑溢价率和场内流动性。参数建议对比 <span className="text-secondary">L=20/60、间隔=5/20、K=1/2</span> 观察是否稳健。
            </div>
          </div>
        )}
      </div>
    </div>
  )
}