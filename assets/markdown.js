import MarkdownIt from './markdown-it.js'

const parser = new MarkdownIt({ html: false, linkify: false })
parser.renderer.rules.image = (tokens, index) =>
  `<span class="image-alt">${parser.utils.escapeHtml(tokens[index].content || '图片')}</span>`
const slug = (text) =>
  text
    .trim()
    .toLowerCase()
    .replace(/[^\p{L}\p{N}_\s-]/gu, '')
    .replace(/\s+/g, '-')
export function render(body, source) {
  const front = source.match(/^\uFEFF?---[ \t]*\r?\n([\s\S]*?)\r?\n(?:---|\.\.\.)[ \t]*(?:\r?\n|$)/)
  const metadata = front && /^[\w.-]+:(?:\s|$)/m.test(front[1])
  body.innerHTML = parser.render(metadata ? source.slice(front[0].length) : source)
  if (metadata) {
    const details = document.createElement('details')
    details.className = 'frontmatter'
    const summary = document.createElement('summary')
    summary.textContent = '文档属性'
    const pre = document.createElement('pre')
    pre.textContent = front[1]
    details.append(summary, pre)
    body.prepend(details)
  }
  const headings = new Map()
  for (const heading of body.querySelectorAll('h1,h2,h3,h4,h5,h6')) {
    const name = slug(heading.textContent)
    let key = name
    for (let i = 1; headings.has(key); i++) key = `${name}-${i}`
    headings.set(key, heading)
  }
  for (const anchor of body.querySelectorAll('a')) {
    const href = anchor.getAttribute('href')
    if (href.startsWith('#')) {
      anchor.onclick = (e) => {
        e.preventDefault()
        let key = href.slice(1)
        try {
          key = decodeURIComponent(key)
        } catch {}
        const heading = headings.get(key.toLowerCase()) || headings.get(slug(key))
        if (heading)
          body.scrollTop += heading.getBoundingClientRect().top - body.getBoundingClientRect().top - 12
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
        const file = body.closest('.patch').dataset.path
        const base = new URL(file.split('/').map(encodeURIComponent).join('/'), location.origin)
        let path
        try {
          path = decodeURIComponent(new URL(href, base).pathname.slice(1))
        } catch {
          continue
        }
        if ([...document.querySelectorAll('.tree-node')].some((node) => node.dataset.path === path)) {
          anchor.href = '#'
          anchor.onclick = (event) => {
            event.preventDefault()
            const node = [...document.querySelectorAll('.tree-node')].find((n) => n.dataset.path === path)
            node?.click()
          }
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
}
