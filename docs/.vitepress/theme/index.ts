import DefaultTheme from 'vitepress/theme'
import type { Theme } from 'vitepress'
// Same type pairing as the panel itself and the sibling sites.
import '@fontsource-variable/inter'
import '@fontsource-variable/jetbrains-mono'
import './custom.css'
import ApiReference from './components/ApiReference.vue'

export default {
  extends: DefaultTheme,
  enhanceApp({ app }) {
    app.component('ApiReference', ApiReference)
  },
} satisfies Theme
