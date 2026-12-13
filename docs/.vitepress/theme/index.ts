import { h } from 'vue'
import DefaultTheme from 'vitepress/theme'
import type { Theme } from 'vitepress'
// Same type pairing as the panel itself and the sibling sites.
import '@fontsource-variable/inter'
import '@fontsource-variable/jetbrains-mono'
import './custom.css'
import ApiReference from './components/ApiReference.vue'
import ChannelSwitch from './components/ChannelSwitch.vue'

export default {
  extends: DefaultTheme,
  Layout: () =>
    h(DefaultTheme.Layout, null, {
      // Visible on desktop and in the mobile menu, on both builds.
      'nav-bar-content-before': () => h(ChannelSwitch),
      'nav-screen-content-before': () => h(ChannelSwitch),
    }),
  enhanceApp({ app }) {
    app.component('ApiReference', ApiReference)
  },
} satisfies Theme
