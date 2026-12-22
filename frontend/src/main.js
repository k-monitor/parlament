import { createApp } from 'vue'
import App from './App.vue'
import { router } from './router.js'
import { i18n } from './i18n.js'
import { installPageTitle } from './lib/pageTitle.js'
import { keepLanding } from './lib/landing.js'
import './styles.css'

installPageTitle(router)
const landed = keepLanding()
const app = createApp(App).use(router).use(i18n)
const mount = () => app.mount('#app')
if (landed) {
  // The page is already readable as the server sent it: swap it for the app once
  // the app has this route's code, not before. If that code never arrives (a
  // chunk that 404s after a deploy), the reader keeps the text instead of getting
  // an empty page under a menu.
  router.isReady().then(mount, () => {})
} else {
  mount()
}
