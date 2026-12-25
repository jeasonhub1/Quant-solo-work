import { useEffect, useRef } from 'react'
import * as echarts from 'echarts'

/** 日K / 当日分时 图表组件（基金工作台与个股观察台共用） */
export interface KlinePoint {
  date: string; open: number; close: number; high: number; low: number
  volume: number; amount?: number | null; pct?: number | null; turnover?: number | null; live?: boolean
}
export interface MinutePoint {
  t: string; price: number; avg: number | null; vol: number; amount: number; pct: number | null; cum_vol?: number; cum_amount?: number
}
export interface IntradayDay { date: string; is_today: boolean; prev_close: number | null; points: MinutePoint[] }
export interface IntradayData { code: string; name: string | null; src: string; days: IntradayDay[]; realtime: KlineRealtime | null }
export interface KlineRealtime {
  price: number | null; prev_close: number | null; open: number | null; high: number | null; low: number | null
  change: number | null; pct: number | null; volume?: number | null; amount_wan: number | null; turnover: number | null
  time?: string | null; raw_time?: string | null; src?: string; is_today?: boolean
}

export function KlineChart({ points, days }: { points: KlinePoint[]; days: number }) {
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

export const INTRADAY_SLOTS: string[] = (() => {
  const out: string[] = []
  const push = (h0: number, m0: number, h1: number, m1: number) => {
    for (let m = h0 * 60 + m0; m <= h1 * 60 + m1; m++) out.push(`${String(Math.floor(m / 60)).padStart(2, '0')}:${String(m % 60).padStart(2, '0')}`)
  }
  push(9, 30, 11, 30)
  push(13, 0, 15, 30)
  return out
})()

/** 当日分时面板图：mode=line 分时（1分钟价格+均价+分钟量），mode=m5 由1分钟聚合的5分钟K线 */
export function IntradayChart({ points, prevClose, mode }: { points: MinutePoint[]; prevClose: number | null; mode: 'line' | 'm5' }) {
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

