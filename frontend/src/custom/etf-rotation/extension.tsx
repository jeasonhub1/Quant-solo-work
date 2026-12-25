import { lazy } from 'react'
import { Repeat } from 'lucide-react'
import type { FrontendExtension } from '@/extensions/types'

export const EtfRotation = lazy(() => import('./Page').then(m => ({ default: m.EtfRotation })))

const extension: FrontendExtension = {
  id: 'company.etf-rotation',
  apiVersion: 1,
  routes: [
    { id: 'etf-rotation', path: '/etf-rotation', component: EtfRotation },
  ],
  navigation: [
    { id: 'etf-rotation', routeId: 'etf-rotation', label: 'ETF轮动', icon: Repeat, order: 8 },
  ],
}

export default extension