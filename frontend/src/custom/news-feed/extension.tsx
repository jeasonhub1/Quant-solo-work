import { lazy } from 'react'
import { Rss } from 'lucide-react'
import type { FrontendExtension } from '@/extensions/types'

export const NewsFeed = lazy(() => import('./Page').then(m => ({ default: m.NewsFeed })))

const extension: FrontendExtension = {
  id: 'company.news-feed',
  apiVersion: 1,
  routes: [
    { id: 'news-feed', path: '/news-feed', component: NewsFeed },
  ],
  navigation: [
    { id: 'news-feed', routeId: 'news-feed', label: '财经快讯', icon: Rss, order: 9 },
  ],
}

export default extension