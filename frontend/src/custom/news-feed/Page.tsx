import { useCallback, useEffect, useRef, useState } from 'react'
import { PageHeader } from '@/components/PageHeader'
import { cn } from '@/lib/cn'

interface NewsItem {
  id: string
  time: string
  title: string
  summary: string
  url: string
  important: boolean
  tags: string[]
}
interface SourceInfo { id: string; name: string; desc: string }
interface ListResp {
  ok: boolean
  source: string
  source_name: string
  updated_at: string
  cached: boolean
  stale: boolean
  count: number
  oldest_time?: string
  items: NewsItem[]
  disclaimer?: string
  error?: string
}

const API = '/api/custom/news-feed'
const AUTO_REFRESH_S = 30

async function req<T>(path: string): Promise<T> {
  const res = await fetch(`${API}${path}`, { credentials: 'include' })
  const text = await res.text()
  let json: any = {}
  try { json = text ? JSON.parse(text) : {} } catch { /* ignore */ }
  if (!res.ok || json?.ok === false) throw new Error(json?.error || json?.detail || `${res.status} ${res.statusText}`)
  return json as T
}

function timeShort(t: string): string {
  // "2026-12-27 18:17:19" → "18:17"；非今日显示 "MM-DD HH:mm"
  const m = /^(\d{4})-(\d{2})-(\d{2})[ T](\d{2}):(\d{2})/.exec(t || '')
  if (!m) return t || '—'
  const now = new Date()
  const sameDay = Number(m[2]) === now.getMonth() + 1 && Number(m[3]) === now.getDate()
  return sameDay ? `${m[4]}:${m[5]}` : `${m[2]}-${m[3]} ${m[4]}:${m[5]}`
}

export function NewsFeed() {
  const [sources, setSources] = useState<SourceInfo[]>([])
  const [source, setSource] = useState('eastmoney')
  const [items, setItems] = useState<NewsItem[]>([])
  const [updatedAt, setUpdatedAt] = useState('')
  const [stale, setStale] = useState(false)
  const [keyword, setKeyword] = useState('')
  const [kwInput, setKwInput] = useState('')
  const [onlyImportant, setOnlyImportant] = useState(false)
  const [auto, setAuto] = useState(true)
  const [pages, setPages] = useState(1)
  const [loading, setLoading] = useState(false)
  const [err, setErr] = useState('')
  const [newIds, setNewIds] = useState<Set<string>>(new Set())
  const seenRef = useRef<Set<string>>(new Set())
  const firstLoadRef = useRef(true)
  const seqRef = useRef(0)

  const load = useCallback(async (force = false) => {
    const seq = ++seqRef.current
    setLoading(true)
    setErr('')
    try {
      const qs = new URLSearchParams({ source, limit: String(80 * pages), pages: String(pages), important: onlyImportant ? '1' : '0', force: force ? '1' : '0' })
      if (keyword.trim()) qs.set('keyword', keyword.trim())
      const j = await req<ListResp>(`/list?${qs.toString()}`)
      if (seq !== seqRef.current) return
      const next = j.items || []
      if (!firstLoadRef.current && pages === 1) {
        const fresh = next.filter(x => !seenRef.current.has(x.id)).map(x => x.id)
        setNewIds(new Set(fresh))
      } else if (pages > 1) {
        setNewIds(new Set())
      }
      firstLoadRef.current = false
      next.forEach(x => seenRef.current.add(x.id))
      setItems(next)
      setUpdatedAt(j.updated_at || '')
      setStale(Boolean(j.stale))
    } catch (e: any) {
      if (seq === seqRef.current) setErr(e?.message || '加载失败')
    } finally {
      if (seq === seqRef.current) setLoading(false)
    }
  }, [source, keyword, onlyImportant, pages])

  useEffect(() => {
    req<{ items: SourceInfo[] }>('/sources').then(j => setSources(j.items || [])).catch(() => {})
  }, [])

  useEffect(() => { void load(false) }, [load])

  useEffect(() => {
    if (!auto) return
    const t = window.setInterval(() => { void load(false) }, AUTO_REFRESH_S * 1000)
    return () => window.clearInterval(t)
  }, [auto, load])

  const switchSource = (id: string) => {
    if (id === source) return
    firstLoadRef.current = true
    seenRef.current = new Set()
    setNewIds(new Set())
    setItems([])
    setPages(1)
    setSource(id)
  }

  return (
    <div className="flex h-full flex-col">
      <PageHeader
        title="财经快讯"
        subtitle="可联网新闻源：东方财富 7×24 / 新浪财经 7×24 · 30 秒自动刷新（公开媒体信息，仅供参考不构成投资建议）"
        right={(
          <div className="flex items-center gap-2">
            <span className="hidden text-[11px] text-muted md:inline">
              {stale ? '源站暂不可用，展示缓存 · ' : ''}{updatedAt ? `更新于 ${updatedAt.slice(11)}` : ''}
            </span>
            <label className="flex items-center gap-1 rounded-btn border border-border px-2.5 py-1.5 text-xs text-secondary">
              <input type="checkbox" checked={auto} onChange={e => setAuto(e.target.checked)} className="accent-accent" />
              自动刷新
            </label>
            <button onClick={() => void load(true)} disabled={loading} className="rounded-btn border border-border px-3 py-1.5 text-xs hover:border-accent/40 disabled:opacity-50">
              {loading ? '加载中…' : '刷新'}
            </button>
          </div>
        )}
      />

      <div className="flex flex-wrap items-center gap-2 border-b border-border px-4 py-2.5">
        <div className="flex items-center gap-1 rounded-btn border border-border p-0.5">
          {(sources.length ? sources : [{ id: 'eastmoney', name: '东方财富 7×24', desc: '' }, { id: 'sina', name: '新浪财经 7×24', desc: '' }]).map(s => (
            <button
              key={s.id}
              onClick={() => switchSource(s.id)}
              className={cn(
                'rounded px-2.5 py-1 text-xs transition-colors',
                source === s.id ? 'bg-accent text-white' : 'text-secondary hover:text-foreground',
              )}
            >
              {s.name}
            </button>
          ))}
        </div>
        <form
          className="flex items-center gap-1"
          onSubmit={e => { e.preventDefault(); setKeyword(kwInput.trim()) }}
        >
          <input
            value={kwInput}
            onChange={e => setKwInput(e.target.value)}
            placeholder="关键词过滤，如 ETF / 央行 / 半导体"
            className="h-8 w-56 rounded-btn border border-border bg-transparent px-2.5 text-xs text-foreground placeholder:text-muted focus:border-accent/50 focus:outline-none"
          />
          <button type="submit" className="rounded-btn border border-border px-2.5 py-1.5 text-xs text-secondary hover:border-accent/40">筛选</button>
          {keyword && (
            <button type="button" onClick={() => { setKwInput(''); setKeyword('') }} className="rounded-btn px-2 py-1.5 text-xs text-muted hover:text-foreground">清除</button>
          )}
        </form>
        <label className="flex items-center gap-1 text-xs text-secondary">
          <input type="checkbox" checked={onlyImportant} onChange={e => setOnlyImportant(e.target.checked)} className="accent-accent" />
          仅看重要
        </label>
        <span className="ml-auto text-[11px] text-muted">共 {items.length} 条</span>
      </div>

      {err && (
        <div className="mx-4 mt-3 rounded-btn border border-bear/40 bg-bear/10 px-3 py-2 text-xs text-bear">
          加载失败：{err}
        </div>
      )}

      <div className="min-h-0 flex-1 overflow-y-auto px-4 py-3">
        {items.length === 0 && !loading && !err ? (
          <div className="py-16 text-center text-xs text-muted">暂无符合条件的快讯</div>
        ) : (
          <div className="flex flex-col gap-2">
            {items.map(it => (
              <div
                key={it.id}
                className={cn(
                  'rounded-card border px-3.5 py-2.5 transition-colors',
                  newIds.has(it.id) ? 'border-accent/50 bg-accent/5' : 'border-border hover:border-border/80',
                )}
              >
                <div className="flex items-start gap-3">
                  <div className="w-[62px] shrink-0 pt-0.5 font-mono text-[11px] text-muted">{timeShort(it.time)}</div>
                  <div className="min-w-0 flex-1">
                    <div className="flex items-start gap-1.5">
                      {it.important && (
                        <span className="mt-0.5 shrink-0 rounded bg-bear/15 px-1 py-0.5 text-[10px] font-medium leading-none text-bear">重要</span>
                      )}
                      {newIds.has(it.id) && (
                        <span className="mt-0.5 shrink-0 rounded bg-accent/20 px-1 py-0.5 text-[10px] font-medium leading-none text-accent">NEW</span>
                      )}
                      <a
                        href={it.url || '#'}
                        target="_blank"
                        rel="noreferrer"
                        className="text-[13px] font-medium leading-snug text-foreground hover:text-accent"
                      >
                        {it.title}
                      </a>
                    </div>
                    {it.summary && (
                      <div className="mt-1 text-xs leading-relaxed text-secondary">{it.summary}</div>
                    )}
                    {it.tags.length > 0 && (
                      <div className="mt-1.5 flex flex-wrap gap-1">
                        {it.tags.slice(0, 4).map((t, i) => (
                          <span key={i} className="rounded bg-elevated px-1.5 py-0.5 text-[10px] text-muted">{t}</span>
                        ))}
                      </div>
                    )}
                  </div>
                </div>
              </div>
            ))}
          </div>
        )}
        {items.length > 0 && (
          <div className="flex justify-center py-4">
            {pages < 5 ? (
              <button
                type="button"
                onClick={() => setPages(p => Math.min(5, p + 1))}
                disabled={loading}
                className="rounded-btn border border-border px-4 py-1.5 text-xs text-secondary transition-colors hover:border-accent/40 hover:text-foreground disabled:opacity-50"
              >
                {loading ? '加载中…' : `加载更早快讯（第 ${pages} / 5 页）`}
              </button>
            ) : (
              <span className="text-[11px] text-muted">已回看到最早一页（第 5 页）</span>
            )}
          </div>
        )}
      </div>
    </div>
  )
}