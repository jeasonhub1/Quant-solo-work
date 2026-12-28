import { useCallback, useEffect, useMemo, useState } from 'react'
import { PageHeader } from '@/components/PageHeader'
import { cn } from '@/lib/cn'

const API = '/api/custom/fund-playbook'

interface Level { label: string; price: number; dist_pct: number | null }
interface Plan { id: string; name: string; fit: string; levels: Level[]; action: string; risk: string }
interface Tech {
  as_of?: string | null
  last?: number | null
  ma5?: number | null; ma10?: number | null; ma20?: number | null; ma60?: number | null
  ma_align?: string | null
  rsi14?: number | null
  atr14?: number | null; atr_pct?: number | null
  pos20_pct?: number | null
  high20?: number | null; low20?: number | null; high60?: number | null; low60?: number | null
  ret20?: number | null; ret60?: number | null
  macd?: { dif?: number; dea?: number; hist?: number; hist_prev?: number | null } | null
}
interface ExItem {
  code: string; symbol?: string | null; name: string; basket?: string | null
  price: number | null; pct: number | null; change?: number | null
  amount_wan?: number | null; quote_time?: string | null
  cost: number | null; shares: number; in_fund_desk: boolean
  pnl_pct: number | null; market_value: number | null
  tech: Tech | null
  state: { label: string; tone: string; score: number; notes: string[]; pos20_txt: string } | null
  plans: Plan[]
  error?: string | null
  alert?: string | null
}
interface ExResp {
  ok: boolean; generated_at: string; source: string; count: number
  items: ExItem[]; disclaimer: string; quote_error?: string | null; error?: string
}
interface Basket { group: string; amount?: number; actual_pct: number | null; target_pct: number | null; diff_pt: number | null; is_watch?: boolean }
interface Strategy {
  id: string; name: string; category: string; tag: string
  baskets: string[]; horizon: string; risk: string
  fit: string; fit_detail: string; idea: string
  rules: string[]; params: Record<string, string>; caveat: string
  context: Basket[]
}
interface OtcResp {
  ok: boolean; generated_at: string
  summary: { fund_count?: number; otc_count?: number; total_assets?: number | null; invested_pct?: number | null; cash_pct?: number | null }
  baskets: Basket[]
  strategies: Strategy[]
  tips: string[]
  disclaimer: string
  error?: string
}

async function req<T>(path: string, init?: RequestInit): Promise<T> {
  const res = await fetch(API + path, { credentials: 'include', headers: { 'Content-Type': 'application/json' }, ...init })
  const text = await res.text()
  let data: any = null
  try { data = text ? JSON.parse(text) : null } catch { /* ignore */ }
  if (!res.ok || data?.ok === false) throw new Error(data?.error || data?.detail || `HTTP ${res.status}`)
  return data as T
}

const fmt = (v: number | null | undefined, d = 3) => (v == null || Number.isNaN(Number(v)) ? '—' : Number(v).toFixed(d))
const sign = (v: number | null | undefined, d = 2) => (v == null || Number.isNaN(Number(v)) ? '—' : `${v > 0 ? '+' : ''}${Number(v).toFixed(d)}`)
const fmtMoney = (v: number | null | undefined) => (v == null ? '—' : `${v < 0 ? '-' : ''}¥${Math.abs(Number(v)).toLocaleString('zh-CN', { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`)
const fmtWan = (v: number | null | undefined) => {
  if (v == null) return '—'
  if (v >= 10000) return `${(v / 10000).toFixed(2)} 亿`
  return `${Math.round(v).toLocaleString('zh-CN')} 万`
}
const upDown = (v: number | null | undefined) => (v == null || v === 0 ? 'text-muted' : v > 0 ? 'text-bull' : 'text-bear')
const toneCls = (tone: string | undefined) => (tone === 'bull' ? 'bg-red-500/15 text-bull' : tone === 'bear' ? 'bg-emerald-500/15 text-bear' : 'bg-elevated text-secondary')
const tagCls = (tag: string) => {
  if (tag.includes('首选') || tag.includes('核心')) return 'bg-amber-500/15 text-amber-500'
  if (tag.includes('推荐')) return 'bg-sky-500/15 text-sky-400'
  if (tag.includes('可选')) return 'bg-violet-500/15 text-violet-400'
  if (tag.includes('不推荐')) return 'bg-red-500/15 text-red-400'
  return 'bg-elevated text-secondary'
}
const fitCls = (fit: string) => {
  if (fit.startsWith('适合')) return 'bg-emerald-500/15 text-emerald-500'
  if (fit.startsWith('当前持仓已在用')) return 'bg-sky-500/15 text-sky-400'
  if (fit.startsWith('谨慎')) return 'bg-amber-500/15 text-amber-500'
  if (fit.startsWith('不推荐')) return 'bg-red-500/15 text-red-400'
  return 'bg-elevated text-secondary'
}

function MiniStat({ label, value, cls }: { label: string; value: string; cls?: string }) {
  return (
    <div className="rounded-btn border border-border/70 bg-base/50 px-2 py-1.5">
      <div className="text-[10.5px] text-muted">{label}</div>
      <div className={cn('font-mono text-[12.5px] font-medium', cls)}>{value}</div>
    </div>
  )
}

export function FundExchange() {
  const [tab, setTab] = useState<'exchange' | 'otc'>('exchange')
  const [ex, setEx] = useState<ExResp | null>(null)
  const [otc, setOtc] = useState<OtcResp | null>(null)
  const [loadingEx, setLoadingEx] = useState(false)
  const [loadingOtc, setLoadingOtc] = useState(false)
  const [err, setErr] = useState('')
  const [selected, setSelected] = useState<string | null>(null)
  const [addCode, setAddCode] = useState('')
  const [addCost, setAddCost] = useState('')
  const [busy, setBusy] = useState(false)
  const [costInput, setCostInput] = useState('')
  const [notice, setNotice] = useState('')

  const toast = useCallback((msg: string) => {
    setNotice(msg)
    window.setTimeout(() => setNotice(prev => (prev === msg ? '' : prev)), 3500)
  }, [])

  const loadEx = useCallback(async (force = false) => {
    setLoadingEx(true); setErr('')
    try {
      const j = await req<ExResp>(`/exchange${force ? '?force=1' : ''}`)
      setEx(j)
      setSelected(prev => (prev && j.items.some(i => i.code === prev) ? prev : (j.items.find(i => i.plans?.length)?.code || j.items[0]?.code || null)))
    } catch (e: any) {
      setErr(e?.message || '场内基金数据加载失败')
    } finally { setLoadingEx(false) }
  }, [])

  const loadOtc = useCallback(async (force = false) => {
    setLoadingOtc(true)
    try {
      const j = await req<OtcResp>(`/otc-strategies${force ? '?force=1' : ''}`)
      setOtc(j)
    } catch (e: any) {
      toast(`场外策略加载失败：${e?.message || '网络异常'}`)
    } finally { setLoadingOtc(false) }
  }, [toast])

  useEffect(() => { void loadEx(false) }, [loadEx])
  useEffect(() => { if (tab === 'otc' && !otc) void loadOtc(false) }, [tab, otc, loadOtc])

  const current = useMemo(() => ex?.items.find(i => i.code === selected) || null, [ex, selected])
  useEffect(() => { setCostInput(current?.cost != null ? String(current.cost) : '') }, [current?.code, current?.cost])

  const onAdd = async () => {
    const code = addCode.trim()
    if (!/^\d{6}$/.test(code)) { toast('请输入 6 位场内基金代码，如 510300'); return }
    setBusy(true)
    try {
      const j = await req<{ ok: boolean; action: string; code: string; name: string }>('/exchange/add', {
        method: 'POST',
        body: JSON.stringify({ code, cost: addCost.trim() || undefined }),
      })
      toast(`${j.action === 'added' ? '已加入' : '已更新'}：${j.name}（${j.code}）`)
      setAddCode(''); setAddCost('')
      await loadEx(true)
      setSelected(j.code)
    } catch (e: any) { toast(e?.message || '添加失败') } finally { setBusy(false) }
  }

  const onSaveCost = async () => {
    if (!current) return
    const raw = costInput.trim()
    setBusy(true)
    try {
      await req('/exchange/add', { method: 'POST', body: JSON.stringify({ code: current.code, cost: raw || undefined, clear_cost: !raw }) })
      toast(raw ? `已更新 ${current.name} 成本价 ${raw}` : `已清除 ${current.name} 成本价`)
      await loadEx(true)
    } catch (e: any) { toast(e?.message || '保存成本失败') } finally { setBusy(false) }
  }

  const onRemove = async (code: string, name: string) => {
    setBusy(true)
    try {
      await req('/exchange/remove', { method: 'POST', body: JSON.stringify({ code }) })
      toast(`已从场内观察池移除 ${name}（${code}）`)
      await loadEx(true)
    } catch (e: any) { toast(e?.message || '移除失败') } finally { setBusy(false) }
  }

  return (
    <div className="flex h-full flex-col overflow-hidden">
      <PageHeader
        title="场内基金与策略"
        subtitle="只看场内 ETF/LOF 的实时盯盘与三套卖出方案 · 场外基金策略推荐（仅作介绍与参考，不自动采纳、不自动调仓）"
        right={(
          <div className="flex items-center gap-2">
            {notice && <span className="hidden text-[11px] text-amber-500 md:inline">{notice}</span>}
            <button
              onClick={() => { if (tab === 'exchange') void loadEx(true); else void loadOtc(true) }}
              disabled={tab === 'exchange' ? loadingEx : loadingOtc}
              className="rounded-btn border border-border px-3 py-1.5 text-xs hover:border-accent/40 disabled:opacity-50"
            >
              {(tab === 'exchange' ? loadingEx : loadingOtc) ? '加载中…' : '刷新数据'}
            </button>
          </div>
        )}
      />

      <div className="flex-1 space-y-3 overflow-auto p-4">
        {/* 页签 */}
        <div className="inline-flex overflow-hidden rounded-btn border border-border bg-surface">
          {([['exchange', '只看场内基金'], ['otc', '场外基金策略推荐']] as const).map(([k, l]) => (
            <button
              key={k}
              onClick={() => setTab(k)}
              className={cn('px-4 py-1.5 text-xs font-medium transition-colors', tab === k ? 'bg-accent text-white' : 'text-secondary hover:bg-elevated')}
            >
              {l}
            </button>
          ))}
        </div>

        {tab === 'exchange' && (
          <>
            {err && <div className="rounded-card border border-red-500/30 bg-red-500/10 px-4 py-3 text-xs text-red-400">{err}</div>}

            {/* 添加场内基金 */}
            <section className="rounded-card border border-border bg-surface p-3">
              <div className="flex flex-wrap items-end gap-2">
                <div>
                  <label className="text-[11px] text-muted">场内代码（ETF / LOF）</label>
                  <input
                    value={addCode} onChange={e => setAddCode(e.target.value.replace(/\D/g, '').slice(0, 6))}
                    onKeyDown={e => { if (e.key === 'Enter') void onAdd() }}
                    placeholder="如 510300 / 159915 / 515180"
                    className="mt-1 w-[220px] rounded-btn border border-border bg-base px-3 py-1.5 font-mono text-sm outline-none focus:border-accent/50"
                  />
                </div>
                <div>
                  <label className="text-[11px] text-muted">我的成本价（选填，用于算浮盈）</label>
                  <input
                    value={addCost} onChange={e => setAddCost(e.target.value)}
                    type="number" min="0" step="0.001" placeholder="如 3.85"
                    className="mt-1 w-[180px] rounded-btn border border-border bg-base px-3 py-1.5 font-mono text-sm outline-none focus:border-accent/50"
                  />
                </div>
                <button onClick={() => void onAdd()} disabled={busy} className="rounded-btn bg-accent px-4 py-1.5 text-sm font-medium text-white hover:bg-accent/90 disabled:opacity-50">加入场内池</button>
                <span className="pb-1.5 text-[11px] text-muted">默认已覆盖六篮子主流 ETF；基金工作台自选里的场内基金也会自动并入；填成本价后方案会结合浮盈展示。</span>
              </div>
            </section>

            {/* 列表 */}
            <section className="rounded-card border border-border bg-surface">
              <div className="flex flex-wrap items-center justify-between gap-2 border-b border-border px-4 py-2.5">
                <h2 className="text-sm font-semibold">
                  场内基金盯盘 <span className="ml-1 text-[11px] font-normal text-muted">{ex ? `（${ex.count} 只${ex.generated_at ? ` · 更新于 ${ex.generated_at}` : ''}）` : ''}</span>
                </h2>
                <span className="text-[11px] text-muted">{ex?.source || '腾讯实时行情 · 东财/腾讯/新浪日K'}</span>
              </div>
              <div className="overflow-auto">
                <table className="w-full text-xs">
                  <thead>
                    <tr className="border-b border-border text-[11px] text-muted">
                      <th className="px-3 py-2 text-left font-normal">场内基金 / 代码</th>
                      <th className="px-2 py-2 text-left font-normal">篮子</th>
                      <th className="px-2 py-2 text-right font-normal">现价</th>
                      <th className="px-2 py-2 text-right font-normal">今日涨跌</th>
                      <th className="px-2 py-2 text-right font-normal">成交额</th>
                      <th className="px-2 py-2 text-right font-normal">成本 / 浮盈</th>
                      <th className="px-2 py-2 text-left font-normal">趋势状态</th>
                      <th className="px-2 py-2 text-right font-normal">20日位置</th>
                      <th className="px-2 py-2 text-right font-normal">操作</th>
                    </tr>
                  </thead>
                  <tbody>
                    {loadingEx && !ex && <tr><td colSpan={9} className="px-3 py-10 text-center text-muted">场内行情与日K计算中…（首次约 5~8 秒）</td></tr>}
                    {ex?.items.map(it => (
                      <tr
                        key={it.code}
                        onClick={() => setSelected(it.code)}
                        className={cn('cursor-pointer border-b border-border/50 hover:bg-elevated/40', selected === it.code && 'bg-accent/10')}
                      >
                        <td className="px-3 py-2">
                          <div className="flex items-center gap-1.5 font-medium text-foreground">
                            {it.name}
                            {it.in_fund_desk && <span className="rounded bg-emerald-500/15 px-1 py-0.5 text-[10px] text-emerald-500">自选持仓</span>}
                            {it.alert && <span className="rounded bg-amber-500/15 px-1 py-0.5 text-[10px] text-amber-500">提醒</span>}
                          </div>
                          <div className="font-mono text-[11px] text-muted">{it.code}{it.quote_time ? ` · ${it.quote_time}` : ''}</div>
                        </td>
                        <td className="px-2 py-2 text-[11px] text-muted">{it.basket || '—'}</td>
                        <td className="px-2 py-2 text-right font-mono font-medium">{fmt(it.price)}</td>
                        <td className={cn('px-2 py-2 text-right font-mono', upDown(it.pct))}>{it.pct == null ? '—' : `${sign(it.pct)}%`}</td>
                        <td className="px-2 py-2 text-right font-mono text-[11px] text-muted">{fmtWan(it.amount_wan)}</td>
                        <td className="px-2 py-2 text-right font-mono">
                          {it.cost ? (
                            <>{fmt(it.cost, 3)} <span className={cn('ml-0.5 text-[11px]', upDown(it.pnl_pct))}>{it.pnl_pct == null ? '' : `${sign(it.pnl_pct)}%`}</span></>
                          ) : <span className="text-muted">未设</span>}
                        </td>
                        <td className="px-2 py-2">
                          {it.state ? (
                            <span className={cn('rounded-full px-2 py-0.5 text-[10.5px]', toneCls(it.state.tone))}>{it.state.label}</span>
                          ) : <span className="text-[11px] text-red-400">{it.error || '—'}</span>}
                          {it.tech?.ma_align && <span className="ml-1.5 text-[10.5px] text-muted">{it.tech.ma_align}</span>}
                        </td>
                        <td className="px-2 py-2 text-right font-mono text-[11px] text-muted">{it.tech?.pos20_pct == null ? '—' : `${fmt(it.tech.pos20_pct, 1)}%`}</td>
                        <td className="px-2 py-2 text-right whitespace-nowrap">
                          <button
                            onClick={e => { e.stopPropagation(); void onRemove(it.code, it.name) }}
                            disabled={busy}
                            className="rounded-btn border border-border px-1.5 py-0.5 text-[11px] text-muted hover:text-bear disabled:opacity-50"
                          >移除</button>
                        </td>
                      </tr>
                    ))}
                    {ex && ex.items.length === 0 && <tr><td colSpan={9} className="px-3 py-8 text-center text-muted">场内池为空，请在上方输入代码添加。</td></tr>}
                  </tbody>
                </table>
              </div>
            </section>

            {/* 详情 + 三套卖出方案 */}
            {current && (
              <section className="space-y-3 rounded-card border border-border bg-surface p-4">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <div>
                    <div className="flex flex-wrap items-center gap-2 text-sm font-semibold">
                      <span>{current.name}</span>
                      <span className="font-mono text-[11px] font-normal text-muted">{current.code}</span>
                      <span className="rounded bg-sky-500/15 px-1.5 py-0.5 text-[10.5px] font-normal text-sky-400">{current.basket || '—'}</span>
                      {current.state && <span className={cn('rounded-full px-2 py-0.5 text-[10.5px] font-normal', toneCls(current.state.tone))}>{current.state.label}</span>}
                      {current.state && <span className="text-[11px] font-normal text-muted">{current.state.pos20_txt}</span>}
                    </div>
                    <div className="mt-1 text-[11px] text-muted">
                      现价 <span className={cn('font-mono', upDown(current.pct))}>{fmt(current.price)}</span>
                      <span className={cn('ml-1 font-mono', upDown(current.pct))}>{current.pct == null ? '' : `${sign(current.pct)}%`}</span>
                      {current.cost != null && <> · 成本 <span className="font-mono">{fmt(current.cost, 3)}</span> · 浮盈 <span className={cn('font-mono', upDown(current.pnl_pct))}>{current.pnl_pct == null ? '—' : `${sign(current.pnl_pct)}%`}</span></>}
                      {current.in_fund_desk && current.shares > 0 && <> · 持有 <span className="font-mono">{current.shares}</span> 份 · 市值 <span className="font-mono">{fmtMoney(current.market_value)}</span></>}
                    </div>
                  </div>
                  <div className="flex items-center gap-2">
                    <span className="text-[11px] text-muted">我的成本价</span>
                    <input
                      value={costInput} onChange={e => setCostInput(e.target.value)}
                      type="number" min="0" step="0.001" placeholder="如 3.85"
                      className="w-[110px] rounded-btn border border-border bg-base px-2 py-1 font-mono text-xs outline-none focus:border-accent/50"
                    />
                    <button onClick={() => void onSaveCost()} disabled={busy} className="rounded-btn border border-border px-2.5 py-1 text-xs hover:border-accent/40 disabled:opacity-50">保存成本</button>
                  </div>
                </div>

                {current.alert && (
                  <div className="rounded-btn border border-amber-500/30 bg-amber-500/10 px-3 py-2 text-xs text-amber-500">提醒：{current.alert}</div>
                )}

                {current.tech && (
                  <>
                    <div className="grid grid-cols-3 gap-2 md:grid-cols-6 xl:grid-cols-12">
                      <MiniStat label="MA5" value={fmt(current.tech.ma5)} />
                      <MiniStat label="MA10" value={fmt(current.tech.ma10)} />
                      <MiniStat label="MA20" value={fmt(current.tech.ma20)} />
                      <MiniStat label="MA60" value={fmt(current.tech.ma60)} />
                      <MiniStat label="20日高 / 低" value={`${fmt(current.tech.high20)} / ${fmt(current.tech.low20)}`} />
                      <MiniStat label="60日高 / 低" value={`${fmt(current.tech.high60)} / ${fmt(current.tech.low60)}`} />
                      <MiniStat label="RSI14" value={fmt(current.tech.rsi14, 1)} cls={(current.tech.rsi14 || 0) >= 70 ? 'text-bull' : (current.tech.rsi14 || 0) <= 30 ? 'text-bear' : ''} />
                      <MiniStat label="ATR14（波动）" value={current.tech.atr_pct == null ? '—' : `${fmt(current.tech.atr_pct, 2)}%`} />
                      <MiniStat label="20日涨幅" value={current.tech.ret20 == null ? '—' : `${sign(current.tech.ret20)}%`} cls={upDown(current.tech.ret20)} />
                      <MiniStat label="60日涨幅" value={current.tech.ret60 == null ? '—' : `${sign(current.tech.ret60)}%`} cls={upDown(current.tech.ret60)} />
                      <MiniStat label="MACD 柱" value={current.tech.macd?.hist == null ? '—' : fmt(current.tech.macd.hist, 4)} cls={upDown(current.tech.macd?.hist)} />
                      <MiniStat label="20日区间位置" value={current.tech.pos20_pct == null ? '—' : `${fmt(current.tech.pos20_pct, 1)}%`} />
                    </div>
                    {current.state && current.state.notes.length > 0 && (
                      <div className="flex flex-wrap gap-1.5">
                        {current.state.notes.map((n, i) => (
                          <span key={i} className="rounded-full bg-elevated px-2 py-0.5 text-[11px] text-secondary">{n}</span>
                        ))}
                      </div>
                    )}

                    <div>
                      <div className="mb-2 text-xs font-semibold">三套卖出方案 <span className="ml-1 font-normal text-muted">（按日线均线 / ATR / 20-60日高低点机械计算，按收盘价触发）</span></div>
                      <div className="grid grid-cols-1 gap-2 xl:grid-cols-3">
                        {current.plans.map(p => (
                          <div key={p.id} className="flex flex-col rounded-btn border border-border bg-base/40 p-3">
                            <div className="text-[12.5px] font-semibold text-foreground">{p.name}</div>
                            <div className="mt-1 text-[11px] text-muted">{p.fit}</div>
                            <div className="mt-2 space-y-1.5">
                              {p.levels.map((lv, i) => (
                                <div key={i} className="flex items-center justify-between gap-2 rounded bg-surface px-2 py-1">
                                  <span className="text-[11px] text-secondary">{lv.label}</span>
                                  <span className="whitespace-nowrap font-mono text-[11.5px]">
                                    <span className="font-semibold text-foreground">{fmt(lv.price)}</span>
                                    <span className={cn('ml-1', upDown(lv.dist_pct))}>{lv.dist_pct == null ? '' : `${sign(lv.dist_pct, 1)}%`}</span>
                                  </span>
                                </div>
                              ))}
                            </div>
                            <div className="mt-2 text-[11px] leading-relaxed text-secondary"><span className="text-muted">执行：</span>{p.action}</div>
                            <div className="mt-1.5 text-[11px] leading-relaxed text-muted"><span>注意：</span>{p.risk}</div>
                          </div>
                        ))}
                      </div>
                    </div>
                  </>
                )}
                {current.error && !current.tech && <div className="text-xs text-red-400">{current.error}</div>}
                {ex?.disclaimer && <div className="text-[11px] leading-relaxed text-muted">{ex.disclaimer}</div>}
              </section>
            )}
          </>
        )}

        {tab === 'otc' && (
          <>
            {loadingOtc && !otc && <div className="rounded-card border border-border bg-surface px-4 py-10 text-center text-xs text-muted">场外策略推荐生成中…</div>}
            {otc && (
              <>
                {/* 当前持仓语境 */}
                <section className="rounded-card border border-border bg-surface p-4">
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <h2 className="text-sm font-semibold">当前持仓语境 <span className="ml-1 text-[11px] font-normal text-muted">（用于匹配策略适配度，来自基金工作台六篮子）</span></h2>
                    <div className="text-[11px] text-muted">
                      自选 {otc.summary.fund_count ?? '—'} 只 · 场外 {otc.summary.otc_count ?? '—'} 只 · 总资产 {fmtMoney(otc.summary.total_assets)} · 仓位 {otc.summary.invested_pct == null ? '—' : `${fmt(otc.summary.invested_pct, 1)}%`} · 现金 {otc.summary.cash_pct == null ? '—' : `${fmt(otc.summary.cash_pct, 1)}%`}
                    </div>
                  </div>
                  {otc.baskets.length > 0 && (
                    <div className="mt-3 grid grid-cols-2 gap-2 md:grid-cols-3 xl:grid-cols-6">
                      {otc.baskets.map(b => {
                        const state = b.diff_pt == null ? '—' : Math.abs(b.diff_pt) <= 3 ? '均衡' : b.diff_pt > 0 ? '超配' : '低配'
                        const cls = state === '超配' ? 'bg-amber-500/15 text-amber-500' : state === '低配' ? 'bg-sky-500/15 text-sky-400' : state === '均衡' ? 'bg-emerald-500/15 text-emerald-500' : 'bg-elevated text-muted'
                        return (
                          <div key={b.group} className="rounded-btn border border-border bg-base/40 px-3 py-2">
                            <div className="flex items-center justify-between text-[11px] text-muted"><span>{b.group}</span><span className={cn('rounded-full px-1.5 py-0.5 text-[10px]', cls)}>{state}</span></div>
                            <div className="mt-1 font-mono text-lg font-semibold">{b.actual_pct == null ? '—' : `${fmt(b.actual_pct, 1)}%`}</div>
                            <div className="text-[10.5px] text-muted">目标 {b.target_pct == null ? '—' : `${fmt(b.target_pct, 1)}%`} · 偏离 <span className={cn('font-mono', b.diff_pt == null || b.diff_pt === 0 ? '' : b.diff_pt > 0 ? 'text-amber-500' : 'text-sky-400')}>{b.diff_pt == null ? '—' : `${sign(b.diff_pt, 1)}pt`}</span></div>
                          </div>
                        )
                      })}
                    </div>
                  )}
                </section>

                {/* 策略卡片 */}
                <section className="space-y-2">
                  <div className="flex items-center justify-between">
                    <h2 className="text-sm font-semibold">场外基金策略推荐 <span className="ml-1 text-[11px] font-normal text-muted">（共 {otc.strategies.length} 条 · 仅介绍与规则模板，不会自动写入策略库）</span></h2>
                    <span className="text-[11px] text-muted">生成于 {otc.generated_at}</span>
                  </div>
                  <div className="grid grid-cols-1 gap-3 xl:grid-cols-2">
                    {otc.strategies.map(s => (
                      <div key={s.id} className="rounded-card border border-border bg-surface p-4">
                        <div className="flex flex-wrap items-center gap-2">
                          <span className={cn('rounded-full px-2 py-0.5 text-[10.5px] font-medium', tagCls(s.tag))}>{s.tag}</span>
                          <h3 className="text-sm font-semibold text-foreground">{s.name}</h3>
                          <span className={cn('rounded-full px-2 py-0.5 text-[10.5px]', fitCls(s.fit))}>{s.fit}</span>
                        </div>
                        <div className="mt-1.5 flex flex-wrap items-center gap-x-3 gap-y-1 text-[11px] text-muted">
                          <span>适用：{s.baskets.join(' / ')}</span>
                          <span>持有期：{s.horizon}</span>
                          <span>风险：{s.risk}</span>
                        </div>
                        <div className="mt-1.5 text-[11.5px] leading-relaxed text-secondary"><span className="text-muted">当前适配：</span>{s.fit_detail}</div>
                        <div className="mt-2 text-[12px] leading-relaxed text-foreground">{s.idea}</div>
                        <div className="mt-2 rounded-btn border border-border/70 bg-base/40 px-3 py-2">
                          <div className="text-[11px] font-medium text-muted">执行规则模板</div>
                          <ul className="mt-1 list-disc space-y-1 pl-4 text-[11.5px] leading-relaxed text-secondary">
                            {s.rules.map((r, i) => <li key={i}>{r}</li>)}
                          </ul>
                        </div>
                        <div className="mt-2 flex flex-wrap gap-1.5">
                          {Object.entries(s.params).map(([k, v]) => (
                            <span key={k} className="rounded bg-elevated px-2 py-0.5 text-[11px] text-secondary"><span className="text-muted">{k}：</span><span className="font-mono">{v}</span></span>
                          ))}
                        </div>
                        {s.context && s.context.some(c => c.actual_pct != null) && (
                          <div className="mt-2 flex flex-wrap gap-1.5">
                            {s.context.filter(c => c.actual_pct != null).map(c => (
                              <span key={c.group} className="rounded bg-base px-2 py-0.5 text-[10.5px] text-muted">
                                {c.group} 当前 <span className="font-mono text-foreground">{fmt(c.actual_pct, 1)}%</span> / 目标 <span className="font-mono">{c.target_pct == null ? '—' : `${fmt(c.target_pct, 1)}%`}</span>
                              </span>
                            ))}
                          </div>
                        )}
                        <div className="mt-2 text-[11px] leading-relaxed text-muted"><span>注意：</span>{s.caveat}</div>
                      </div>
                    ))}
                  </div>
                </section>

                {/* 交易规则要点 */}
                <section className="rounded-card border border-border bg-surface p-4">
                  <h2 className="text-sm font-semibold">场外基金交易规则要点</h2>
                  <ul className="mt-2 list-disc space-y-1 pl-4 text-[11.5px] leading-relaxed text-secondary">
                    {otc.tips.map((t, i) => <li key={i}>{t}</li>)}
                  </ul>
                  <div className="mt-2 text-[11px] leading-relaxed text-muted">{otc.disclaimer}</div>
                </section>
              </>
            )}
          </>
        )}
      </div>
    </div>
  )
}