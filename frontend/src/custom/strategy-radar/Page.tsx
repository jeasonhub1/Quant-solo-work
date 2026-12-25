import { useCallback, useEffect, useMemo, useState } from 'react'

const API = '/api/custom/strategy-radar'

interface RadarItem {
  id: string
  source: 'joinquant' | 'guorn' | 'github'
  source_label: string
  title: string
  summary: string
  url: string
  author: string
  published_at: string
  tags: string[]
  stats: Record<string, number>
  first_seen: string
  last_seen: string
  starred: boolean
  status: 'new' | 'adopted' | 'ignored'
  note: string
}

interface SourceStat {
  count: number
  seconds?: number
  error?: string
}

interface RunInfo {
  at: string
  trigger: string
  duration_s: number
  status: 'ok' | 'partial' | 'error'
  fetched: number
  added: number
  updated: number
  total: number
  sources: Record<string, SourceStat>
  errors: Record<string, string>
}

interface Stats {
  total: number
  today: number
  new_today: number
  starred: number
  by_source: Record<string, number>
}

interface ItemsResp {
  ok: boolean
  items: RadarItem[]
  matched: number
  stats: Stats
  last_run: RunInfo | null
}

const SOURCES: { k: string; l: string; color: string }[] = [
  { k: '', l: '全部来源', color: '' },
  { k: 'joinquant', l: '聚宽社区', color: 'text-amber-400 border-amber-500/40 bg-amber-500/10' },
  { k: 'guorn', l: '果仁社区', color: 'text-emerald-400 border-emerald-500/40 bg-emerald-500/10' },
  { k: 'github', l: 'GitHub', color: 'text-sky-400 border-sky-500/40 bg-sky-500/10' },
]

const RANGES: { k: string; l: string }[] = [
  { k: 'all', l: '全部时间' },
  { k: 'today', l: '今日发布' },
  { k: '3d', l: '近 3 天' },
  { k: '7d', l: '近 7 天' },
  { k: 'starred', l: '只看收藏' },
]

const STATUS_LABEL: Record<string, string> = { new: '待看', adopted: '已采纳', ignored: '已忽略' }

async function req<T>(path: string, init?: RequestInit): Promise<T> {
  const r = await fetch(API + path, {
    credentials: 'include',
    ...init,
    headers: { 'Content-Type': 'application/json', ...(init?.headers || {}) },
  })
  const text = await r.text()
  let data: any = null
  try {
    data = text ? JSON.parse(text) : null
  } catch {
    data = null
  }
  if (!r.ok || !data || data.ok === false) {
    throw new Error((data && (data.error || data.detail)) || `请求失败 (${r.status})`)
  }
  return data as T
}

function fmtStats(s: Record<string, number>): string {
  const parts: string[] = []
  if (s.stars) parts.push(`★ ${s.stars}`)
  if (s.forks) parts.push(`fork ${s.forks}`)
  if (s.view) parts.push(`浏览 ${s.view}`)
  if (s.reply) parts.push(`回复 ${s.reply}`)
  if (s.like) parts.push(`赞 ${s.like}`)
  return parts.join(' · ')
}

function srcColor(k: string): string {
  return SOURCES.find(s => s.k === k)?.color || 'text-muted border-border bg-base'
}

function srcLabel(it: RadarItem): string {
  return it.source_label || SOURCES.find(s => s.k === it.source)?.l || it.source
}

export function StrategyRadar() {
  const [data, setData] = useState<ItemsResp | null>(null)
  const [loading, setLoading] = useState(false)
  const [err, setErr] = useState('')
  const [source, setSource] = useState('')
  const [range, setRange] = useState('all')
  const [status, setStatus] = useState('all')
  const [q, setQ] = useState('')
  const [refreshing, setRefreshing] = useState(false)
  const [refreshMsg, setRefreshMsg] = useState('')
  const [busyId, setBusyId] = useState('')

  const load = useCallback(async () => {
    setLoading(true)
    setErr('')
    try {
      const sp = new URLSearchParams()
      if (source) sp.set('source', source)
      if (range !== 'all') sp.set('range', range)
      if (q.trim()) sp.set('q', q.trim())
      const res = await req<ItemsResp>(`/items?${sp.toString()}`)
      setData(res)
    } catch (e: any) {
      setErr(e?.message || '加载失败')
    } finally {
      setLoading(false)
    }
  }, [source, range, q])

  useEffect(() => {
    void load()
  }, [load])

  const items = useMemo(() => {
    const list = data?.items || []
    if (status === 'all') return list.filter(x => x.status !== 'ignored' || true)
    return list.filter(x => (x.status || 'new') === status)
  }, [data, status])

  const doRefresh = useCallback(async () => {
    if (refreshing) return
    setRefreshing(true)
    setRefreshMsg('正在抓取聚宽 / 果仁 / GitHub（约 10–25 秒）…')
    try {
      const j = await req<{ job_id: string; reused?: boolean }>('/refresh', { method: 'POST', body: '{}' })
      for (let i = 0; i < 45; i++) {
        await new Promise(r => window.setTimeout(r, 2000))
        const st = await req<{ status: string; error?: string; run?: RunInfo }>(`/refresh/${j.job_id}`)
        if (st.status === 'ok') {
          const r = st.run
          setRefreshMsg(
            r
              ? `抓取完成：共 ${r.fetched} 条，新增 ${r.added} 条，耗时 ${r.duration_s}s` +
                  (r.errors && Object.keys(r.errors).length ? `；部分来源失败：${Object.keys(r.errors).map(k => SOURCES.find(s => s.k === k)?.l || k).join('、')}` : '')
              : '抓取完成',
          )
          await load()
          setRefreshing(false)
          return
        }
        if (st.status === 'error') {
          setRefreshMsg(`抓取失败：${st.error || '未知错误'}`)
          setRefreshing(false)
          return
        }
      }
      setRefreshMsg('抓取超时，请稍后查看')
    } catch (e: any) {
      setRefreshMsg(`抓取失败：${e?.message || '请求失败'}`)
    }
    setRefreshing(false)
  }, [refreshing, load])

  const patch = useCallback(
    async (it: RadarItem, body: Partial<Pick<RadarItem, 'starred' | 'status'>>) => {
      setBusyId(it.id)
      try {
        await req(`/items/update`, { method: 'POST', body: JSON.stringify({ id: it.id, ...body }) })
        setData(prev => {
          if (!prev) return prev
          const next = { ...prev, items: prev.items.map(x => (x.id === it.id ? { ...x, ...body } : x)) }
          if (typeof body.starred === 'boolean') {
            const delta = (body.starred ? 1 : 0) - (it.starred ? 1 : 0) // 收藏统计同步增减（it 为点击前的快照）
            next.stats = { ...prev.stats, starred: Math.max(0, prev.stats.starred + delta) }
          }
          return next
        })
      } catch (e: any) {
        setErr(e?.message || '更新失败')
      } finally {
        setBusyId('')
      }
    },
    [],
  )

  const lastRun = data?.last_run
  const stats = data?.stats

  return (
    <div className="flex h-full min-h-0 flex-col overflow-hidden bg-base">
      <div className="flex flex-wrap items-center justify-between gap-2 border-b border-border px-4 py-3">
        <div>
          <h1 className="text-base font-semibold text-primary">策略情报站</h1>
          <p className="mt-0.5 text-[11px] text-muted">
            每天 20:00 自动抓取聚宽社区 / 果仁社区 / GitHub 的最新公开策略帖与仓库；仅作思路候选，社区策略常见未计手续费或过拟合，务必自己回测验证
          </p>
        </div>
        <div className="flex items-center gap-2">
          {refreshMsg && <span className="text-[11px] text-secondary">{refreshMsg}</span>}
          <button
            onClick={() => void doRefresh()}
            disabled={refreshing}
            className="inline-flex items-center gap-1 rounded-btn border border-accent/50 bg-accent/10 px-3 py-1.5 text-xs font-medium text-accent hover:bg-accent/20 disabled:opacity-60"
          >
            {refreshing ? '抓取中…' : '⟳ 立即刷新'}
          </button>
        </div>
      </div>

      <div className="border-b border-border px-4 py-2 text-[11px] text-muted">
        {lastRun ? (
          <span>
            上次抓取：{lastRun.at}（{lastRun.trigger === 'auto' ? '定时' : '手动'}，耗时 {lastRun.duration_s}s）
            {' · '}聚宽 {lastRun.sources?.joinquant?.count ?? 0} 条
            {lastRun.sources?.joinquant?.error ? <span className="text-bear">（失败）</span> : null}
            {' · '}果仁 {lastRun.sources?.guorn?.count ?? 0} 条
            {lastRun.sources?.guorn?.error ? <span className="text-bear">（失败）</span> : null}
            {' · '}GitHub {lastRun.sources?.github?.count ?? 0} 条
            {lastRun.sources?.github?.error ? (
              <span className="text-amber-400" title={lastRun.sources.github.error}>（限流/失败）</span>
            ) : null}
          </span>
        ) : (
          <span>还没有抓取记录，点右上角「立即刷新」抓一次。</span>
        )}
        {stats && (
          <span className="ml-3">
            库内共 {stats.total} 条 · 今日发布 {stats.today} · 今日新收录 {stats.new_today} · 收藏 {stats.starred}
          </span>
        )}
      </div>

      <div className="flex flex-wrap items-center gap-2 border-b border-border px-4 py-2">
        <div className="inline-flex overflow-hidden rounded-btn border border-border">
          {SOURCES.map(s => (
            <button
              key={s.k}
              onClick={() => setSource(s.k)}
              className={`px-2.5 py-1 text-[11px] ${source === s.k ? 'bg-accent/15 font-medium text-accent' : 'text-secondary hover:text-primary'}`}
            >
              {s.l}
            </button>
          ))}
        </div>
        <div className="inline-flex overflow-hidden rounded-btn border border-border">
          {RANGES.map(r => (
            <button
              key={r.k}
              onClick={() => setRange(r.k)}
              className={`px-2.5 py-1 text-[11px] ${range === r.k ? 'bg-accent/15 font-medium text-accent' : 'text-secondary hover:text-primary'}`}
            >
              {r.l}
            </button>
          ))}
        </div>
        <div className="inline-flex overflow-hidden rounded-btn border border-border">
          {[
            { k: 'all', l: '不限状态' },
            { k: 'new', l: '待看' },
            { k: 'adopted', l: '已采纳' },
            { k: 'ignored', l: '已忽略' },
          ].map(s => (
            <button
              key={s.k}
              onClick={() => setStatus(s.k)}
              className={`px-2.5 py-1 text-[11px] ${status === s.k ? 'bg-accent/15 font-medium text-accent' : 'text-secondary hover:text-primary'}`}
            >
              {s.l}
            </button>
          ))}
        </div>
        <input
          value={q}
          onChange={e => setQ(e.target.value)}
          placeholder="搜标题 / 摘要关键词，如 轮动、ETF、小市值"
          className="ml-auto w-64 rounded-btn border border-border bg-surface px-2.5 py-1 text-xs text-primary outline-none focus:border-accent"
        />
      </div>

      <div className="min-h-0 flex-1 overflow-auto px-4 py-3">
        {err && <div className="mb-2 rounded-btn border border-bear/40 bg-bear/5 px-3 py-2 text-xs text-bear">{err}</div>}
        {loading && !data && <div className="py-10 text-center text-xs text-muted">加载中…</div>}
        {!loading && items.length === 0 && data && (
          <div className="py-10 text-center text-xs text-muted">
            {stats && stats.total === 0 ? '情报库还是空的，点右上角「立即刷新」抓取一次。' : '当前筛选条件下没有条目。'}
          </div>
        )}

        <div className="flex flex-col gap-2">
          {items.map(it => (
            <div
              key={it.id}
              className={`rounded-btn border px-3 py-2.5 ${
                it.status === 'ignored'
                  ? 'border-border bg-base opacity-55'
                  : it.starred
                    ? 'border-amber-500/40 bg-amber-500/5'
                    : 'border-border bg-surface'
              }`}
            >
              <div className="flex items-start gap-2">
                <span className={`mt-0.5 shrink-0 rounded border px-1.5 py-0.5 text-[10px] ${srcColor(it.source)}`}>{srcLabel(it)}</span>
                <div className="min-w-0 flex-1">
                  <div className="flex flex-wrap items-center gap-x-2 gap-y-1">
                    <a
                      href={it.url}
                      target="_blank"
                      rel="noreferrer"
                      className="text-sm font-medium text-primary hover:text-accent hover:underline"
                    >
                      {it.title}
                    </a>
                    {it.tags?.map(t => (
                      <span key={t} className="rounded bg-base px-1.5 py-0.5 text-[10px] text-muted">
                        {t}
                      </span>
                    ))}
                    {it.status === 'adopted' && (
                      <span className="rounded border border-bull/40 bg-bull/10 px-1.5 py-0.5 text-[10px] text-bull">已采纳</span>
                    )}
                    {it.status === 'ignored' && <span className="text-[10px] text-muted">已忽略</span>}
                  </div>
                  {it.summary && <div className="mt-1 line-clamp-2 text-xs leading-5 text-secondary">{it.summary}</div>}
                  <div className="mt-1 text-[10.5px] text-muted">
                    {it.author ? `${it.author} · ` : ''}
                    {it.published_at}
                    {fmtStats(it.stats || {}) ? ` · ${fmtStats(it.stats || {})}` : ''}
                    {it.first_seen ? ` · 收录于 ${it.first_seen.slice(5, 16)}` : ''}
                  </div>
                </div>
                <div className="flex shrink-0 flex-col items-end gap-1">
                  <button
                    onClick={() => void patch(it, { starred: !it.starred })}
                    disabled={busyId === it.id}
                    title={it.starred ? '取消收藏' : '收藏'}
                    className={`rounded-btn border px-2 py-0.5 text-xs ${it.starred ? 'border-amber-500/50 bg-amber-500/10 text-amber-400' : 'border-border text-muted hover:text-amber-400'}`}
                  >
                    {it.starred ? '★ 已收藏' : '☆ 收藏'}
                  </button>
                  <div className="flex gap-1">
                    {it.status !== 'adopted' && (
                      <button
                        onClick={() => void patch(it, { status: 'adopted' })}
                        disabled={busyId === it.id}
                        className="rounded-btn border border-bull/40 px-2 py-0.5 text-[10.5px] text-bull hover:bg-bull/10"
                      >
                        已采纳
                      </button>
                    )}
                    {it.status !== 'ignored' ? (
                      <button
                        onClick={() => void patch(it, { status: 'ignored' })}
                        disabled={busyId === it.id}
                        className="rounded-btn border border-border px-2 py-0.5 text-[10.5px] text-muted hover:text-bear"
                      >
                        忽略
                      </button>
                    ) : (
                      <button
                        onClick={() => void patch(it, { status: 'new' })}
                        disabled={busyId === it.id}
                        className="rounded-btn border border-border px-2 py-0.5 text-[10.5px] text-muted hover:text-primary"
                      >
                        恢复
                      </button>
                    )}
                  </div>
                </div>
              </div>
            </div>
          ))}
        </div>

        <div className="mt-4 text-[10.5px] leading-5 text-muted">
          说明：只抓取公开列表页 / 公开接口，低频限速，不绕过登录、验证码或付费墙；「已采纳」= 打算把这条思路改造成 TSP 策略去回测，不代表可直接实盘。
          当前状态：{STATUS_LABEL.new}/{STATUS_LABEL.adopted}/{STATUS_LABEL.ignored}；社区内容版权归原作者，仅供个人研究。
        </div>
      </div>
    </div>
  )
}