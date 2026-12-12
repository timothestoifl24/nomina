import { defineConfig } from 'vitepress'
import { withMermaid } from 'vitepress-plugin-mermaid'

const repo = 'https://github.com/timothestoifl24/nomina'
const dockerHub = 'https://hub.docker.com/r/timothestoifl24/nomina'
const site = 'https://nomina.timothestoifl24.dev'

// withMermaid renders ```mermaid blocks as diagrams, following the site's
// light/dark switch. Mermaid is bundled into the site: no CDN at runtime.
export default withMermaid(defineConfig({
  title: 'Nomina',
  titleTemplate: ':title · Nomina',
  description:
    'Self-hosted authoritative DNS and forwarding with a friendly admin panel: PowerDNS, PostgreSQL and a setup wizard, started with one command.',
  lang: 'en-GB',
  cleanUrls: true,
  lastUpdated: true,
  // Dark by default, like the other timothestoifl24.dev sites; the switch
  // in the nav still offers light.
  appearance: 'dark',
  sitemap: { hostname: site },

  // The panel's own URLs are meant to be unreachable from a build machine.
  ignoreDeadLinks: [/^https?:\/\/(localhost|127\.0\.0\.1)/],

  head: [
    ['link', { rel: 'icon', type: 'image/svg+xml', href: '/brand/favicon.svg' }],
    ['link', { rel: 'icon', href: '/brand/favicon.ico', sizes: '48x48' }],
    ['link', { rel: 'apple-touch-icon', href: '/brand/apple-touch-icon.png' }],
    ['meta', { name: 'theme-color', content: '#15152E' }],
    ['meta', { property: 'og:type', content: 'website' }],
    ['meta', { property: 'og:site_name', content: 'Nomina' }],
    ['meta', { property: 'og:url', content: `${site}/` }],
    ['meta', { property: 'og:image', content: `${site}/brand/og-image.png` }],
    ['meta', { name: 'twitter:card', content: 'summary_large_image' }],
    [
      'meta',
      {
        property: 'og:description',
        content:
          'Authoritative DNS and forwarding with a friendly admin panel — PowerDNS, dnsdist and PostgreSQL in one container, started with one command.',
      },
    ],
  ],

  themeConfig: {
    logo: '/brand/icon.svg',

    nav: [
      { text: 'Guide', link: '/guide' },
      { text: 'Architecture', link: '/architecture' },
      { text: 'API', link: '/api' },
      { text: 'Screenshots', link: '/screenshots' },
      {
        text: 'Setup',
        items: [
          { text: 'Docker / Podman', link: '/setup/' },
          { text: 'Build from source', link: '/setup/source' },
          { text: 'dnsdist & encrypted DNS', link: '/dnsdist' },
          { text: 'Advanced configuration', link: '/advanced-config' },
          { text: 'Upgrading', link: '/upgrading' },
        ],
      },
      {
        text: 'Reference',
        items: [
          { text: 'Changelog', link: `${repo}/blob/main/CHANGELOG.md` },
          { text: 'Releases', link: `${repo}/releases` },
          { text: 'Container images', link: dockerHub },
          { text: 'Security policy', link: `${repo}/security/policy` },
        ],
      },
      { text: 'FAQ', link: '/faq' },
    ],

    sidebar: [
      {
        text: 'Getting started',
        items: [
          { text: 'Overview', link: '/' },
          { text: 'Guide', link: '/guide' },
          { text: 'Architecture', link: '/architecture' },
          { text: 'Screenshots', link: '/screenshots' },
        ],
      },
      {
        text: 'Setup',
        items: [
          { text: 'Docker / Podman', link: '/setup/' },
          { text: 'Build from source', link: '/setup/source' },
          { text: 'dnsdist & encrypted DNS', link: '/dnsdist' },
          { text: 'Advanced configuration', link: '/advanced-config' },
          { text: 'Upgrading', link: '/upgrading' },
        ],
      },
      {
        text: 'Reference',
        items: [
          { text: 'REST API', link: '/api' },
          { text: 'FAQ', link: '/faq' },
          { text: 'Changelog', link: `${repo}/blob/main/CHANGELOG.md` },
        ],
      },
    ],

    socialLinks: [
      {
        icon: 'docker',
        link: dockerHub,
        ariaLabel: 'Docker Hub',
      },
      { icon: 'github', link: repo },
    ],

    editLink: {
      pattern: `${repo}/edit/main/docs/:path`,
      text: 'Edit this page on GitHub',
    },

    search: { provider: 'local' },

    outline: { level: [2, 3] },

    footer: {
      message: 'Released under the GPL-3.0 License.',
      copyright: `© ${new Date().getFullYear()} Timothé Stoifl`,
    },
  },

  // Mermaid pulls in CommonJS-only packages (fastdom among them) that Vite's
  // dev server serves untransformed unless they are pre-bundled.
  vite: {
    optimizeDeps: { include: ['mermaid', 'fastdom'] },
  },

  mermaid: {
    securityLevel: 'strict',
    flowchart: { htmlLabels: true, curve: 'basis' },
  },
}))
