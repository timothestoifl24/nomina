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
      // Desktop: in the nav bar. Mobile: a "Version" row under Appearance in the menu
      // (the bar copy hides below 768px; custom.css moves the row above the social links).
      'nav-bar-content-before': () => h(ChannelSwitch),
      'nav-screen-content-after': () => h(ChannelSwitch, { variant: 'screen' }),
    }),
  enhanceApp({ app }) {
    app.component('ApiReference', ApiReference)
  },
} satisfies Theme
