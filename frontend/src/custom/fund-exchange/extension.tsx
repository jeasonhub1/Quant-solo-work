import { lazy } from 'react'
import { Coins } from 'lucide-react'
import type { FrontendExtension } from '@/extensions/types'

export const FundExchange = lazy(() => import('./Page').then(m => ({ default: m.FundExchange })))

const extension: FrontendExtension = {
  id: 'company.fund-exchange',
  apiVersion: 1,
  routes: [
    { id: 'fund-exchange', path: '/fund-exchange', component: FundExchange },
  ],
  navigation: [
    { id: 'fund-exchange', routeId: 'fund-exchange', label: '场内基金', icon: Coins, order: 6 },
  ],
}

export default extension