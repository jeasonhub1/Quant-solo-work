import { lazy } from 'react'
import { PiggyBank } from 'lucide-react'
import type { FrontendExtension } from '@/extensions/types'

export const FundDesk = lazy(() => import('./Page').then(m => ({ default: m.FundDesk })))

const extension: FrontendExtension = {
  id: 'company.fund-desk',
  apiVersion: 1,
  routes: [
    { id: 'fund-desk', path: '/fund-desk', component: FundDesk },
  ],
  navigation: [
    { id: 'fund-desk', routeId: 'fund-desk', label: '基金工作台', icon: PiggyBank, order: 5 },
  ],
}

export default extension