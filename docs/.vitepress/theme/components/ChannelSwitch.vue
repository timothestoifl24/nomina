<script setup lang="ts">
// Production / Development buttons, shown on both builds of the site.
// Production lives at the site root, Development under /dev/. The links are
// plain root-relative hrefs (not withBase) so each build points at the other.
// The vp-raw class keeps VitePress's client router from intercepting the
// click: the other build is a separate site, so it needs a real page load.
import { computed } from 'vue'
import { useData } from 'vitepress'

const { site } = useData()
const isDev = computed(() => site.value.base.startsWith('/dev'))
</script>

<template>
  <nav class="channel-switch vp-raw" aria-label="Documentation version">
    <a href="/" :class="{ active: !isDev }" :aria-current="!isDev ? 'true' : undefined">Production</a>
    <a href="/dev/" :class="{ active: isDev }" :aria-current="isDev ? 'true' : undefined">Development</a>
  </nav>
</template>

<style scoped>
.channel-switch {
  display: flex;
  gap: 2px;
  padding: 2px;
  margin: 0 12px 0 28px;
  border: 1px solid var(--vp-c-divider);
  border-radius: 999px;
  font-size: 12px;
  font-weight: 600;
}
.channel-switch a {
  padding: 3px 10px;
  border-radius: 999px;
  color: var(--vp-c-text-2);
  text-decoration: none;
  transition: color 0.2s, background-color 0.2s;
}
.channel-switch a:hover { color: var(--vp-c-text-1); }
.channel-switch a.active {
  color: var(--vp-c-white);
  background: var(--vp-c-brand-3);
}
</style>
