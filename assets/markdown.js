import MarkdownIt from './markdown-it.js'

const parser = new MarkdownIt({ html: false, linkify: false })
parser.renderer.rules.image = (tokens, index) =>
  `<span class="image-alt">${parser.utils.escapeHtml(tokens[index].content || 'Image')}</span>`

const slug = (text) =>
  text
    .trim()
    .toLowerCase()
    .replace(/[^\p{L}\p{M}\p{N}_\s-]/gu, '')
    .replace(/\s/g, '-')

const collapseHyphens = (text) => text.replace(/-+/g, '-')

const ORIGIN = 'https://local.invalid'

export function render(body, source, currentPath = '', options = {}) {
  const { onNavigate = null, canNavigate = null } = options
  const front = source.match(/^\uFEFF?---[ \t]*\r?\n([\s\S]*?)\r?\n(?:---|\.\.\.)[ \t]*(?:\r?\n|$)/)
  const metadata = front && /^[\w.-]+:(?:\s|$)/m.test(front[1])
  body.innerHTML = parser.render(metadata ? source.slice(front[0].length) : source)
  if (metadata) {
    const details = document.createElement('details')
    details.className = 'frontmatter'
    const summary = document.createElement('summary')
    summary.textContent = 'Frontmatter'
    const pre = document.createElement('pre')
    pre.textContent = front[1]
    details.append(summary, pre)
    body.prepend(details)
  }

  const headings = new Map()
  const collapsedHeadings = new Map()
  for (const heading of body.querySelectorAll('h1,h2,h3,h4,h5,h6')) {
    const name = slug(heading.textContent)
    let key = name
    for (let i = 1; headings.has(key); i++) key = `${name}-${i}`
    headings.set(key, heading)
    const collapsed = collapseHyphens(key)
    if (!collapsedHeadings.has(collapsed)) collapsedHeadings.set(collapsed, heading)
  }

  const scrollToHash = (rawHash, { behavior = 'smooth' } = {}) => {
    if (!rawHash) return false
    let key = rawHash.startsWith('#') ? rawHash.slice(1) : rawHash
    try {
      key = decodeURIComponent(key)
    } catch {}
    const lower = key.toLowerCase()
    const slugged = slug(key)
    const heading =
      headings.get(lower) ||
      headings.get(slugged) ||
      collapsedHeadings.get(collapseHyphens(lower)) ||
      collapsedHeadings.get(collapseHyphens(slugged))
    if (!heading) return false
    heading.scrollIntoView({ behavior, block: 'start' })
    return true
  }

  const basePath = currentPath ? '/' + currentPath.split('/').map(encodeURIComponent).join('/') : '/'
  const baseUrl = new URL(basePath, ORIGIN)

  for (const anchor of body.querySelectorAll('a')) {
    const href = anchor.getAttribute('href')
    if (!href) continue
    if (href.startsWith('#')) {
      anchor.onclick = (e) => {
        e.preventDefault()
        scrollToHash(href)
      }
    } else if (/^https?:\/\//i.test(href)) {
      anchor.target = '_blank'
      anchor.rel = 'noreferrer noopener'
    } else {
      anchor.removeAttribute('href')
      try {
        anchor.title = decodeURIComponent(href)
      } catch {
        anchor.title = href
      }
      if (!/^(?:[a-z]+:|\/\/)/i.test(href)) {
        let resolved
        try {
          resolved = new URL(href, baseUrl)
        } catch {
          continue
        }
        if (resolved.origin !== ORIGIN) continue
        let targetPath
        try {
          targetPath = decodeURIComponent(resolved.pathname.replace(/^\/+/, ''))
        } catch {
          continue
        }
        if (!targetPath) continue
        if (typeof canNavigate === 'function' && !canNavigate(targetPath)) {
          anchor.title = 'File not changed in this PR'
          continue
        }
        if (typeof onNavigate !== 'function') continue
        const hash = resolved.hash || ''
        anchor.href = '#'
        anchor.onclick = (event) => {
          event.preventDefault()
          onNavigate(targetPath, hash)
        }
      }
    }
  }

  for (const el of body.querySelectorAll('li')) {
    const first = (el.firstElementChild?.tagName === 'P' ? el.firstElementChild : el).firstChild
    const match = first?.nodeValue?.match(/^\[([xX ])\]\s+/)
    if (!match) continue
    const input = document.createElement('input')
    input.type = 'checkbox'
    input.disabled = true
    input.checked = match[1] !== ' '
    first.nodeValue = first.nodeValue.slice(match[0].length)
    first.before(input)
    el.classList.add('task')
  }

  for (const table of body.querySelectorAll('table')) {
    const scroll = document.createElement('div')
    scroll.className = 'table-wrap'
    table.before(scroll)
    scroll.append(table)
  }

  return { scrollToHash, headings }
}
