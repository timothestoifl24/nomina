import { defineConfig } from 'vitepress'
import { withMermaid } from 'vitepress-plugin-mermaid'

const repo = 'https://github.com/timothestoifl24/nomina'
const dockerHub = 'https://hub.docker.com/r/timothestoifl24/nomina'
const site = 'https://nomina.timothestoifl24.dev'

// One Pages site, two builds: production (main) at the root, development
// (develop) under /dev/. The docs workflow sets DOCS_CHANNEL=development.
const dev = process.env.DOCS_CHANNEL === 'development'

// withMermaid renders ```mermaid blocks as diagrams, following the site's
// light/dark switch. Mermaid is bundled into the site: no CDN at runtime.
export default withMermaid(defineConfig({
  title: 'Nomina',
  titleTemplate: ':title · Nomina',
  description:
    'Self-hosted authoritative DNS and forwarding with a web admin panel for zones, records and DNSSEC: PowerDNS, PostgreSQL and a setup wizard, started with one command.',
  lang: 'en-GB',
  base: dev ? '/dev/' : '/',
  cleanUrls: true,
  lastUpdated: true,
  // Dark by default, like the other timothestoifl24.dev sites; the switch
  // in the nav still offers light.
  appearance: 'dark',
  // The development build is not meant to be indexed.
  sitemap: dev ? undefined : { hostname: site },

  // The panel's own URLs are meant to be unreachable from a build machine.
  ignoreDeadLinks: [/^https?:\/\/(localhost|127\.0\.0\.1)/],

  head: [
    ...(dev ? [['meta', { name: 'robots', content: 'noindex' }] as [string, Record<string, string>]] : []),
    ['link', { rel: 'icon', type: 'image/svg+xml', href: `${dev ? '/dev' : ''}/brand/favicon.svg` }],
    ['link', { rel: 'icon', href: `${dev ? '/dev' : ''}/brand/favicon.ico`, sizes: '48x48' }],
    ['link', { rel: 'apple-touch-icon', href: `${dev ? '/dev' : ''}/brand/apple-touch-icon.png` }],
    ['meta', { name: 'theme-color', content: '#15152E' }],
    ['meta', { property: 'og:type', content: 'website' }],
    ['meta', { property: 'og:site_name', content: 'Nomina' }],
    ['meta', { property: 'og:url', content: `${site}${dev ? '/dev' : ''}/` }],
    ['meta', { property: 'og:image', content: `${site}${dev ? '/dev' : ''}/brand/og-image.png` }],
    ['meta', { property: 'og:title', content: 'Nomina · Self-hosted authoritative DNS' }],
    ['meta', { property: 'og:image:width', content: '1280' }],
    ['meta', { property: 'og:image:height', content: '640' }],
    ['meta', { property: 'og:image:alt', content: 'Nomina: the n arch logo with an amber dot, on indigo' }],
    ['meta', { name: 'twitter:card', content: 'summary_large_image' }],
    ['meta', { name: 'twitter:image', content: `${site}${dev ? '/dev' : ''}/brand/og-image.png` }],
    // Ko-fi "Support me" button, in the brand indigo. It draws into <body>, so wait for the page to load.
    ['script', { src: 'https://storage.ko-fi.com/cdn/scripts/overlay-widget.js', defer: '' }],
    [
      'script',
      {},
      `window.addEventListener('load', () => kofiWidgetOverlay.draw('timothestoifl24', {
        'type': 'floating-chat',
        'floating-chat.donateButton.text': 'Support me',
        'floating-chat.donateButton.background-color': '#3D348B',
        'floating-chat.donateButton.text-color': '#fff'
      }))`,
    ],
    [
      'meta',
      {
        property: 'og:description',
        content:
          'Authoritative DNS and forwarding with a web admin panel for zones, records and DNSSEC — PowerDNS, dnsdist and PostgreSQL in one container, started with one command.',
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
