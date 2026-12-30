import MarkdownIt from './markdown-it.js'

const parser = new MarkdownIt({ html: false, linkify: false })
parser.renderer.rules.image = (tokens, index) =>
  `<span class="image-alt">${parser.utils.escapeHtml(tokens[index].content || 'Image')}</span>`

const DETAILS_START = /^<details(\s[^>]*)?>\s*(.*)$/i

function insideInlineToken(state, pos, end) {
  if (state.parentType !== 'paragraph') return false
  const begin = state.bMarks[state.line]
  if (!state.src.slice(begin, pos).includes('`')) return false
  let limit = state.line
  while (limit < end && !state.isEmpty(limit)) limit++
  const paragraph = state.src.slice(begin, state.eMarks[limit - 1])
  const { inline } = state.md
  const scan = new inline.State(paragraph, state.md, state.env, [])
  while (scan.pos < pos - begin && scan.pos < scan.posMax) inline.skipToken(scan)
  return scan.pos > pos - begin
}

function detailsBlock(state, start, end, silent) {
  if ((!silent && state.level !== 0) || state.sCount[start] >= 4) return false
  const pos = state.bMarks[start] + state.tShift[start]
  if (state.src[pos] !== '<') return false
  const line = state.src.slice(pos, state.eMarks[start])
  const closing = /^<\/details\s*>\s*$/i.test(line)
  const opening = line.match(DETAILS_START)
  if (!closing && !opening) return false
  if (silent && insideInlineToken(state, pos, end)) return false

  if (closing) {
    if (!state.detailsStack?.length) return false
    if (silent) return true
    const header = state.detailsStack.pop()
    if (header.meta) {
      header.type = 'details_header'
      header.meta.endLine = start + 1
      state.push('details_close', '', 0)
    } else {
      state.push('text', '', 0).content = line
    }
    state.line = start + 1
    return true
  }

  const attrs = (opening[1] || '').trim().toLowerCase()
  const titleLine = opening[2] ? start : state.skipEmptyLines(start + 1)
  if (titleLine >= end || state.sCount[titleLine] >= 4) return false
  const title = opening[2] || state.src.slice(state.bMarks[titleLine], state.eMarks[titleLine])
  const summary = title.match(/^\s*<summary\s*>(.*)<\/summary\s*>\s*$/i)
  const supported = summary && (!attrs || attrs === 'open')
  if (!supported && (!state.detailsStack?.length || /<\/details\s*>/i.test(line))) return false
  if (silent) return true

  const header = state.push('text', '', 0)
  state.line = supported ? titleLine + 1 : start + 1
  header.content = state.src.slice(pos, state.eMarks[state.line - 1])
  if (supported) {
    header.map = [start, state.line]
    header.meta = { open: attrs === 'open', title: summary[1] }
  }
  state.detailsStack ??= []
  state.detailsStack.push(header)
  return true
}

parser.block.ruler.before('html_block', 'details', detailsBlock, { alt: ['paragraph', 'blockquote'] })
parser.renderer.rules.details_header = (tokens, index, options, env) => {
  const { meta } = tokens[index]
  const title = parser.renderInline(meta.title, env)
  return `<details${meta.open ? ' open' : ''}><summary>${title}</summary>\n`
}

parser.renderer.rules.details_close = () => '</details>\n'

parser.core.ruler.push('description_lines', ({ env, src, tokens }) => {
  if (!env.descriptionLines) return
  const lines = src.split('\n')
  for (const token of tokens) {
    if (token.hidden && token.tag === 'p') {
      token.hidden = false
      if (token.nesting === 1) token.attrSet('class', 'tight')
    }
    if (token.type !== 'paragraph_open' && token.type !== 'heading_open') continue
    const [start, end] = token.map
    token.attrSet('data-description-line', String(start + env.lineOffset + 1))
    token.attrSet('data-quote', lines.slice(start, end).join('\n'))
  }
})

const slug = (text) =>
  text
    .trim()
    .toLowerCase()
    .replace(/[^\p{L}\p{M}\p{N}_\s-]/gu, '')
    .replace(/\s/g, '-')

const collapseHyphens = (text) => text.replace(/-+/g, '-')

const ORIGIN = 'https://local.invalid'
const SVG_NS = 'http://www.w3.org/2000/svg'

const PR_URL_RE = /^https?:\/\/(?:www\.)?github\.com\/([\w.-]+\/[\w.-]+)\/pull\/([1-9]\d*)\/?(?:#.*)?$/i
const PR_REF_RE =
  /(?<url>https?:\/\/(?:www\.)?github\.com\/(?<urlRepo>[\w.-]+\/[\w.-]+)\/pull\/(?<urlNum>[1-9]\d*)\/?(?:#[A-Za-z0-9_.-]*[A-Za-z0-9_-])?)(?![/?#A-Za-z0-9_=&%-])|(?<![A-Za-z0-9_/.:-])(?<fullRepo>[A-Za-z0-9][\w.-]*\/[\w.-]+)#(?<fullNum>[1-9]\d*)(?![0-9A-Za-z_])|(?<![A-Za-z0-9_/.:-])PR[ \t]*#(?<prNum>[1-9]\d*)(?![0-9A-Za-z_])|(?<![A-Za-z0-9_/.:-])(?<shortRepo>[A-Za-z0-9][\w.-]*)#(?<shortNum>[1-9]\d*)(?![0-9A-Za-z_])|(?<![A-Za-z0-9_/.:#&-])#(?<bareNum>[1-9]\d*)(?![0-9A-Za-z_])/gi
const SKIP_PR_ANCESTOR_SELECTOR = 'a, code, pre, script, style, textarea, svg, .pr-ref-pill, .inline-thread, .composer'

const PR_STATE_ICONS = {
  open: {
    stroke: '#22a06b',
    circles: [
      [4.5, 3.5, 1.75],
      [4.5, 12.5, 1.75],
      [11.5, 12.5, 1.75],
    ],
    paths: ['M4.5 5.25v5.5', 'M9.5 3.5h.75a1.25 1.25 0 0 1 1.25 1.25v6', 'M10.5 2.25 9 3.5l1.5 1.25'],
  },
  draft: {
    stroke: '#8c959f',
    circles: [
      [4.5, 3.5, 1.75],
      [4.5, 12.5, 1.75],
      [11.5, 12.5, 1.75],
    ],
    paths: ['M4.5 5.25v5.5', 'M11.5 5.5v1.5m0 2.5v1.25'],
  },
  merged: {
    stroke: '#8250df',
    circles: [
      [4.5, 3.5, 1.75],
      [4.5, 12.5, 1.75],
      [11.5, 11.5, 1.75],
    ],
    paths: ['M4.5 5.25v5.5', 'M4.5 5.5c0 2.5 2 4.5 5.25 5.5'],
  },
  closed: {
    stroke: '#8c959f',
    circles: [
      [4.5, 3.5, 1.75],
      [4.5, 12.5, 1.75],
      [11.5, 12.5, 1.75],
    ],
    paths: ['M4.5 5.25v5.5', 'M10 2.5l3 3m0-3-3 3', 'M11.5 7.5v3.25'],
  },
}

const HUNK_HEADER_RE = /^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@/
const TABLE_SEP_RE = /^\s*\|?(?:\s*:?-+:?\s*\|)+(?:\s*:?-+:?\s*)?\|?\s*$/
const LIST_ITEM_RE = /^(\s*)([-*+]|\d+[.)])\s+(.*)$/
const TASK_PREFIX_RE = /^\[([xX ])\]\s+/
const BLOCK_BOUNDARY_RE = /^(?:#{1,6}(?:\s|$)|>|```|~~~|(\*|-|_)(?:\s*\1){2,}$)/
const CTRL_CHARS_RE = /[\u0000-\u001f\u007f]+/g
const SCHEME_OR_PROTO_REL_RE = /^(?:[a-z][a-z0-9+.-]*:|\/\/)/i
const DANGEROUS_SCHEME_RE = /^(?:javascript|vbscript|data):/i
const DIFF_MARK_SELECTOR = '.md-diff-add, .md-diff-mod, .md-diff-del'
const FOLD_STYLE_ID = 'md-preview-fold-styles'
const FOLD_PREVIEW_MAX_CHARS = 72
const FOLD_DELIMITER_LINE_RE = /^(?:---+|\.\.\.+|\*\*\*+|___+|```.*|~~~.*)$/
const TOP_BLOCK_CONTEXT = 1
const TABLE_MIN_ROWS_FOR_FOLD = 9
const TABLE_MIN_FOLD_RUN = 4
const TABLE_ROW_CONTEXT = 2
let nextFoldGroupId = 0

function lookupHeading(headings, collapsedHeadings, rawHash) {
  if (!rawHash) return null
  let key = rawHash.startsWith('#') ? rawHash.slice(1) : rawHash
  try {
    key = decodeURIComponent(key)
  } catch {}
  const lower = key.toLowerCase()
  const slugged = slug(key)
  return (
    headings.get(lower) ||
    headings.get(slugged) ||
    collapsedHeadings.get(collapseHyphens(lower)) ||
    collapsedHeadings.get(collapseHyphens(slugged)) ||
    null
  )
}

function normalizeHref(href) {
  let decoded = href
  try {
    decoded = decodeURIComponent(href)
  } catch {
    decoded = href.replace(/%[0-9a-f]{2}/gi, (match) => {
      try {
        return decodeURIComponent(match)
      } catch {
        return match
      }
    })
  }
  return decoded.replace(CTRL_CHARS_RE, '').trim()
}

function extractFrontmatter(rawSource) {
  const normalized = (typeof rawSource === 'string' ? rawSource : String(rawSource ?? '')).replace(/\r\n/g, '\n')
  const front = normalized.match(/^\uFEFF?---[ \t]*\n([\s\S]*?)\n(?:---|\.\.\.)[ \t]*(?:\n|$)/)
  const metadata = Boolean(front && /^[\w.-]+:(?:\s|$)/m.test(front[1]))
  if (!metadata) {
    return { metadata: false, frontText: '', mdSource: normalized, lineOffset: 0, normalized }
  }
  const consumed = front[0]
  const lineOffset = consumed.endsWith('\n') ? consumed.split('\n').length - 1 : consumed.split('\n').length
  return {
    metadata: true,
    frontText: front[1],
    mdSource: normalized.slice(consumed.length),
    lineOffset,
    normalized,
  }
}

function resolvePrStateKey(pr) {
  const raw = String(pr?.state || '').toUpperCase()
  const isDraft = Boolean(pr?.isDraft ?? pr?.draft)
  if (raw === 'MERGED') return 'merged'
  if (raw === 'CLOSED') return 'closed'
  if (isDraft) return 'draft'
  return 'open'
}

function createPrStateSvg(stateKey) {
  const spec = PR_STATE_ICONS[stateKey] || PR_STATE_ICONS.open
  const svg = document.createElementNS(SVG_NS, 'svg')
  svg.setAttribute('width', '13')
  svg.setAttribute('height', '13')
  svg.setAttribute('viewBox', '0 0 16 16')
  svg.setAttribute('fill', 'none')
  svg.setAttribute('stroke', spec.stroke)
  svg.setAttribute('stroke-width', '1.6')
  svg.setAttribute('stroke-linecap', 'round')
  svg.setAttribute('stroke-linejoin', 'round')
  svg.setAttribute('aria-hidden', 'true')
  for (const [cx, cy, r] of spec.circles) {
    const circle = document.createElementNS(SVG_NS, 'circle')
    circle.setAttribute('cx', String(cx))
    circle.setAttribute('cy', String(cy))
    circle.setAttribute('r', String(r))
    svg.append(circle)
  }
  for (const d of spec.paths) {
    const path = document.createElementNS(SVG_NS, 'path')
    path.setAttribute('d', d)
    svg.append(path)
  }
  return svg
}

function safeResolvePr(resolvePr, repo, num) {
  if (!Number.isInteger(num) || num <= 0) return null
  try {
    const hit = resolvePr(repo, num)
    return hit && typeof hit === 'object' ? hit : null
  } catch {
    return null
  }
}

function resolveShortRepoPr(resolvePr, shortRepo, num, currentRepo) {
  const slash = currentRepo ? currentRepo.indexOf('/') : -1
  if (slash > 0) {
    const curShort = currentRepo.slice(slash + 1)
    if (curShort.toLowerCase() === shortRepo.toLowerCase()) {
      const exact = safeResolvePr(resolvePr, currentRepo, num)
      if (exact) return { pr: exact, repo: currentRepo }
    }
  }
  const direct = safeResolvePr(resolvePr, shortRepo, num)
  if (direct) return { pr: direct, repo: direct.repo || shortRepo }
  if (slash > 0) {
    const sibling = `${currentRepo.slice(0, slash)}/${shortRepo}`
    const siblingHit = safeResolvePr(resolvePr, sibling, num)
    if (siblingHit) return { pr: siblingHit, repo: siblingHit.repo || sibling }
  }
  return null
}

function buildPrPill(pr, fallbackRepo, fallbackNum, onOpenPr) {
  const repo = String(pr.repo || fallbackRepo || '').trim()
  const num = Number(pr.number ?? fallbackNum)
  if (!repo || !Number.isInteger(num) || num <= 0) return null

  const stateKey = resolvePrStateKey(pr)
  const shortRepo = String(pr.shortRepo || repo.split('/').pop() || repo)
  const titleText = typeof pr.title === 'string' && pr.title.trim() ? pr.title.trim() : `${shortRepo}#${num}`
  const safeRepoPath = repo
    .split('/')
    .map((segment) => encodeURIComponent(segment))
    .join('/')

  const pill = document.createElement('a')
  pill.className = `pr-ref-pill is-${stateKey}`
  pill.dataset.prRepo = repo
  pill.dataset.prNum = String(num)
  pill.setAttribute('href', `/r/${safeRepoPath}/pr/${num}/`)
  pill.setAttribute('aria-label', `${shortRepo}#${num}: ${titleText}`)

  const ico = document.createElement('span')
  ico.className = 'pr-ref-ico'
  ico.setAttribute('aria-hidden', 'true')
  ico.append(createPrStateSvg(stateKey))

  const label = document.createElement('span')
  label.className = 'pr-ref-title'
  label.textContent = titleText

  pill.append(ico, label)
  pill.addEventListener('click', (event) => {
    event.stopPropagation()
    if (typeof onOpenPr !== 'function') return
    if (event.metaKey || event.ctrlKey || event.shiftKey || event.altKey || event.button !== 0) return
    event.preventDefault()
    onOpenPr(repo, num, event)
  })
  return pill
}

export function enhancePrRefs(container, options = {}) {
  const { currentRepo = '', resolvePr = null, onOpenPr = null } = options || {}
  if (!container || typeof resolvePr !== 'function') return 0

  let replaced = 0

  for (const anchor of [...container.querySelectorAll('a[href]')]) {
    if (anchor.classList.contains('pr-ref-pill')) continue
    if (anchor.closest('code, pre, script, style, svg')) continue
    const href = anchor.getAttribute('href') || ''
    const match = href.match(PR_URL_RE)
    if (!match) continue
    const repo = match[1]
    const num = Number(match[2])
    const pr = safeResolvePr(resolvePr, repo, num)
    if (!pr) continue
    const pill = buildPrPill(pr, repo, num, onOpenPr)
    if (!pill) continue
    anchor.replaceWith(pill)
    replaced++
  }

  const textNodes = []
  const walker = document.createTreeWalker(container, NodeFilter.SHOW_TEXT)
  for (let node = walker.nextNode(); node; node = walker.nextNode()) {
    const val = node.nodeValue
    if (!val || (!val.includes('#') && !val.includes('/pull/'))) continue
    const parent = node.parentElement
    if (!parent || parent.closest(SKIP_PR_ANCESTOR_SELECTOR)) continue
    textNodes.push(node)
  }

  for (const textNode of textNodes) {
    const text = textNode.nodeValue || ''
    PR_REF_RE.lastIndex = 0
    let lastIndex = 0
    let frag = null

    for (let m = PR_REF_RE.exec(text); m; m = PR_REF_RE.exec(text)) {
      const g = m.groups || {}
      let resolved = null
      let fallbackRepo = currentRepo
      let num = 0

      if (g.url) {
        fallbackRepo = g.urlRepo
        num = Number(g.urlNum)
        resolved = safeResolvePr(resolvePr, fallbackRepo, num)
      } else if (g.fullRepo) {
        fallbackRepo = g.fullRepo
        num = Number(g.fullNum)
        resolved = safeResolvePr(resolvePr, fallbackRepo, num)
      } else if (g.prNum) {
        fallbackRepo = currentRepo
        num = Number(g.prNum)
        resolved = safeResolvePr(resolvePr, fallbackRepo, num)
      } else if (g.shortRepo) {
        num = Number(g.shortNum)
        const hit = resolveShortRepoPr(resolvePr, g.shortRepo, num, currentRepo)
        if (hit) {
          resolved = hit.pr
          fallbackRepo = hit.repo
        }
      } else if (g.bareNum) {
        fallbackRepo = currentRepo
        num = Number(g.bareNum)
        resolved = safeResolvePr(resolvePr, fallbackRepo, num)
      }

      if (!resolved) continue
      const pill = buildPrPill(resolved, fallbackRepo, num, onOpenPr)
      if (!pill) continue

      if (!frag) frag = document.createDocumentFragment()
      if (m.index > lastIndex) {
        frag.append(document.createTextNode(text.slice(lastIndex, m.index)))
      }
      frag.append(pill)
      lastIndex = m.index + m[0].length
      replaced++
    }

    if (frag) {
      if (lastIndex < text.length) {
        frag.append(document.createTextNode(text.slice(lastIndex)))
      }
      textNode.replaceWith(frag)
    }
  }

  return replaced
}

let diagramFrame

function renderDiagram(source) {
  if (!diagramFrame) {
    const frame = document.createElement('iframe')
    frame.setAttribute('sandbox', 'allow-scripts')
    frame.style.cssText = 'position:fixed;visibility:hidden;left:0;top:0;width:100%;height:1px;border:none'
    const nonce = crypto.getRandomValues(new Uint32Array(4)).join('')
    frame.srcdoc = `<!doctype html>
      <meta http-equiv="Content-Security-Policy" content="default-src 'none'; script-src 'nonce-${nonce}'; style-src 'unsafe-inline'; base-uri 'none'">
      <script nonce="${nonce}" src="/mermaid.js"></script>
      <script nonce="${nonce}" src="/diagram.js"></script>`
    diagramFrame = new Promise(resolve => {
      frame.onload = () => resolve(frame.contentWindow)
      document.body.append(frame)
    })
  }
  return diagramFrame.then(renderer => new Promise(resolve => {
    const { port1, port2 } = new MessageChannel()
    port1.onmessage = ({ data }) => {
      port1.close()
      resolve(data)
    }
    renderer.postMessage(source, '*', [port2])
  }))
}

async function renderDiagrams(body) {
  for (const code of body.querySelectorAll('pre > code.language-mermaid')) {
    if (!body.isConnected) return
    const source = code.textContent
    if (!source.trim() || source.length > 50000) continue
    const svg = await renderDiagram(source)
    if (!svg || !code.isConnected) continue
    const image = new Image()
    image.className = 'diagram-image'
    image.alt = 'Mermaid diagram'
    image.src = 'data:image/svg+xml;charset=utf-8,' + encodeURIComponent(svg)
    try { await image.decode() } catch { continue }
    if (!code.isConnected) continue
    const button = document.createElement('button')
    button.type = 'button'
    button.className = 'scene-open'
    button.setAttribute('aria-haspopup', 'dialog')
    button.setAttribute('aria-label', 'Preview diagram')
    button.append(image)
    const pre = code.parentElement
    pre.classList.add('md-diagram')
    pre.replaceChildren(button)
  }
}

export function render(body, source, currentPath = '', options = {}) {
  const {
    onNavigate = null,
    canNavigate = null,
    currentRepo = '',
    resolvePr = null,
    onOpenPr = null,
  } = options || {}
  const { metadata, frontText, mdSource, lineOffset } = extractFrontmatter(source)
  body.innerHTML = parser.render(mdSource, { descriptionLines: options?.descriptionLines, lineOffset })
  if (metadata) {
    const details = document.createElement('details')
    details.className = 'frontmatter'
    const summary = document.createElement('summary')
    summary.textContent = 'Frontmatter'
    const pre = document.createElement('pre')
    pre.textContent = frontText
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
    const heading = lookupHeading(headings, collapsedHeadings, rawHash)
    if (!heading) return false
    for (let el = heading.parentElement; el && el !== body; el = el.parentElement) {
      if (el.tagName === 'DETAILS') el.open = true
    }
    heading.scrollIntoView({ behavior, block: 'start' })
    return true
  }

  const api = { scrollToHash, headings }

  const basePath = currentPath ? '/' + currentPath.split('/').map(encodeURIComponent).join('/') : '/'
  const baseUrl = new URL(basePath, ORIGIN)

  for (const anchor of body.querySelectorAll('a')) {
    const href = anchor.getAttribute('href')
    if (!href) continue
    if (href.startsWith('#')) {
      anchor.onclick = (e) => {
        e.preventDefault()
        api.scrollToHash(href)
      }
    } else if (/^https?:\/\//i.test(href)) {
      anchor.target = '_blank'
      anchor.rel = 'noreferrer noopener'
    } else {
      anchor.removeAttribute('href')
      const normalizedHref = normalizeHref(href)
      if (DANGEROUS_SCHEME_RE.test(normalizedHref)) continue
      anchor.title = normalizedHref
      if (!SCHEME_OR_PROTO_REL_RE.test(normalizedHref)) {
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
    const match = first?.nodeValue?.match(TASK_PREFIX_RE)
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

  if (typeof resolvePr === 'function') {
    enhancePrRefs(body, { currentRepo, resolvePr, onOpenPr })
  }

  renderDiagrams(body)
  return api
}

function parseUnifiedPatch(patch) {
  const lines = patch.replace(/\r\n/g, '\n').split('\n')
  const hunks = []
  let current = null

  for (const line of lines) {
    const header = line.match(HUNK_HEADER_RE)
    if (header) {
      const oldStart = Number(header[1])
      const oldLeft = header[2] === undefined ? 1 : Number(header[2])
      const newStart = Number(header[3])
      const newLeft = header[4] === undefined ? 1 : Number(header[4])
      current = {
        hasHeader: true,
        oldStart,
        oldCount: oldLeft,
        oldLeft,
        newLeft,
        newLine: newLeft === 0 ? newStart + 1 : newStart,
        entries: [],
      }
      hunks.push(current)
      continue
    }
    if (!current) continue
    if (line.startsWith('\\')) continue
    if (line.startsWith('diff --git ')) {
      current = null
      continue
    }
    if (current.oldLeft <= 0 && current.newLeft <= 0) continue

    const prefix = line[0]
    if (prefix === '+' && current.newLeft > 0) {
      current.entries.push({ type: 'add', text: line.slice(1), newLine: current.newLine })
      current.newLine++
      current.newLeft--
    } else if (prefix === '-' && current.oldLeft > 0) {
      current.entries.push({ type: 'del', text: line.slice(1), newLine: current.newLine })
      current.oldLeft--
    } else if ((prefix === ' ' || line === '') && current.oldLeft > 0 && current.newLeft > 0) {
      current.entries.push({
        type: 'ctx',
        text: prefix === ' ' ? line.slice(1) : '',
        newLine: current.newLine,
      })
      current.newLine++
      current.oldLeft--
      current.newLeft--
    }
  }

  if (hunks.length) return hunks

  const fallback = { hasHeader: false, entries: [] }
  let newLine = 1
  for (const line of lines) {
    if (/^(?:diff --git |index |--- |\+\+\+ |\\)/.test(line)) continue
    if (line.startsWith('+')) {
      fallback.entries.push({ type: 'add', text: line.slice(1), newLine })
      newLine++
    } else if (line.startsWith('-')) {
      fallback.entries.push({ type: 'del', text: line.slice(1), newLine })
    } else if (line.startsWith(' ')) {
      fallback.entries.push({ type: 'ctx', text: line.slice(1), newLine })
      newLine++
    }
  }
  return fallback.entries.length ? [fallback] : []
}

function lineMatches(a, b) {
  return a === b || a.trim() === b.trim()
}

function alignHunkOffset(hunk, sourceLines) {
  const newEntries = hunk.entries.filter((e) => e.type !== 'del' && e.text.trim() !== '')
  if (!newEntries.length) return { delta: 0, aligned: hunk.hasHeader }

  const scoreDelta = (delta) => {
    let exact = 0
    let trimmed = 0
    for (const entry of newEntries) {
      const idx = entry.newLine + delta - 1
      if (idx < 0 || idx >= sourceLines.length) continue
      if (sourceLines[idx] === entry.text) {
        exact++
        trimmed++
      } else if (sourceLines[idx].trim() === entry.text.trim()) {
        trimmed++
      }
    }
    return { exact, trimmed }
  }

  if (hunk.hasHeader) {
    const base = scoreDelta(0)
    if (base.trimmed === newEntries.length || base.trimmed / newEntries.length >= 0.6) {
      return { delta: 0, aligned: true }
    }
  }

  const candidateDeltas = new Set()
  const anchors = newEntries.slice(0, 6)
  for (const anchor of anchors) {
    const needle = anchor.text.trim()
    for (let i = 0; i < sourceLines.length; i++) {
      if (sourceLines[i].trim() === needle) {
        candidateDeltas.add(i + 1 - anchor.newLine)
      }
    }
  }

  let bestDelta = 0
  let bestScore = -1
  let bestExact = -1
  for (const delta of candidateDeltas) {
    const { exact, trimmed } = scoreDelta(delta)
    if (trimmed > bestScore || (trimmed === bestScore && exact > bestExact)) {
      bestScore = trimmed
      bestExact = exact
      bestDelta = delta
    }
  }

  if (bestScore > 0 && bestScore / newEntries.length >= 0.5) {
    return { delta: bestDelta, aligned: true }
  }
  return { delta: 0, aligned: false }
}

function extractPatchChanges(patch, sourceLines) {
  const hunks = parseUnifiedPatch(patch)
  const addedLines = new Set()
  const deletionGroups = []

  for (const hunk of hunks) {
    const { delta, aligned } = alignHunkOffset(hunk, sourceLines)
    const entries = hunk.entries
    let i = 0

    while (i < entries.length) {
      const entry = entries[i]
      if (entry.type === 'add') {
        const ln = entry.newLine + delta
        if (aligned && ln >= 1 && ln <= sourceLines.length) {
          addedLines.add(ln)
        } else if (entry.text.trim()) {
          const hit = sourceLines.findIndex((s) => lineMatches(s, entry.text))
          if (hit >= 0) addedLines.add(hit + 1)
        }
        i++
        continue
      }

      if (entry.type === 'del') {
        const startIdx = i
        const lines = []
        while (i < entries.length && entries[i].type === 'del') {
          lines.push(entries[i].text)
          i++
        }
        const atNewLine = entries[startIdx].newLine + delta
        deletionGroups.push({ lines, atNewLine, aligned })
        continue
      }

      i++
    }
  }

  const isNewFile =
    /^(?:new file mode\b|--- \/dev\/null(?:\s|$))/m.test(patch) ||
    (hunks.length > 0 && hunks.every((h) => h.hasHeader && h.oldStart === 0 && h.oldCount === 0))

  return { addedLines, deletionGroups, isNewFile }
}

function hasUnescapedPipeOutsideCodeSpans(text) {
  let i = 0
  while (i < text.length) {
    const ch = text[i]
    if (ch === '\\' && i + 1 < text.length) {
      i += 2
      continue
    }
    if (ch === '`') {
      let run = 1
      while (i + run < text.length && text[i + run] === '`') run++
      let j = i + run
      let closedAt = -1
      while (j < text.length) {
        if (text[j] === '`') {
          let closeRun = 1
          while (j + closeRun < text.length && text[j + closeRun] === '`') closeRun++
          if (closeRun === run) {
            closedAt = j + closeRun
            break
          }
          j += closeRun
          continue
        }
        j++
      }
      if (closedAt !== -1) {
        i = closedAt
        continue
      }
      i += run
      continue
    }
    if (ch === '|') return true
    i++
  }
  return false
}

function parseMarkdownTableRow(line) {
  const trimmed = line.trim()
  if (!trimmed || !trimmed.includes('|') || TABLE_SEP_RE.test(trimmed)) return null
  if (!hasUnescapedPipeOutsideCodeSpans(trimmed)) return null

  const rawCells = []
  let buf = ''
  let backslashes = 0

  for (let i = 0; i < trimmed.length; i++) {
    const ch = trimmed[i]
    if (ch === '\\') {
      backslashes++
      buf += '\\'
      continue
    }
    if (ch === '|') {
      if (backslashes % 2 === 1) {
        buf = buf.slice(0, -1) + '|'
      } else {
        rawCells.push(buf)
        buf = ''
      }
      backslashes = 0
      continue
    }
    backslashes = 0
    buf += ch
  }
  rawCells.push(buf)

  const hasLeadingPipe = rawCells.length >= 2 && rawCells[0] === ''
  if (hasLeadingPipe) rawCells.shift()
  const hasTrailingPipe = rawCells.length >= 2 && rawCells[rawCells.length - 1] === ''
  if (hasTrailingPipe) rawCells.pop()

  const cells = rawCells.map((cell) => cell.trim())
  if (cells.length >= 2) return cells
  if (cells.length === 1 && hasLeadingPipe && hasTrailingPipe) return cells
  return null
}

function leadingIndent(line) {
  let width = 0
  for (const ch of line || '') {
    if (ch === ' ') width++
    else if (ch === '\t') width += 2
    else break
  }
  return width
}

function parseMarkdownListItem(line) {
  const match = line.match(LIST_ITEM_RE)
  if (!match) return null
  const indent = leadingIndent(match[1])
  const listType = /^\d/.test(match[2]) ? 'ol' : 'ul'
  const body = match[3]
  const task = body.match(TASK_PREFIX_RE)
  if (task) {
    return { text: body.slice(task[0].length), taskChecked: task[1] !== ' ', indent, listType }
  }
  return { text: body, taskChecked: null, indent, listType }
}

function renderSafeInline(text) {
  const host = document.createElement('span')
  host.innerHTML = parser.renderInline(text)
  for (const anchor of host.querySelectorAll('a')) {
    anchor.removeAttribute('href')
  }
  const frag = document.createDocumentFragment()
  while (host.firstChild) frag.append(host.firstChild)
  return frag
}

function buildDeletedTableRow(cells, colCount, cellTag = 'td') {
  const tr = document.createElement('tr')
  tr.className = 'md-diff-del'
  const count = Math.max(colCount, 1)
  for (let i = 0; i < count; i++) {
    const cell = document.createElement(cellTag)
    let cellText = ''
    if (i < count - 1) {
      cellText = cells[i] ?? ''
    } else if (cells.length > count) {
      cellText = cells.slice(i).join(' | ')
    } else {
      cellText = cells[i] ?? ''
    }
    cell.append(renderSafeInline(cellText))
    tr.append(cell)
  }
  return tr
}

function buildDeletedListItem(item) {
  const li = document.createElement('li')
  li.className = 'md-diff-del'
  if (item.taskChecked !== null) {
    li.classList.add('task')
    const input = document.createElement('input')
    input.type = 'checkbox'
    input.disabled = true
    input.checked = item.taskChecked
    li.append(input)
  }
  li.append(renderSafeInline(item.text))
  return li
}

function toLineRange(map, lineOffset) {
  const startLine = map[0] + 1 + lineOffset
  const endLine = Math.max(startLine, map[1] + lineOffset)
  return { startLine, endLine }
}

function collectBlockMappings(body, mdSource, lineOffset, sourceLines) {
  const tokens = parser.parse(mdSource, {})
  const tokenBuckets = {
    details: [],
    table: [],
    tr: [],
    list: [],
    li: [],
    blockquote: [],
    p: [],
    pre: [],
    heading: [],
    hr: [],
  }

  for (const token of tokens) {
    if (!token.map) continue
    if (token.type === 'details_header') tokenBuckets.details.push(token)
    else if (token.type === 'table_open') tokenBuckets.table.push(token)
    else if (token.type === 'tr_open') tokenBuckets.tr.push(token)
    else if (token.type === 'bullet_list_open' || token.type === 'ordered_list_open') tokenBuckets.list.push(token)
    else if (token.type === 'list_item_open') tokenBuckets.li.push(token)
    else if (token.type === 'blockquote_open') tokenBuckets.blockquote.push(token)
    else if (token.type === 'paragraph_open' && !token.hidden) tokenBuckets.p.push(token)
    else if (token.type === 'fence' || token.type === 'code_block') tokenBuckets.pre.push(token)
    else if (token.type === 'heading_open') tokenBuckets.heading.push(token)
    else if (token.type === 'hr') tokenBuckets.hr.push(token)
  }

  const pair = (tks, els) => {
    const out = []
    const len = Math.min(tks.length, els.length)
    for (let i = 0; i < len; i++) {
      const { startLine, endLine } = toLineRange(tks[i].map, lineOffset)
      out.push({ el: els[i], startLine, endLine })
    }
    return out
  }

  const notFrontmatter = (el) => !el.closest('.frontmatter')
  const summaries = pair(tokenBuckets.details, [...body.querySelectorAll('details > summary')].filter(notFrontmatter))
  const details = summaries.map(({ el, startLine }, i) => ({
    el: el.parentElement,
    startLine,
    endLine: tokenBuckets.details[i].meta.endLine + lineOffset,
  }))
  const tables = pair(tokenBuckets.table, [...body.querySelectorAll('table')].filter(notFrontmatter))
  const rows = pair(tokenBuckets.tr, [...body.querySelectorAll('tr')].filter(notFrontmatter))
  const lists = pair(tokenBuckets.list, [...body.querySelectorAll('ul, ol')].filter(notFrontmatter))
  const listItems = pair(tokenBuckets.li, [...body.querySelectorAll('li')].filter(notFrontmatter))
  const blockquotes = pair(tokenBuckets.blockquote, [...body.querySelectorAll('blockquote')].filter(notFrontmatter))
  const paragraphs = pair(tokenBuckets.p, [...body.querySelectorAll('p')].filter(notFrontmatter))
  const codeBlocks = pair(tokenBuckets.pre, [...body.querySelectorAll('pre')].filter(notFrontmatter))
  const headings = pair(tokenBuckets.heading, [...body.querySelectorAll('h1,h2,h3,h4,h5,h6')].filter(notFrontmatter))
  const hrs = pair(tokenBuckets.hr, [...body.querySelectorAll('hr')].filter(notFrontmatter))

  const rowMap = new Map(rows.map((r) => [r.el, r]))
  for (const table of tables) {
    table.rows = [...table.el.querySelectorAll('tr')]
      .map((tr) => rowMap.get(tr))
      .filter(Boolean)
    const firstRow = table.el.querySelector('tr')
    table.colCount = firstRow ? firstRow.children.length : 1
  }

  const itemMap = new Map(listItems.map((item) => [item.el, item]))
  for (const list of lists) {
    while (list.endLine > list.startLine && (sourceLines[list.endLine - 1] ?? '').trim() === '') {
      list.endLine--
    }
    list.indent = leadingIndent(sourceLines[list.startLine - 1] || '')
    list.listType = list.el.tagName === 'OL' ? 'ol' : 'ul'
    list.items = [...list.el.children]
      .filter((child) => child.tagName === 'LI')
      .map((li) => itemMap.get(li))
      .filter(Boolean)
  }

  return { details, summaries, tables, rows, lists, listItems, blockquotes, paragraphs, codeBlocks, headings, hrs }
}

function isParagraphContinuationLine(line) {
  const trimmed = (line || '').trim()
  if (!trimmed) return false
  if (BLOCK_BOUNDARY_RE.test(trimmed)) return false
  if (LIST_ITEM_RE.test(line)) return false
  if (TABLE_SEP_RE.test(trimmed) || parseMarkdownTableRow(line)) return false
  return true
}

function matchesBoundaryDeletionLine(line, boundaryKind, edge) {
  if (!(line || '').trim()) return false
  if (boundaryKind === 'blockquote') {
    if (edge === 'head') return /^\s*>/.test(line)
    return /^\s*>/.test(line) || isParagraphContinuationLine(line)
  }
  if (boundaryKind === 'paragraph') {
    return isParagraphContinuationLine(line)
  }
  return false
}

function classifyBlockRange(
  startLine,
  endLine,
  sourceLines,
  addedLines,
  deletionGroups,
  boundaryKind = null,
) {
  const substantive = []
  for (let ln = startLine; ln <= endLine; ln++) {
    const raw = sourceLines[ln - 1]
    if (raw !== undefined && raw.trim() !== '') substantive.push(ln)
  }
  const linesToCheck = substantive.length ? substantive : [startLine]
  let addedCount = 0
  for (const ln of linesToCheck) {
    if (addedLines.has(ln)) addedCount++
  }

  const minLine = linesToCheck[0]
  const maxLine = linesToCheck[linesToCheck.length - 1]
  const hasInteriorDeletion = deletionGroups.some(
    (g) => g.aligned && g.atNewLine > minLine && g.atNewLine <= maxLine,
  )
  const hasBoundaryDeletion =
    Boolean(boundaryKind) &&
    deletionGroups.some((g) => {
      if (!g.aligned || !g.lines.length) return false
      if (boundaryKind === 'summary') {
        if (!addedLines.has(minLine) || g.atNewLine !== minLine) return false
        return g.lines.some((line) => DETAILS_START.test(line.trimStart()))
      }
      if (g.atNewLine === minLine) {
        return matchesBoundaryDeletionLine(g.lines[g.lines.length - 1], boundaryKind, 'head')
      }
      if (g.atNewLine === maxLine + 1) {
        return matchesBoundaryDeletionLine(g.lines[0], boundaryKind, 'tail')
      }
      return false
    })

  if (addedCount === 0) {
    return hasInteriorDeletion || hasBoundaryDeletion ? 'md-diff-mod' : null
  }
  if (addedCount === linesToCheck.length && !hasInteriorDeletion && !hasBoundaryDeletion) {
    return 'md-diff-add'
  }
  return 'md-diff-mod'
}

function annotateRenderedBlocks(mappings, sourceLines, addedLines, deletionGroups) {
  const fullyAddedContainers = new Set()
  const markedContainers = new Set()
  const listRangeMap = new Map(mappings.lists.map((l) => [l.el, l]))

  const hasMarkedAncestor = (el, set) => {
    let ancestor = el.parentElement
    while (ancestor) {
      if (set.has(ancestor)) return true
      ancestor = ancestor.parentElement
    }
    return false
  }

  const apply = (
    items,
    { markContainer = false, skipAncestorSet = null, ownRange = null, boundaryKind = null } = {},
  ) => {
    for (const item of items) {
      if (skipAncestorSet && hasMarkedAncestor(item.el, skipAncestorSet)) continue
      const [startLine, endLine] = ownRange ? ownRange(item) : [item.startLine, item.endLine]
      const cls = classifyBlockRange(
        startLine,
        endLine,
        sourceLines,
        addedLines,
        deletionGroups,
        boundaryKind,
      )
      if (!cls) continue
      item.el.classList.add(cls)
      if (markContainer) {
        markedContainers.add(item.el)
        if (cls === 'md-diff-add') {
          const fullCls =
            ownRange
              ? classifyBlockRange(item.startLine, item.endLine, sourceLines, addedLines, deletionGroups)
              : cls
          if (fullCls === 'md-diff-add') fullyAddedContainers.add(item.el)
        }
      }
    }
  }

  const listItemOwnRange = (item) => {
    let end = item.endLine
    for (const child of item.el.children) {
      if (child.tagName === 'UL' || child.tagName === 'OL') {
        const sub = listRangeMap.get(child)
        if (sub && sub.startLine > item.startLine) {
          end = Math.min(end, sub.startLine - 1)
        }
      }
    }
    return [item.startLine, Math.max(item.startLine, end)]
  }

  apply(mappings.summaries, { boundaryKind: 'summary' })
  apply(mappings.rows)
  apply(mappings.blockquotes, { markContainer: true, boundaryKind: 'blockquote' })
  apply(mappings.listItems, {
    markContainer: true,
    skipAncestorSet: fullyAddedContainers,
    ownRange: listItemOwnRange,
  })
  apply(mappings.paragraphs, { skipAncestorSet: markedContainers, boundaryKind: 'paragraph' })
  apply(mappings.codeBlocks, { skipAncestorSet: markedContainers })
  apply(mappings.headings, { skipAncestorSet: fullyAddedContainers })
  apply(mappings.hrs, { skipAncestorSet: markedContainers })
}

function insertDeletedTableRowsAndListItems(deletionGroups, tables, lists, addedLines) {
  for (const group of deletionGroups) {
    if (!group.aligned) continue

    const targetTable = tables.find(
      (t) => group.atNewLine >= t.startLine && group.atNewLine <= t.endLine + 1,
    )
    if (targetTable) {
      if (group.atNewLine === targetTable.startLine) {
        if (addedLines.has(targetTable.startLine)) {
          const sepIdx = group.lines.findIndex((line) => TABLE_SEP_RE.test(line.trim()))
          const rawHeadLines = sepIdx >= 0 ? group.lines.slice(0, sepIdx) : group.lines
          let lastBlankIdx = -1
          for (let i = rawHeadLines.length - 1; i >= 0; i--) {
            if (rawHeadLines[i].trim() === '') {
              lastBlankIdx = i
              break
            }
          }
          const headLines = lastBlankIdx >= 0 ? rawHeadLines.slice(lastBlankIdx + 1) : rawHeadLines
          const bodyLines = sepIdx >= 0 ? group.lines.slice(sepIdx + 1) : []
          const deletedHeadRows = headLines.map(parseMarkdownTableRow).filter(Boolean)
          const deletedBodyRows = bodyLines.map(parseMarkdownTableRow).filter(Boolean)
          if (deletedHeadRows.length || deletedBodyRows.length) {
            if (deletedHeadRows.length) {
              let thead = targetTable.el.querySelector('thead')
              if (!thead) {
                thead = document.createElement('thead')
                targetTable.el.prepend(thead)
              }
              const firstHeadRow = thead.querySelector('tr')
              for (const cells of deletedHeadRows) {
                const tr = buildDeletedTableRow(cells, targetTable.colCount, 'th')
                if (firstHeadRow) firstHeadRow.before(tr)
                else thead.append(tr)
              }
            }
            if (deletedBodyRows.length) {
              let tbody = targetTable.el.querySelector('tbody')
              if (!tbody) {
                tbody = document.createElement('tbody')
                targetTable.el.append(tbody)
              }
              const firstBodyRow = targetTable.rows.find((r) => r.el.parentElement === tbody)
              for (const cells of deletedBodyRows) {
                const tr = buildDeletedTableRow(cells, targetTable.colCount, 'td')
                if (firstBodyRow) firstBodyRow.el.before(tr)
                else tbody.append(tr)
              }
            }
            continue
          }
        }
      } else {
        let deletedRows
        if (group.atNewLine === targetTable.endLine + 1) {
          deletedRows = []
          for (const line of group.lines) {
            const cells = parseMarkdownTableRow(line)
            if (!cells) break
            deletedRows.push(cells)
          }
        } else {
          deletedRows = group.lines.map(parseMarkdownTableRow).filter(Boolean)
        }
        if (deletedRows.length) {
          let tbody = targetTable.el.querySelector('tbody')
          if (!tbody) {
            tbody = document.createElement('tbody')
            targetTable.el.append(tbody)
          }
          const bodyRows = targetTable.rows.filter((r) => r.el.parentElement === tbody)
          const refRow = bodyRows.find((r) => r.startLine >= group.atNewLine)
          for (const cells of deletedRows) {
            const tr = buildDeletedTableRow(cells, targetTable.colCount, 'td')
            if (refRow) refRow.el.before(tr)
            else tbody.append(tr)
          }
          continue
        }
      }
    }

    const matchingLists = lists.filter(
      (l) => group.atNewLine >= l.startLine && group.atNewLine <= l.endLine + 1,
    )
    if (matchingLists.length) {
      const deletedItems = group.lines.map(parseMarkdownListItem).filter(Boolean)
      for (const item of deletedItems) {
        const eligible = matchingLists.filter(
          (l) => group.atNewLine <= l.endLine || l.listType === item.listType,
        )
        if (!eligible.length) continue
        const targetList = [...eligible].sort((a, b) => {
          const diff = Math.abs(a.indent - item.indent) - Math.abs(b.indent - item.indent)
          if (diff !== 0) return diff
          const aType = a.listType === item.listType ? 0 : 1
          const bType = b.listType === item.listType ? 0 : 1
          if (aType !== bType) return aType - bType
          const aInside = group.atNewLine <= a.endLine ? 0 : 1
          const bInside = group.atNewLine <= b.endLine ? 0 : 1
          if (aInside !== bInside) return aInside - bInside
          return a.endLine - a.startLine - (b.endLine - b.startLine)
        })[0]
        const refItem = targetList.items.find((existing) => existing.startLine >= group.atNewLine)
        const li = buildDeletedListItem(item)
        if (refItem) refItem.el.before(li)
        else targetList.el.append(li)
      }
    }
  }
}

function ensurePreviewFoldStyles(body) {
  const doc = body?.ownerDocument || document
  const rootNode = typeof body?.getRootNode === 'function' ? body.getRootNode() : doc
  const styleHost =
    rootNode && rootNode !== doc && typeof rootNode.appendChild === 'function'
      ? rootNode
      : doc.head || doc.documentElement
  if (!styleHost) return
  if (typeof rootNode?.getElementById === 'function' && rootNode.getElementById(FOLD_STYLE_ID)) return
  if (typeof styleHost.querySelector === 'function' && styleHost.querySelector(`#${FOLD_STYLE_ID}`)) return

  const style = doc.createElement('style')
  style.id = FOLD_STYLE_ID
  style.textContent = `
[data-md-fold-group][hidden] { display: none !important; }
.md-preview-fold {
  display: flex;
  align-items: center;
  gap: 10px;
  width: 100%;
  max-width: 100%;
  margin: 14px 0;
  padding: 4px 0;
  border: 0;
  background: transparent;
  color: var(--sub, #626a75);
  font: 500 12px/1.3 var(--sans, -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif);
  text-align: left;
  cursor: pointer;
  box-sizing: border-box;
}
.md-preview-fold:first-child { margin-top: 0; }
.md-preview-fold:last-child { margin-bottom: 0; }
.md-preview-fold:focus-visible { outline: none; }
.md-preview-fold-ctx {
  font: 400 11.5px/1.3 var(--mono, ui-monospace, SFMono-Regular, Menlo, Consolas, monospace);
  color: var(--faint, #8c959f);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  max-width: 40%;
  min-width: 0;
  flex: 0 1 auto;
}
.md-preview-fold-rule {
  flex: 1 1 12px;
  height: 1px;
  min-width: 12px;
  background: var(--hairline, #e5e7eb);
  transition: background 0.12s ease;
}
.md-preview-fold-pill {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  height: 24px;
  padding: 0 11px;
  border-radius: 999px;
  background: var(--subtle, #f2f3f6);
  color: var(--sub, #626a75);
  font-size: 12px;
  font-weight: 500;
  white-space: nowrap;
  flex-shrink: 0;
  transition: background 0.12s ease, color 0.12s ease, box-shadow 0.12s ease;
}
.md-preview-fold:hover .md-preview-fold-pill,
.md-preview-fold:focus-visible .md-preview-fold-pill,
.md-preview-fold-row:hover .md-preview-fold-pill,
.md-preview-fold-row-btn:focus-visible .md-preview-fold-pill {
  background: #e5e8ee;
  color: var(--ink-strong, #111827);
}
.md-preview-fold:focus-visible .md-preview-fold-pill,
.md-preview-fold-row-btn:focus-visible .md-preview-fold-pill {
  box-shadow: 0 0 0 2px var(--accent-soft, #eef0ff);
}
.md-preview-fold:hover .md-preview-fold-rule,
.md-preview-fold-row:hover .md-preview-fold-rule {
  background: var(--border, #d1d5db);
}
tr.md-preview-fold-row {
  background: var(--hover, #f8f9fb);
  cursor: pointer;
}
tr.md-preview-fold-row > td {
  padding: 4px 10px;
  text-align: center;
  vertical-align: middle;
  background: transparent;
}
.md-preview-fold-row-btn {
  display: flex;
  align-items: center;
  justify-content: center;
  gap: 10px;
  width: 100%;
  margin: 0;
  padding: 2px 0;
  border: 0;
  background: transparent;
  color: var(--sub, #626a75);
  font: 500 12px/1.3 var(--sans, -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif);
  cursor: pointer;
}
.md-preview-fold-row-btn:focus-visible { outline: none; }
`
  styleHost.appendChild(style)
}

function hasDiffMarker(el) {
  return Boolean(el && (el.matches(DIFF_MARK_SELECTOR) || el.querySelector(DIFF_MARK_SELECTOR)))
}

function buildTopBlockRanges(body, mappings, frontEl, lineOffset) {
  const ranges = new Map()
  if (frontEl && lineOffset > 0 && frontEl.parentElement === body) {
    ranges.set(frontEl, { startLine: 1, endLine: lineOffset })
  }
  const register = (items, resolveHost = (el) => el) => {
    for (const item of items) {
      const host = resolveHost(item.el)
      if (host && host.parentElement === body && !ranges.has(host)) {
        ranges.set(host, { startLine: item.startLine, endLine: item.endLine })
      }
    }
  }
  register(mappings.tables, (el) => el.closest('.table-wrap') || el)
  register(mappings.details)
  register(mappings.lists)
  register(mappings.blockquotes)
  register(mappings.paragraphs)
  register(mappings.codeBlocks)
  register(mappings.headings)
  register(mappings.hrs)
  return ranges
}

function computeHiddenRunMetrics(hiddenEls, topBlockRanges, sourceLines) {
  let startLine = Infinity
  let endLine = -Infinity
  for (const el of hiddenEls) {
    const range = topBlockRanges.get(el)
    if (!range) continue
    if (range.startLine < startLine) startLine = range.startLine
    if (range.endLine > endLine) endLine = range.endLine
  }

  let lineCount = 0
  if (Number.isFinite(startLine) && Number.isFinite(endLine) && endLine >= startLine) {
    lineCount = endLine - startLine + 1
  } else {
    for (const el of hiddenEls) {
      const lines = (el.textContent || '').split('\n').filter((line) => line.trim() !== '')
      lineCount += Math.max(1, lines.length)
    }
  }
  lineCount = Math.max(1, lineCount)

  let previewText = ''
  if (Number.isFinite(startLine) && Number.isFinite(endLine)) {
    const hi = Math.min(endLine, sourceLines.length)
    for (let ln = Math.max(1, startLine); ln <= hi; ln++) {
      const candidate = (sourceLines[ln - 1] || '').trim()
      if (!candidate) continue
      if (FOLD_DELIMITER_LINE_RE.test(candidate) || TABLE_SEP_RE.test(candidate)) continue
      previewText = candidate.replace(/\s+/g, ' ')
      break
    }
  }
  if (!previewText) {
    for (const el of hiddenEls) {
      const text = (el.textContent || '').replace(/\s+/g, ' ').trim()
      if (text) {
        previewText = text
        break
      }
    }
  }
  if (previewText.length > FOLD_PREVIEW_MAX_CHARS) {
    previewText = `${previewText.slice(0, FOLD_PREVIEW_MAX_CHARS - 1).trimEnd()}…`
  }

  return { lineCount, previewText }
}

function computeTableColSpan(tableEl, fallbackCount = 1) {
  let maxCols = Math.max(1, fallbackCount || 1)
  for (const tr of tableEl.querySelectorAll('tr')) {
    let span = 0
    for (const cell of tr.children) {
      if (cell.tagName === 'TD' || cell.tagName === 'TH') {
        span += Math.max(1, Number(cell.colSpan) || 1)
      }
    }
    if (span > maxCols) maxCols = span
  }
  return maxCols
}

function createBlockFoldButton(groupId, lineCount, previewText, onExpand) {
  const unit = lineCount === 1 ? 'line' : 'lines'
  const label = `↕ ${lineCount} unchanged ${unit}`
  const btn = document.createElement('button')
  btn.type = 'button'
  btn.className = 'md-preview-fold'
  btn.dataset.mdFoldTarget = groupId
  btn.title = `Expand ${lineCount} unchanged ${unit}`
  btn.setAttribute('aria-label', `Expand ${lineCount} unchanged ${unit}`)

  if (previewText) {
    const ctx = document.createElement('span')
    ctx.className = 'md-preview-fold-ctx'
    ctx.textContent = previewText
    btn.append(ctx)
  }

  const leftRule = document.createElement('span')
  leftRule.className = 'md-preview-fold-rule'
  leftRule.setAttribute('aria-hidden', 'true')

  const pill = document.createElement('span')
  pill.className = 'md-preview-fold-pill'
  pill.textContent = label

  const rightRule = document.createElement('span')
  rightRule.className = 'md-preview-fold-rule'
  rightRule.setAttribute('aria-hidden', 'true')

  btn.append(leftRule, pill, rightRule)
  btn.addEventListener('click', () => onExpand(groupId))
  return btn
}

function createTableFoldRow(groupId, rowCount, colSpan, onExpand) {
  const unit = rowCount === 1 ? 'row' : 'rows'
  const label = `↕ ${rowCount} unchanged ${unit}`
  const tr = document.createElement('tr')
  tr.className = 'md-preview-fold-row'
  tr.dataset.mdFoldTarget = groupId

  const td = document.createElement('td')
  td.colSpan = colSpan

  const btn = document.createElement('button')
  btn.type = 'button'
  btn.className = 'md-preview-fold-row-btn'
  btn.title = `Expand ${rowCount} unchanged ${unit}`
  btn.setAttribute('aria-label', `Expand ${rowCount} unchanged ${unit}`)

  const leftRule = document.createElement('span')
  leftRule.className = 'md-preview-fold-rule'
  leftRule.setAttribute('aria-hidden', 'true')

  const pill = document.createElement('span')
  pill.className = 'md-preview-fold-pill'
  pill.textContent = label

  const rightRule = document.createElement('span')
  rightRule.className = 'md-preview-fold-rule'
  rightRule.setAttribute('aria-hidden', 'true')

  btn.append(leftRule, pill, rightRule)
  td.append(btn)
  tr.append(td)

  tr.addEventListener('click', () => onExpand(groupId))
  return tr
}

function foldUnchangedPreviewRegions(body, mappings, topBlockRanges, sourceLines, api) {
  const blocks = [...body.children]
  if (!blocks.length) return

  const changedBlocks = blocks.map((el) => hasDiffMarker(el))
  if (!changedBlocks.some(Boolean)) return

  const foldGroups = new Map()
  const expandFoldGroup = (groupId) => {
    const group = foldGroups.get(groupId)
    if (!group) return false
    foldGroups.delete(groupId)
    for (const el of group.elements) {
      el.hidden = false
      delete el.dataset.mdFoldGroup
    }
    group.separator.remove()
    return true
  }

  const keepBlock = new Array(blocks.length).fill(false)
  for (let i = 0; i < blocks.length; i++) {
    if (!changedBlocks[i]) continue
    const lo = Math.max(0, i - TOP_BLOCK_CONTEXT)
    const hi = Math.min(blocks.length - 1, i + TOP_BLOCK_CONTEXT)
    for (let j = lo; j <= hi; j++) keepBlock[j] = true
  }

  let idx = 0
  while (idx < blocks.length) {
    if (keepBlock[idx]) {
      idx++
      continue
    }
    const runStart = idx
    while (idx < blocks.length && !keepBlock[idx]) idx++
    const hiddenEls = blocks.slice(runStart, idx)
    const { lineCount, previewText } = computeHiddenRunMetrics(hiddenEls, topBlockRanges, sourceLines)
    const groupId = `md-fold-${++nextFoldGroupId}`
    for (const el of hiddenEls) {
      el.hidden = true
      el.dataset.mdFoldGroup = groupId
    }
    const btn = createBlockFoldButton(groupId, lineCount, previewText, expandFoldGroup)
    hiddenEls[0].before(btn)
    foldGroups.set(groupId, { elements: hiddenEls, separator: btn })
  }

  for (const table of mappings.tables) {
    const tbody = table.el.querySelector('tbody')
    if (!tbody) continue
    const trs = [...tbody.children].filter((el) => el.tagName === 'TR')
    if (trs.length < TABLE_MIN_ROWS_FOR_FOLD) continue

    const changedRows = trs.map((tr) => hasDiffMarker(tr))
    if (!changedRows.some(Boolean)) continue

    const keepRow = new Array(trs.length).fill(false)
    for (let i = 0; i < trs.length; i++) {
      if (!changedRows[i]) continue
      const lo = Math.max(0, i - TABLE_ROW_CONTEXT)
      const hi = Math.min(trs.length - 1, i + TABLE_ROW_CONTEXT)
      for (let j = lo; j <= hi; j++) keepRow[j] = true
    }

    const colSpan = computeTableColSpan(table.el, table.colCount)
    let r = 0
    while (r < trs.length) {
      if (keepRow[r]) {
        r++
        continue
      }
      const runStart = r
      while (r < trs.length && !keepRow[r]) r++
      const runLen = r - runStart
      if (runLen < TABLE_MIN_FOLD_RUN) continue

      const hiddenRows = trs.slice(runStart, r)
      const groupId = `md-fold-${++nextFoldGroupId}`
      for (const tr of hiddenRows) {
        tr.hidden = true
        tr.dataset.mdFoldGroup = groupId
      }
      const foldTr = createTableFoldRow(groupId, runLen, colSpan, expandFoldGroup)
      hiddenRows[0].before(foldTr)
      foldGroups.set(groupId, { elements: hiddenRows, separator: foldTr })
    }
  }

  if (!foldGroups.size) return

  ensurePreviewFoldStyles(body)

  const collapsedHeadings = new Map()
  for (const [key, heading] of api.headings.entries()) {
    const collapsed = collapseHyphens(key)
    if (!collapsedHeadings.has(collapsed)) collapsedHeadings.set(collapsed, heading)
  }

  const baseScrollToHash = api.scrollToHash
  api.scrollToHash = (rawHash, scrollOpts) => {
    const target = lookupHeading(api.headings, collapsedHeadings, rawHash)
    if (target) {
      let cur = target
      while (cur && cur !== body) {
        const groupId = cur.dataset?.mdFoldGroup
        if (groupId) expandFoldGroup(groupId)
        cur = cur.parentElement
      }
    }
    return baseScrollToHash(rawHash, scrollOpts)
  }
}

export function renderMarkdownDiffPreview(body, source, patch, currentPath = '', options = {}) {
  const api = render(body, source, currentPath, options)
  if (!patch || typeof patch !== 'string' || !patch.trim()) return api

  const { metadata, mdSource, lineOffset, normalized } = extractFrontmatter(source)
  const sourceLines = normalized.split('\n')
  const { addedLines, deletionGroups, isNewFile } = extractPatchChanges(patch, sourceLines)
  if (!addedLines.size && !deletionGroups.length) return api

  let frontEl = null
  if (metadata && lineOffset > 0) {
    frontEl = body.querySelector(':scope > details.frontmatter')
    if (frontEl) {
      const cls = classifyBlockRange(1, lineOffset, sourceLines, addedLines, deletionGroups)
      if (cls) frontEl.classList.add(cls)
    }
  }

  const mappings = collectBlockMappings(body, mdSource, lineOffset, sourceLines)
  annotateRenderedBlocks(mappings, sourceLines, addedLines, deletionGroups)
  insertDeletedTableRowsAndListItems(deletionGroups, mappings.tables, mappings.lists, addedLines)

  for (const { el } of mappings.details) {
    if (hasDiffMarker(el)) el.open = true
  }

  if (!isNewFile) {
    const topBlockRanges = buildTopBlockRanges(body, mappings, frontEl, lineOffset)
    foldUnchangedPreviewRegions(body, mappings, topBlockRanges, sourceLines, api)
  }

  return api
}
