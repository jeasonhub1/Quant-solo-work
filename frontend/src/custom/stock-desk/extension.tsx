import { lazy } from 'react'
import { CandlestickChart } from 'lucide-react'
import type { FrontendExtension } from '@/extensions/types'

export const StockDesk = lazy(() => import('./Page').then(m => ({ default: m.StockDesk })))

const extension: FrontendExtension = {
  id: 'company.stock-desk',
  apiVersion: 1,
  routes: [
    { id: 'stock-desk', path: '/stock-desk', component: StockDesk },
  ],
  navigation: [
    { id: 'stock-desk', routeId: 'stock-desk', label: '个股观察台', icon: CandlestickChart, order: 6 },
  ],
}

export default extension