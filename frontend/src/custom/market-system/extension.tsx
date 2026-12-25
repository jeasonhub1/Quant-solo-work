import { lazy } from 'react'
import { Activity } from 'lucide-react'
import type { FrontendExtension } from '@/extensions/types'

export const MarketSystem = lazy(() => import('./Page').then(m => ({ default: m.MarketSystem })))

const extension: FrontendExtension = {
  id: 'company.market-system',
  apiVersion: 1,
  routes: [
    { id: 'market-system', path: '/market-system', component: MarketSystem },
  ],
  navigation: [
    { id: 'market-system', routeId: 'market-system', label: '市场交易系统', icon: Activity, order: 6 },
  ],
}

export default extension