import { createRouter, createWebHistory } from 'vue-router'

import Overview from '@/views/Overview.vue'
import RutMigrationView from '@/views/RutMigrationView.vue'
import WorkbenchView from '@/views/WorkbenchView.vue'

const router = createRouter({
  history: createWebHistory(),
  routes: [
    { path: '/', name: 'overview', component: Overview },
    { path: '/rut-migration', name: 'rut-migration', component: RutMigrationView },
    { path: '/:moduleKey', name: 'module', component: WorkbenchView, props: true },
  ],
})

export default router
