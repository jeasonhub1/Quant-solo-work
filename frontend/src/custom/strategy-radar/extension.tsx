import { lazy } from 'react'
import { Newspaper } from 'lucide-react'
import type { FrontendExtension } from '@/extensions/types'

export const StrategyRadar = lazy(() => import('./Page').then(m => ({ default: m.StrategyRadar })))

const extension: FrontendExtension = {
  id: 'company.strategy-radar',
  apiVersion: 1,
  routes: [
    { id: 'strategy-radar', path: '/strategy-radar', component: StrategyRadar },
  ],
  navigation: [
    { id: 'strategy-radar', routeId: 'strategy-radar', label: '策略情报', icon: Newspaper, order: 7 },
  ],
}

export default extension