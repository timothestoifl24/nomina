<script setup lang="ts">
// The REST API reference, rendered by Swagger UI from /openapi.json -- the
// document CI keeps in step with the code. swagger-ui-dist is a dependency
// of the docs site itself, so nothing is loaded from a CDN.
import { onMounted, ref } from 'vue'
import { withBase } from 'vitepress'

const target = ref<HTMLElement | null>(null)
const failed = ref('')

onMounted(async () => {
  try {
    await import('swagger-ui-dist/swagger-ui.css')
    const { SwaggerUIBundle } = await import('swagger-ui-dist')
    SwaggerUIBundle({
      url: withBase('/openapi.json'),
      domNode: target.value,
      deepLinking: false,
      docExpansion: 'none',
      defaultModelsExpandDepth: 0,
      // There is no server behind the docs site; "Try it out" belongs on
      // your own panel's /api/docs.
      supportedSubmitMethods: [],
      validatorUrl: null,
    })
  } catch (error) {
    failed.value = String(error)
  }
})
</script>

<template>
  <div class="api-reference">
    <p v-if="failed" class="warning">The reference could not be loaded: {{ failed }}</p>
    <div ref="target" />
  </div>
</template>

<style>
/* Swagger UI brings its own light styling; give it a light card in dark mode. */
.api-reference .swagger-ui {
  background: #fff;
  border-radius: 8px;
  padding: 0.5rem 1rem;
  margin-top: 1rem;
}
.api-reference .swagger-ui .info { display: none; }
.vp-doc .api-reference .swagger-ui table { display: table; }
.vp-doc .api-reference .swagger-ui a { text-decoration: none; }
</style>
