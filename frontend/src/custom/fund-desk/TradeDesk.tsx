import { useCallback, useEffect, useMemo, useState } from 'react'
import { cn } from '@/lib/cn'

/** 调仓操作台：独立的真实调仓区域。
 *  买入/卖出（按金额 / 份额 / 持仓比例）→ 加入本次调仓清单 → 确认执行：
 *  后端原子更新 funds.json（份额、成本）+ profile.json（现金）+ trades.json（流水），操作前自动备份。
 */

export interface TradeFund {
  code: string
  name: string
  category?: string
  basket?: string | null
  watch?: boolean
  shares: number
  cost: number
  price: number | null
  price_src?: string
}

export interface TradeRec {
  id: number
  created_at: string
  trade_date: string
  code: string
  name: string
  basket?: string
  side: 'buy' | 'sell'
  mode: 'amount' | 'shares' | 'ratio'
  value_in: number
  price: number
  fee: number
  amount: number
  shares_delta: number
  note?: string
  before_shares: number
  before_cost: number
  before_cash: number
  after_shares: number
  after_cost: number
  after_cash: number
  cash_delta_immediate?: number
  cash_delta_on_settle?: number
  status?: 'pending' | 'confirmed'
  settle_stage?: string
  expected_days?: number
  expected_date?: string
  confirmed_at?: string | null
  undone?: boolean
  undone_at?: string
}

const QDII_KEYS = ['QDII', '纳斯达克', '标普', '美国', '全球', '海外', '恒生', '港股', '日经', '德国', '法国', '越南', '印度', '中概', '亚太', '新兴市场', '原油', '石油', '美元债']
const MONEY_KEYS = ['货币', '同业存单', '短融', '现金', '理财']

/** 与后端 _add_trading_days 同口径：从 dateStr 起数 days 个交易日（只跳周末）。 */
function addTradingDays(dateStr: string, days: number): string {
  const m = /^(\d{4})-(\d{2})-(\d{2})/.exec(dateStr || '')
  const d = m ? new Date(Number(m[1]), Number(m[2]) - 1, Number(m[3])) : new Date()
  let steps = 0
  while (steps < Math.max(0, days)) {
    d.setDate(d.getDate() + 1)
    const w = d.getDay()
    if (w !== 0 && w !== 6) steps++
  }
  const p = (n: number) => String(n).padStart(2, '0')
  return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())}`
}

/** 与后端 _settlement_plan 同口径的预计到账日（T+N 交易日，仅周末，不含法定节假日）。 */
function settlePlan(f: TradeFund, side: 'buy' | 'sell', tradeDate: string): { days: number; date: string } {
  const name = f.name || ''
  const upper = name.toUpperCase()
  const basket = f.basket || ''
  const isEtf = f.category === 'etf'
  const isQdii = QDII_KEYS.some(k => upper.includes(k.toUpperCase())) || basket === '美股'
  const isMoney = MONEY_KEYS.some(k => name.includes(k))
  const isBond = basket === '债/固收+' || name.includes('债') || name.includes('固收')
  let days: number
  if (side === 'buy') days = isQdii && !isEtf ? 2 : 1
  else if (isEtf || isMoney) days = 1
  else if (isQdii) days = 7
  else if (isBond) days = 2
  else days = 3
  return { days, date: addTradingDays(tradeDate || todayStr(), days) }
}

interface PendingTrade {
  key: string
  code: string
  side: 'buy' | 'sell'
  mode: 'amount' | 'shares' | 'ratio'
  value: number
  price: number
  fee: number
  trade_date: string
  note: string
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
  if (!res.ok || json?.ok === false) throw new Error(json?.detail || json?.error || `${res.status} ${res.statusText}`)
  return json as T
}

const r2 = (v: number) => Math.round((v + Number.EPSILON) * 100) / 100
const r4 = (v: number) => Math.round((v + Number.EPSILON) * 10000) / 10000
const fmtN = (v: number | null | undefined, d = 2) =>
  v == null || Number.isNaN(v) ? '—' : Number(v).toLocaleString('zh-CN', { minimumFractionDigits: d, maximumFractionDigits: d })
const fmtY = (v: number | null | undefined) => (v == null ? '—' : `${v < 0 ? '-' : ''}¥${fmtN(Math.abs(v))}`)
const todayStr = () => {
  const d = new Date()
  const p = (n: number) => String(n).padStart(2, '0')
  return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())}`
}

const MODE_LABEL: Record<PendingTrade['mode'], string> = { amount: '金额（元）', shares: '份额（份）', ratio: '持仓比例（%）' }

interface CalcResult {
  sharesDelta: number
  amount: number
  cashDelta: number
  newShares: number
  newCost: number
  error?: string
}

/** 与后端 execute_trades 同口径的客户端预估。 */
function calcOne(f: TradeFund, side: 'buy' | 'sell', mode: PendingTrade['mode'], value: number, price: number, fee: number): CalcResult {
  const zero: CalcResult = { sharesDelta: 0, amount: 0, cashDelta: 0, newShares: f.shares, newCost: f.cost, error: undefined }
  if (!Number.isFinite(value) || value <= 0) return { ...zero, error: '请输入大于 0 的数值' }
  if (!Number.isFinite(price) || price <= 0) return { ...zero, error: '请填写成交净值/价格（> 0）' }
  if (!Number.isFinite(fee) || fee < 0) return { ...zero, error: '手续费不能为负' }
  const p = r4(price)
  const fe = r2(fee)
  const held = r2(f.shares || 0)
  const cost0 = r4(f.cost || 0)
  if (side === 'buy') {
    let sharesDelta: number, amount: number
    if (mode === 'shares') { sharesDelta = r2(value); amount = r2(sharesDelta * p) }
    else { amount = r2(value); sharesDelta = r2(amount / p) }
    if (sharesDelta <= 0) return { ...zero, error: '买入份额计算结果为 0' }
    const newShares = r2(held + sharesDelta)
    const newCost = newShares > 0 ? r4((held * cost0 + amount + fe) / newShares) : cost0
    return { sharesDelta, amount, cashDelta: -r2(amount + fe), newShares, newCost }
  }
  let sharesDelta: number, amount: number
  if (mode === 'amount') { sharesDelta = r2(value / p); amount = r2(sharesDelta * p) }
  else if (mode === 'shares') { sharesDelta = r2(value); amount = r2(sharesDelta * p) }
  else { sharesDelta = r2(held * Math.min(value, 100) / 100); amount = r2(sharesDelta * p) }
  if (sharesDelta <= 0) return { ...zero, error: '卖出份额计算结果为 0' }
  if (sharesDelta > held + 0.011) return { ...zero, error: `卖出份额 ${fmtN(sharesDelta)} 超过持有份额 ${fmtN(held)}` }
  sharesDelta = r2(Math.min(sharesDelta, held))
  return { sharesDelta, amount, cashDelta: r2(amount - fe), newShares: r2(Math.max(held - sharesDelta, 0)), newCost: cost0 }
}

export function TradeDesk({ funds, cash, pendingCash = 0, onDone, toast }: {
  funds: TradeFund[]
  /** 可用现金（不含在途赎回款） */
  cash: number | undefined
  /** 在途回款合计（已卖出未确认到账） */
  pendingCash?: number
  onDone: () => Promise<unknown> | void
  toast: (msg: string) => void
}) {
  const cashBase = cash ?? 0
  const [trades, setTrades] = useState<TradeRec[]>([])
  const [side, setSide] = useState<'buy' | 'sell'>('sell')
  const [mode, setMode] = useState<'amount' | 'shares' | 'ratio'>('amount')
  const [code, setCode] = useState('')
  const [val, setVal] = useState('')
  const [price, setPrice] = useState('')
  const [fee, setFee] = useState('')
  const [tradeDate, setTradeDate] = useState(todayStr())
  const [note, setNote] = useState('')
  const [pending, setPending] = useState<PendingTrade[]>([])
  const [busy, setBusy] = useState(false)

  const loadTrades = useCallback(async () => {
    try {
      const j = await req<{ items: TradeRec[] }>('/trades?limit=100')
      setTrades(j.items || [])
    } catch { /* 记录加载失败不阻塞 */ }
  }, [])

  useEffect(() => { void loadTrades() }, [loadTrades])

  const fund = useMemo(() => funds.find(f => f.code === code) || null, [funds, code])

  // 切换基金/方向时自动带出参考成交价（可手改）
  useEffect(() => {
    if (fund && fund.price != null) setPrice(String(fund.price))
    else setPrice('')
  }, [code, side]) // eslint-disable-line react-hooks/exhaustive-deps

  // 当前（含待执行清单后）的持仓与现金投影
  const projected = useMemo(() => {
    const map: Record<string, { shares: number; cost: number }> = {}
    for (const f of funds) map[f.code] = { shares: r2(f.shares || 0), cost: r4(f.cost || 0) }
    let c = r2(cashBase)
    for (const t of pending) {
      const cur = map[t.code]
      const f = funds.find(x => x.code === t.code)
      if (!cur || !f) continue
      const res = calcOne({ ...f, shares: cur.shares, cost: cur.cost }, t.side, t.mode, t.value, t.price, t.fee)
      map[t.code] = { shares: res.newShares, cost: res.newCost }
      c = r2(c + res.cashDelta)
    }
    return { map, cash: c }
  }, [funds, cashBase, pending])

  const curFund: TradeFund | null = fund
    ? { ...fund, shares: projected.map[fund.code]?.shares ?? fund.shares, cost: projected.map[fund.code]?.cost ?? fund.cost }
    : null

  const preview = useMemo(() => {
    if (!curFund) return null
    const res = calcOne(curFund, side, side === 'buy' && mode === 'ratio' ? 'amount' : mode, Number(val), Number(price), Number(fee || 0))
    const cashAfter = r2(projected.cash + res.cashDelta)
    const error = res.error || (cashAfter < -0.005 ? `执行后现金为 ${fmtY(cashAfter)}（不足）` : undefined)
    const plan = settlePlan(curFund, side, tradeDate)
    return { ...res, cashAfter, error, plan }
  }, [curFund, side, mode, val, price, fee, projected.cash, tradeDate])

  const pendingRecs = useMemo(() => trades.filter(t => !t.undone && t.status === 'pending'), [trades])
  const pendingSellCount = pendingRecs.filter(t => t.side === 'sell').length
  const pendingBuyCount = pendingRecs.length - pendingSellCount
  const today = todayStr()

  const pendingSummary = useMemo(() => {
    let buy = 0, sell = 0
    // 顺序重算，保证与执行一致
    const map: Record<string, { shares: number; cost: number }> = {}
    for (const f of funds) map[f.code] = { shares: r2(f.shares || 0), cost: r4(f.cost || 0) }
    for (const t of pending) {
      const cur = map[t.code]
      const f = funds.find(x => x.code === t.code)
      if (!cur || !f) continue
      const res = calcOne({ ...f, shares: cur.shares, cost: cur.cost }, t.side, t.mode, t.value, t.price, t.fee)
      map[t.code] = { shares: res.newShares, cost: res.newCost }
      if (t.side === 'buy') buy = r2(buy + res.amount + t.fee)
      else sell = r2(sell + res.amount - t.fee)
    }
    return { buy, sell, net: r2(buy - sell) }
  }, [funds, pending])

  const addPending = () => {
    if (!fund || !preview) { toast('请先选择基金并填写金额'); return }
    if (preview.error) { toast(preview.error); return }
    setPending(list => [...list, {
      key: `${Date.now()}-${Math.random().toString(36).slice(2, 6)}`,
      code: fund.code, side, mode, value: Number(val), price: Number(price), fee: Number(fee || 0),
      trade_date: tradeDate || todayStr(), note: note.trim(),
    }])
    setVal(''); setFee(''); setNote('')
    toast('已加入本次调仓清单')
  }

  const execute = async () => {
    if (!pending.length || busy) return
    const lines = pending.map(t => {
      const f = funds.find(x => x.code === t.code)
      const unit = t.mode === 'ratio' ? `${t.value}%` : t.mode === 'shares' ? `${t.value} 份` : `¥${t.value}`
      const plan = f ? `（T+${settlePlan(f, t.side, t.trade_date).days} 预计 ${settlePlan(f, t.side, t.trade_date).date} ${t.side === 'sell' ? '回款到账' : '份额确认'}）` : ''
      return `${t.side === 'buy' ? '买入' : '卖出'} ${f?.name || t.code}（${t.code}） ${unit} @ ${t.price}${t.fee ? ` 费 ${t.fee} 元` : ''}${plan}`
    })
    const msg = `确认执行以下 ${pending.length} 笔真实调仓？\n\n${lines.join('\n')}\n\n买入立即扣可用现金；卖出回款先记为在途，到账后在右侧交易记录点「确认到账」才计入可用现金。操作前自动备份。`
    if (!window.confirm(msg)) return
    setBusy(true)
    try {
      const j = await req<{ trades: TradeRec[]; cash_before: number; cash_after: number }>('/trades/execute', {
        method: 'POST',
        body: JSON.stringify({
          trades: pending.map(t => ({
            code: t.code, side: t.side, mode: t.mode, value: t.value, price: t.price, fee: t.fee,
            trade_date: t.trade_date, note: t.note,
          })),
        }),
      })
      toast(`已执行 ${j.trades.length} 笔调仓，现金 ${fmtY(j.cash_before)} → ${fmtY(j.cash_after)}`)
      setPending([])
      await Promise.all([loadTrades(), Promise.resolve(onDone())])
    } catch (e: any) {
      toast(`调仓失败：${e.message}`)
    } finally { setBusy(false) }
  }

  const confirmArrival = async (ids: number[]) => {
    if (!ids.length || busy) return
    const targets = trades.filter(t => ids.includes(t.id) && t.status === 'pending' && !t.undone)
    if (!targets.length) return
    const lines = targets.map(t => {
      const settle = t.cash_delta_on_settle ?? (t.amount - t.fee)
      return t.side === 'sell'
        ? `已收到卖出回款：${t.name}（${t.code}） ${fmtY(settle)}（预计 ${t.expected_date || '—'} 到账，T+${t.expected_days ?? '?'}）`
        : `已确认买入份额到账：${t.name}（${t.code}） ${fmtN(Math.abs(t.shares_delta))} 份（预计 ${t.expected_date || '—'} 确认，T+${t.expected_days ?? '?'}）`
    })
    const tail = targets.some(t => t.side === 'sell') ? '\n\n卖出回款确认后将计入可用现金。' : ''
    if (!window.confirm(`确认以下 ${targets.length} 笔已到账？\n\n${lines.join('\n')}${tail}`)) return
    setBusy(true)
    try {
      const j = await req<{ confirmed: TradeRec[]; cash_available: number }>('/trades/confirm', {
        method: 'POST',
        body: JSON.stringify({ ids: targets.map(t => t.id) }),
      })
      toast(`已确认到账 ${j.confirmed.length} 笔，可用现金 ${fmtY(j.cash_available)}`)
      await Promise.all([loadTrades(), Promise.resolve(onDone())])
    } catch (e: any) {
      toast(`确认到账失败：${e.message}`)
    } finally { setBusy(false) }
  }

  const revoke = async (t: TradeRec) => {
    if (busy) return
    if (!window.confirm(`撤销这笔交易？\n${t.trade_date} ${t.side === 'buy' ? '买入' : '卖出'} ${t.name}（${t.code}） ${fmtN(Math.abs(t.shares_delta))} 份 @ ${t.price}\n将回滚该基金的份额、成本与现金。`)) return
    setBusy(true)
    try {
      const j = await req<{ cash_after: number }>('/trades/revoke', { method: 'POST', body: JSON.stringify({ id: t.id }) })
      toast(`已撤销 #${t.id}，现金恢复为 ${fmtY(j.cash_after)}`)
      await Promise.all([loadTrades(), Promise.resolve(onDone())])
    } catch (e: any) {
      toast(`撤销失败：${e.message}`)
    } finally { setBusy(false) }
  }

  const latestActiveIdByCode = useMemo(() => {
    const m: Record<string, number> = {}
    for (const t of trades) if (!t.undone && (m[t.code] == null || t.id > m[t.code])) m[t.code] = t.id
    return m
  }, [trades])

  const INPUT = 'w-full rounded-btn border border-border bg-base px-2 py-1.5 text-xs outline-none focus:border-accent/50'
  const unitSuffix = side === 'buy' ? '元' : mode === 'amount' ? '元' : mode === 'shares' ? '份' : '%'
  const valPlaceholder = side === 'buy' ? '如 3000' : mode === 'amount' ? '如 5000（卖出金额）' : mode === 'shares' ? '如 3000（卖出份额）' : '如 33.33（卖出 1/3 填 33.33）'

  return (
    <section className="rounded-card border border-accent/30 bg-surface">
      <div className="flex flex-wrap items-center justify-between gap-2 border-b border-border px-4 py-2.5">
        <h2 className="text-sm font-semibold">
          调仓操作台
          <span className="ml-1.5 text-[11px] font-normal text-muted">真实调仓 · 确认后更新持仓份额、成本与现金，写入交易流水（操作前自动备份）</span>
        </h2>
        <span className="text-[11px] text-muted">
          可用现金 <span className="font-mono text-foreground">{fmtY(projected.cash)}</span>
          {pendingCash > 0 && <> · 在途回款 <span className="font-mono text-amber-500">{fmtY(pendingCash)}</span>（{pendingSellCount} 笔待确认到账）</>}
          {pendingCash === 0 && pendingBuyCount > 0 && <> · 待确认份额 {pendingBuyCount} 笔</>}
          {pending.length > 0 && <>（原 {fmtY(cashBase)}，含待执行）</>}
        </span>
      </div>

      <div className="grid grid-cols-1 gap-3 p-3 lg:grid-cols-[1.2fr_1fr]">
        {/* ---------------- 左：下单表单 + 本次调仓清单 ---------------- */}
        <div className="space-y-2">
          <div className="grid grid-cols-1 gap-2 md:grid-cols-[1.6fr_auto]">
            <div>
              <label className="text-[11px] text-muted">选择基金</label>
              <select value={code} onChange={e => setCode(e.target.value)} className={cn(INPUT, 'mt-1')}>
                <option value="">选择要买入/卖出的基金…</option>
                {funds.map(f => (
                  <option key={f.code} value={f.code}>
                    {f.name} {f.code} · 持有 {fmtN(f.shares)} 份{f.watch ? '（观察仓）' : ''}
                  </option>
                ))}
              </select>
            </div>
            <div>
              <label className="text-[11px] text-muted">方向</label>
              <div className="mt-1 flex overflow-hidden rounded-btn border border-border">
                {([['buy', '买入 / 加仓'], ['sell', '卖出 / 减仓']] as const).map(([k, label]) => (
                  <button
                    key={k}
                    type="button"
                    onClick={() => { setSide(k); if (k === 'buy') setMode('amount') }}
                    className={cn(
                      'flex-1 cursor-pointer px-3 py-1.5 text-xs font-medium transition-colors',
                      side === k
                        ? k === 'buy' ? 'bg-bull/15 text-bull' : 'bg-bear/15 text-bear'
                        : 'text-muted hover:text-foreground',
                    )}
                  >
                    {label}
                  </button>
                ))}
              </div>
            </div>
          </div>

          <div className="grid grid-cols-2 gap-2 md:grid-cols-4">
            {side === 'sell' && (
              <div>
                <label className="text-[11px] text-muted">卖出方式</label>
                <select value={mode} onChange={e => setMode(e.target.value as PendingTrade['mode'])} className={cn(INPUT, 'mt-1')}>
                  <option value="amount">按金额（元）</option>
                  <option value="shares">按份额（份）</option>
                  <option value="ratio">按持仓比例（%）</option>
                </select>
              </div>
            )}
            <div>
              <label className="text-[11px] text-muted">{side === 'buy' ? '买入金额' : MODE_LABEL[mode]}</label>
              <div className="relative mt-1">
                <input type="number" min="0" step="any" value={val} onChange={e => setVal(e.target.value)} placeholder={valPlaceholder} className={cn(INPUT, 'pr-7 font-mono')} />
                <span className="pointer-events-none absolute right-2 top-1/2 -translate-y-1/2 text-[10px] text-muted">{unitSuffix}</span>
              </div>
            </div>
            <div>
              <label className="text-[11px] text-muted">成交净值 / 价格 {fund?.price_src ? `（参考：${fund.price_src}）` : ''}</label>
              <input type="number" min="0" step="0.0001" value={price} onChange={e => setPrice(e.target.value)} placeholder="元/份" className={cn(INPUT, 'mt-1 font-mono')} />
            </div>
            <div>
              <label className="text-[11px] text-muted">手续费（元）</label>
              <input type="number" min="0" step="0.01" value={fee} onChange={e => setFee(e.target.value)} placeholder="0" className={cn(INPUT, 'mt-1 font-mono')} />
            </div>
          </div>

          <div className="grid grid-cols-1 gap-2 md:grid-cols-[150px_1fr]">
            <div>
              <label className="text-[11px] text-muted">成交日期（确认日）</label>
              <input type="date" value={tradeDate} onChange={e => setTradeDate(e.target.value)} className={cn(INPUT, 'mt-1')} />
            </div>
            <div>
              <label className="text-[11px] text-muted">备注（选填）</label>
              <input type="text" value={note} onChange={e => setNote(e.target.value)} placeholder="如：减 1/3 半导体设备、月底再平衡" className={cn(INPUT, 'mt-1')} />
            </div>
          </div>

          {/* 预估结果 */}
          <div className="rounded-btn border border-border bg-base/40 px-2.5 py-2 text-[11px]">
            {!fund ? (
              <span className="text-muted">选择基金并填写数值后，这里显示份额变动、金额、现金与调仓后份额/成本预估。</span>
            ) : preview && (
              <div className="space-y-1">
                <div className="flex flex-wrap gap-x-4 gap-y-0.5">
                  <span>份额变动 <b className={cn('font-mono', preview.newShares < curFund!.shares ? 'text-bear' : preview.newShares > curFund!.shares ? 'text-bull' : '')}>{preview.sharesDelta > 0 ? `+${fmtN(preview.sharesDelta)}` : `-${fmtN(preview.sharesDelta)}`}</b> 份</span>
                  <span>成交金额 <b className="font-mono">{fmtY(preview.amount)}</b></span>
                  <span>手续费 <b className="font-mono">{fmtY(r2(Number(fee || 0)))}</b></span>
                  <span>现金 <b className="font-mono">{fmtY(projected.cash)} → {fmtY(preview.cashAfter)}</b></span>
                </div>
                <div className="flex flex-wrap gap-x-4 gap-y-0.5 text-muted">
                  <span>持仓份额 <span className="font-mono text-foreground">{fmtN(curFund!.shares)} → {fmtN(preview.newShares)}</span></span>
                  <span>成本价 <span className="font-mono text-foreground">{fmtN(curFund!.cost, 4)} → {fmtN(preview.newCost, 4)}</span></span>
                  <span>当前市值 <span className="font-mono text-foreground">{fmtN((curFund!.shares || 0) * (fund.price ?? 0))}</span>（按现价）</span>
                </div>
                <div className="flex flex-wrap gap-x-4 gap-y-0.5">
                  {side === 'sell' ? (
                    <span className="text-amber-600 dark:text-amber-400">
                      卖出回款 <b className="font-mono">{fmtY(r2(preview.amount - r2(Number(fee || 0))))}</b> 先记为在途，不计入可用现金；预计 <b className="font-mono">T+{preview.plan.days}</b> 于 <b className="font-mono">{preview.plan.date}</b> 到账，到账后请在右侧点「确认到账」
                    </span>
                  ) : (
                    <span className="text-muted">
                      买入立即扣减可用现金；份额预计 <b className="font-mono">T+{preview.plan.days}</b> 于 <b className="font-mono">{preview.plan.date}</b> 确认到账
                    </span>
                  )}
                </div>
                {preview.error && <div className="text-rose-400">⚠ {preview.error}</div>}
              </div>
            )}
          </div>

          <button
            type="button"
            onClick={addPending}
            disabled={!fund || !preview || !!preview.error}
            className="cursor-pointer rounded-btn border border-accent/50 px-3 py-1.5 text-xs font-medium text-accent transition-colors hover:bg-accent/10 disabled:cursor-not-allowed disabled:opacity-40"
          >
            + 加入本次调仓清单
          </button>

          {/* 待执行清单 */}
          {pending.length > 0 && (
            <div className="rounded-btn border border-accent/30 bg-accent/5 p-2">
              <div className="mb-1 flex flex-wrap items-center justify-between gap-2 text-[11px]">
                <span className="font-medium text-foreground">本次调仓清单（待确认，{pending.length} 笔）</span>
                <span className="text-muted">买入 <span className="font-mono text-bull">{fmtY(pendingSummary.buy)}</span> · 卖出 <span className="font-mono text-bear">{fmtY(pendingSummary.sell)}</span> · 净支出 <span className="font-mono">{fmtY(pendingSummary.net)}</span></span>
              </div>
              <div className="space-y-1">
                {pending.map((t, i) => {
                  const f = funds.find(x => x.code === t.code)
                  const unit = t.mode === 'amount' ? `¥${fmtN(t.value)}` : t.mode === 'shares' ? `${fmtN(t.value)} 份` : `${fmtN(t.value)}%`
                  return (
                    <div key={t.key} className="flex items-center justify-between gap-2 rounded bg-surface px-2 py-1 text-[11px]">
                      <span className="truncate">
                        <span className={cn('mr-1 rounded px-1 py-px text-[10px] font-medium', t.side === 'buy' ? 'bg-bull/15 text-bull' : 'bg-bear/15 text-bear')}>{t.side === 'buy' ? '买' : '卖'}</span>
                        {f?.name || t.code}（{t.code}） {unit} @ {t.price}{t.fee ? ` · 费 ${t.fee} 元` : ''}{t.note ? ` · ${t.note}` : ''}
                      </span>
                      <button type="button" onClick={() => setPending(list => list.filter((_, k) => k !== i))} className="shrink-0 cursor-pointer text-muted hover:text-bear" title="从清单移除">✕</button>
                    </div>
                  )
                })}
              </div>
              <div className="mt-2 flex flex-wrap items-center gap-2">
                <button
                  type="button"
                  onClick={() => void execute()}
                  disabled={busy || projected.cash < -0.005}
                  className="cursor-pointer rounded-btn bg-accent px-3 py-1.5 text-xs font-medium text-white hover:bg-accent/90 disabled:cursor-not-allowed disabled:opacity-50"
                >
                  {busy ? '执行中…' : `确认执行调仓（${pending.length} 笔）`}
                </button>
                <button type="button" onClick={() => setPending([])} disabled={busy} className="cursor-pointer rounded-btn border border-border px-2 py-1.5 text-[11px] text-muted hover:text-foreground disabled:opacity-50">清空清单</button>
                {projected.cash < -0.005 && <span className="text-[11px] text-rose-400">现金不足（{fmtY(projected.cash)}），请调整卖出/买入</span>}
              </div>
            </div>
          )}
          <div className="text-[10.5px] leading-relaxed text-muted">
            口径：场外基金按「确认金额 ÷ 成交净值」折算份额（份额保留 2 位小数）；买入成本 =（原份额×原成本 + 成交金额 + 手续费）÷ 新份额；卖出不改变成本价。买入立即扣可用现金，份额待确认；卖出回款先记在途，用户确认到账后才计入可用现金（总资产口径含在途）。到账天数按基金类型估算 T+N 交易日（货币/场内 ETF T+1、债券 T+2、黄金/权益 T+3、QDII/美股 T+7，仅跳周末不含节假日），实际以基金公司为准，到账后点「确认到账」。执行全有或全无。
          </div>
        </div>

        {/* ---------------- 右：交易记录 ---------------- */}
        <div className="min-w-0">
          <div className="mb-1 flex flex-wrap items-center justify-between gap-1">
            <div className="text-xs font-medium text-foreground">交易记录与到账确认 <span className="text-[11px] font-normal text-muted">（最近 100 笔；点「确认到账」登记实际到账）</span></div>
          </div>
          {pendingRecs.length > 0 && (
            <div className="mb-1.5 flex flex-wrap items-center gap-2 rounded-btn border border-amber-400/40 bg-amber-400/10 px-2.5 py-1.5 text-[11px]">
              <span>
                ⏳ 在途 {pendingRecs.length} 笔
                {pendingSellCount > 0 && <>：卖出回款 <b className="font-mono text-amber-600 dark:text-amber-400">{fmtY(pendingCash)}</b> 未到账（不计入可用现金）</>}
                {pendingBuyCount > 0 && <>{pendingSellCount > 0 ? '；' : '：'}买入待确认份额 <b>{pendingBuyCount}</b> 笔</>}
              </span>
              <button
                type="button"
                onClick={() => void confirmArrival(pendingRecs.map(t => t.id))}
                disabled={busy}
                className="ml-auto cursor-pointer rounded-btn bg-accent px-2 py-0.5 text-[11px] font-medium text-white hover:bg-accent/90 disabled:opacity-50"
              >
                全部确认到账
              </button>
            </div>
          )}
          <div className="max-h-[340px] overflow-auto rounded-btn border border-border">
            <table className="w-full text-[11px]">
              <thead className="sticky top-0 bg-elevated text-muted">
                <tr>
                  <th className="px-2 py-1 text-left font-normal">日期</th>
                  <th className="px-2 py-1 text-left font-normal">基金 / 方向</th>
                  <th className="px-2 py-1 text-right font-normal">金额</th>
                  <th className="px-2 py-1 text-right font-normal">份额变动</th>
                  <th className="px-2 py-1 text-right font-normal">成交价</th>
                  <th className="px-2 py-1 text-left font-normal">备注</th>
                  <th className="px-2 py-1 text-right font-normal">操作</th>
                </tr>
              </thead>
              <tbody>
                {trades.length === 0 && (
                  <tr><td colSpan={7} className="px-2 py-6 text-center text-muted">还没有交易记录。在左侧填写并确认执行后会出现在这里。</td></tr>
                )}
                {trades.map(t => (
                  <tr key={t.id} className={cn('border-t border-border/50', t.undone && 'opacity-45')}>
                    <td className="whitespace-nowrap px-2 py-1 align-top font-mono text-muted">
                      <div>{t.trade_date}</div>
                      {t.undone ? (
                        <div className="font-sans text-[10px] text-muted">已撤销</div>
                      ) : t.status === 'pending' ? (
                        <div
                          className={cn('font-sans text-[10px] font-medium', (t.expected_date || '') <= today ? 'text-rose-400' : 'text-amber-500')}
                          title={`T+${t.expected_days ?? '?'} 交易日，预计 ${t.expected_date || '—'} ${t.side === 'sell' ? '资金到账' : '份额确认'}（仅跳周末，不含节假日；以基金公司为准）`}
                        >
                          {(t.expected_date || '') <= today ? '已到预计' : '预计'} {t.expected_date ? t.expected_date.slice(5) : '—'} {t.side === 'sell' ? '到账' : '确认'}
                        </div>
                      ) : (
                        <div className="font-sans text-[10px] text-emerald-500" title={`确认到账时间 ${t.confirmed_at || ''}`}>
                          已{t.side === 'sell' ? '到账' : '确认'}{t.confirmed_at ? ` ${t.confirmed_at.slice(5, 16)}` : ''}
                        </div>
                      )}
                    </td>
                    <td className="px-2 py-1">
                      <div className="max-w-[150px] truncate" title={`${t.name}（${t.code}）`}>{t.name}<span className="ml-1 text-muted">{t.code}</span></div>
                      <span className={cn('rounded px-1 py-px text-[10px] font-medium', t.side === 'buy' ? 'bg-bull/15 text-bull' : 'bg-bear/15 text-bear')}>{t.side === 'buy' ? '买入' : '卖出'}</span>
                    </td>
                    <td className="whitespace-nowrap px-2 py-1 text-right font-mono">{fmtY(t.amount)}{t.fee ? <div className="text-[10px] text-muted">费 {fmtN(t.fee)}</div> : null}</td>
                    <td className={cn('whitespace-nowrap px-2 py-1 text-right font-mono', t.side === 'buy' ? 'text-bull' : 'text-bear')}>{t.side === 'buy' ? '+' : '-'}{fmtN(Math.abs(t.shares_delta))}</td>
                    <td className="whitespace-nowrap px-2 py-1 text-right font-mono">{fmtN(t.price, 4)}</td>
                    <td className="max-w-[140px] truncate px-2 py-1 text-muted" title={t.note || ''}>{t.note || '—'}</td>
                    <td className="whitespace-nowrap px-2 py-1 text-right">
                      <div className="flex items-center justify-end gap-1">
                        {!t.undone && t.status === 'pending' && (
                          <button
                            type="button"
                            onClick={() => void confirmArrival([t.id])}
                            disabled={busy}
                            title={t.side === 'sell' ? `赎回款 ${fmtY(t.cash_delta_on_settle ?? (t.amount - t.fee))} 实际到账后点击` : '份额实际确认后点击'}
                            className="cursor-pointer rounded-btn border border-accent/50 bg-accent/10 px-1.5 py-0.5 text-[10.5px] font-medium text-accent hover:bg-accent/20 disabled:opacity-40"
                          >
                            确认到账
                          </button>
                        )}
                        {!t.undone && latestActiveIdByCode[t.code] === t.id && (
                          <button type="button" onClick={() => void revoke(t)} disabled={busy} className="cursor-pointer rounded-btn border border-border px-1.5 py-0.5 text-[10.5px] text-muted hover:border-bear/50 hover:text-bear disabled:opacity-40">撤销</button>
                        )}
                      </div>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          <div className="mt-1 text-[10.5px] text-muted">记录文件：data/fund_desk/trades.json · 每次执行前备份到 data/fund_desk/_backup_before_trade_*</div>
        </div>
      </div>
    </section>
  )
}