// Parses every ```mermaid block in the documentation and the README with
// Mermaid itself, and fails on the first that does not parse.
//
// Needed because the diagrams are rendered in the reader's browser:
// `vitepress build` passes a broken diagram without a word, and the page then
// shows a syntax-error box instead.
//
//   npm run check:mermaid
import { readFileSync, readdirSync, statSync } from 'node:fs'
import { join, relative } from 'node:path'
import { fileURLToPath } from 'node:url'
import { JSDOM } from 'jsdom'

// Mermaid's parser reaches for DOMPurify, which needs a window.
const { window } = new JSDOM('')
globalThis.window = window
globalThis.document = window.document
globalThis.DOMPurify = (await import('dompurify')).default(window)

const { default: mermaid } = await import('mermaid')
mermaid.initialize({ startOnLoad: false, securityLevel: 'strict' })

const docs = fileURLToPath(new URL('..', import.meta.url))
const repo = join(docs, '..')

function* markdown(dir) {
  for (const name of readdirSync(dir)) {
    if (name === 'node_modules' || name.startsWith('.')) continue
    const path = join(dir, name)
    if (statSync(path).isDirectory()) yield* markdown(path)
    else if (name.endsWith('.md')) yield path
  }
}

const files = [...markdown(docs), join(repo, 'README.md')]
let count = 0
let failed = 0
for (const file of files) {
  const text = readFileSync(file, 'utf8')
  for (const match of text.matchAll(/^```mermaid\n([\s\S]*?)^```/gm)) {
    count += 1
    const line = text.slice(0, match.index).split('\n').length
    try {
      await mermaid.parse(match[1])
    } catch (error) {
      failed += 1
      console.error(`${relative(repo, file)}:${line}: ${String(error.message ?? error).split('\n').slice(0, 4).join('\n  ')}`)
    }
  }
}
console.log(`${count} Mermaid diagram(s) in ${files.length} file(s), ${failed} broken`)
process.exit(failed ? 1 : 0)
