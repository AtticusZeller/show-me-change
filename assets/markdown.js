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
const SVG_NS = 'http://www.w3.org/2000/svg'

const PR_URL_RE = /^https?:\/\/(?:www\.)?github\.com\/([\w.-]+\/[\w.-]+)\/pull\/([1-9]\d*)\/?(?:#.*)?$/i
const PR_REF_RE =
  /(?<url>https?:\/\/(?:www\.)?github\.com\/(?<urlRepo>[\w.-]+\/[\w.-]+)\/pull\/(?<urlNum>[1-9]\d*)\/?(?:#[A-Za-z0-9_.-]*[A-Za-z0-9_-])?)|(?<![A-Za-z0-9_/.:-])(?<fullRepo>[A-Za-z0-9][\w.-]*\/[\w.-]+)#(?<fullNum>[1-9]\d*)(?![0-9A-Za-z_])|(?<![A-Za-z0-9_])PR[ \t]*#(?<prNum>[1-9]\d*)(?![0-9A-Za-z_])|(?<![A-Za-z0-9_/.:-])(?<shortRepo>[A-Za-z0-9][\w.-]*)#(?<shortNum>[1-9]\d*)(?![0-9A-Za-z_])|(?<![A-Za-z0-9_/.:#&-])#(?<bareNum>[1-9]\d*)(?![0-9A-Za-z_])/gi
const SKIP_PR_ANCESTOR_SELECTOR = 'a, code, pre, script, style, textarea, svg, .pr-ref-pill'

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
const LIST_ITEM_RE = /^(\s*)(?:[-*+]|\d+[.)])\s+(.*)$/
const TASK_PREFIX_RE = /^\[([xX ])\]\s+/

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

export function render(body, source, currentPath = '', options = {}) {
  const {
    onNavigate = null,
    canNavigate = null,
    currentRepo = '',
    resolvePr = null,
    onOpenPr = null,
  } = options || {}
  const { metadata, frontText, mdSource } = extractFrontmatter(source)
  body.innerHTML = parser.render(mdSource)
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

  return { scrollToHash, headings }
}

export const renderMarkdown = render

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
        oldLeft,
        newStart,
        newLeft,
        oldLine: oldStart,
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
      current.entries.push({ type: 'add', text: line.slice(1), oldLine: null, newLine: current.newLine })
      current.newLine++
      current.newLeft--
    } else if (prefix === '-' && current.oldLeft > 0) {
      current.entries.push({ type: 'del', text: line.slice(1), oldLine: current.oldLine, newLine: current.newLine })
      current.oldLine++
      current.oldLeft--
    } else if ((prefix === ' ' || line === '') && current.oldLeft > 0 && current.newLeft > 0) {
      current.entries.push({
        type: 'ctx',
        text: prefix === ' ' ? line.slice(1) : '',
        oldLine: current.oldLine,
        newLine: current.newLine,
      })
      current.oldLine++
      current.newLine++
      current.oldLeft--
      current.newLeft--
    }
  }

  if (hunks.length) return hunks

  const fallback = { hasHeader: false, oldStart: 1, newStart: 1, entries: [] }
  let oldLine = 1
  let newLine = 1
  for (const line of lines) {
    if (/^(?:diff --git |index |--- |\+\+\+ |\\)/.test(line)) continue
    if (line.startsWith('+')) {
      fallback.entries.push({ type: 'add', text: line.slice(1), oldLine: null, newLine })
      newLine++
    } else if (line.startsWith('-')) {
      fallback.entries.push({ type: 'del', text: line.slice(1), oldLine, newLine })
      oldLine++
    } else if (line.startsWith(' ')) {
      fallback.entries.push({ type: 'ctx', text: line.slice(1), oldLine, newLine })
      oldLine++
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
        const adjacentToAdd =
          (startIdx > 0 && entries[startIdx - 1].type === 'add') ||
          (i < entries.length && entries[i].type === 'add')
        deletionGroups.push({ lines, atNewLine, adjacentToAdd, aligned })
        continue
      }

      i++
    }
  }

  return { addedLines, deletionGroups }
}

function parseMarkdownTableRow(line) {
  const trimmed = line.trim()
  if (!trimmed || !trimmed.includes('|') || TABLE_SEP_RE.test(trimmed)) return null
  let inner = trimmed
  if (inner.startsWith('|')) inner = inner.slice(1)
  if (inner.endsWith('|') && !inner.endsWith('\\|')) inner = inner.slice(0, -1)

  const cells = []
  let buf = ''
  let backtickLen = 0

  for (let i = 0; i < inner.length; i++) {
    const ch = inner[i]
    if (ch === '\\' && backtickLen === 0 && i + 1 < inner.length && inner[i + 1] === '|') {
      buf += '|'
      i++
      continue
    }
    if (ch === '`') {
      let run = 1
      while (i + run < inner.length && inner[i + run] === '`') run++
      if (backtickLen === 0) backtickLen = run
      else if (backtickLen === run) backtickLen = 0
      buf += inner.slice(i, i + run)
      i += run - 1
      continue
    }
    if (ch === '|' && backtickLen === 0) {
      cells.push(buf.trim())
      buf = ''
      continue
    }
    buf += ch
  }
  cells.push(buf.trim())
  return cells.length >= 1 ? cells : null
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
  const body = match[2]
  const task = body.match(TASK_PREFIX_RE)
  if (task) {
    return { text: body.slice(task[0].length), taskChecked: task[1] !== ' ', indent }
  }
  return { text: body, taskChecked: null, indent }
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

function buildDeletedTableRow(cells, colCount) {
  const tr = document.createElement('tr')
  tr.className = 'md-diff-del'
  const count = Math.max(colCount, 1)
  for (let i = 0; i < count; i++) {
    const td = document.createElement('td')
    let cellText = ''
    if (i < count - 1) {
      cellText = cells[i] ?? ''
    } else if (cells.length > count) {
      cellText = cells.slice(i).join(' | ')
    } else {
      cellText = cells[i] ?? ''
    }
    td.append(renderSafeInline(cellText))
    tr.append(td)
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
    table: [],
    tr: [],
    list: [],
    li: [],
    blockquote: [],
    p: [],
    pre: [],
    heading: [],
  }

  for (const token of tokens) {
    if (!token.map) continue
    if (token.type === 'table_open') tokenBuckets.table.push(token)
    else if (token.type === 'tr_open') tokenBuckets.tr.push(token)
    else if (token.type === 'bullet_list_open' || token.type === 'ordered_list_open') tokenBuckets.list.push(token)
    else if (token.type === 'list_item_open') tokenBuckets.li.push(token)
    else if (token.type === 'blockquote_open') tokenBuckets.blockquote.push(token)
    else if (token.type === 'paragraph_open' && !token.hidden) tokenBuckets.p.push(token)
    else if (token.type === 'fence' || token.type === 'code_block') tokenBuckets.pre.push(token)
    else if (token.type === 'heading_open') tokenBuckets.heading.push(token)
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
  const tables = pair(tokenBuckets.table, [...body.querySelectorAll('table')].filter(notFrontmatter))
  const rows = pair(tokenBuckets.tr, [...body.querySelectorAll('tr')].filter(notFrontmatter))
  const lists = pair(tokenBuckets.list, [...body.querySelectorAll('ul, ol')].filter(notFrontmatter))
  const listItems = pair(tokenBuckets.li, [...body.querySelectorAll('li')].filter(notFrontmatter))
  const blockquotes = pair(tokenBuckets.blockquote, [...body.querySelectorAll('blockquote')].filter(notFrontmatter))
  const paragraphs = pair(tokenBuckets.p, [...body.querySelectorAll('p')].filter(notFrontmatter))
  const codeBlocks = pair(tokenBuckets.pre, [...body.querySelectorAll('pre')].filter(notFrontmatter))
  const headings = pair(tokenBuckets.heading, [...body.querySelectorAll('h1,h2,h3,h4,h5,h6')].filter(notFrontmatter))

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
    list.indent = leadingIndent(sourceLines[list.startLine - 1] || '')
    list.items = [...list.el.children]
      .filter((child) => child.tagName === 'LI')
      .map((li) => itemMap.get(li))
      .filter(Boolean)
  }

  return { tables, rows, lists, listItems, blockquotes, paragraphs, codeBlocks, headings }
}

function classifyBlockRange(startLine, endLine, sourceLines, addedLines, deletionGroups) {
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

  if (addedCount === 0) {
    return hasInteriorDeletion ? 'md-diff-mod' : null
  }
  if (addedCount === linesToCheck.length && !hasInteriorDeletion) {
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

  const apply = (items, { markContainer = false, skipAncestorSet = null, ownRange = null } = {}) => {
    for (const item of items) {
      if (skipAncestorSet && hasMarkedAncestor(item.el, skipAncestorSet)) continue
      const [startLine, endLine] = ownRange ? ownRange(item) : [item.startLine, item.endLine]
      const cls = classifyBlockRange(startLine, endLine, sourceLines, addedLines, deletionGroups)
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

  apply(mappings.rows)
  apply(mappings.blockquotes, { markContainer: true })
  apply(mappings.listItems, {
    markContainer: true,
    skipAncestorSet: fullyAddedContainers,
    ownRange: listItemOwnRange,
  })
  apply(mappings.paragraphs, { skipAncestorSet: markedContainers })
  apply(mappings.codeBlocks, { skipAncestorSet: markedContainers })
  apply(mappings.headings, { skipAncestorSet: fullyAddedContainers })
}

function insertDeletedTableRowsAndListItems(deletionGroups, tables, lists) {
  for (const group of deletionGroups) {
    if (!group.aligned) continue

    const targetTable = tables.find(
      (t) => group.atNewLine >= t.startLine && group.atNewLine <= t.endLine + 1,
    )
    if (targetTable) {
      const deletedRows = group.lines.map(parseMarkdownTableRow).filter(Boolean)
      if (deletedRows.length) {
        let tbody = targetTable.el.querySelector('tbody')
        if (!tbody) {
          tbody = document.createElement('tbody')
          targetTable.el.append(tbody)
        }
        const bodyRows = targetTable.rows.filter((r) => r.el.parentElement === tbody)
        const refRow = bodyRows.find((r) => r.startLine >= group.atNewLine)
        for (const cells of deletedRows) {
          const tr = buildDeletedTableRow(cells, targetTable.colCount)
          if (refRow) refRow.el.before(tr)
          else tbody.append(tr)
        }
        continue
      }
    }

    const matchingLists = lists.filter(
      (l) => group.atNewLine >= l.startLine && group.atNewLine <= l.endLine + 1,
    )
    if (matchingLists.length) {
      const deletedItems = group.lines.map(parseMarkdownListItem).filter(Boolean)
      for (const item of deletedItems) {
        const targetList = [...matchingLists].sort((a, b) => {
          const diff = Math.abs(a.indent - item.indent) - Math.abs(b.indent - item.indent)
          if (diff !== 0) return diff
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

export function renderMarkdownDiffPreview(body, source, patch, currentPath = '', options = {}) {
  const api = render(body, source, currentPath, options)
  if (!patch || typeof patch !== 'string' || !patch.trim()) return api

  const { metadata, mdSource, lineOffset, normalized } = extractFrontmatter(source)
  const sourceLines = normalized.split('\n')
  const { addedLines, deletionGroups } = extractPatchChanges(patch, sourceLines)
  if (!addedLines.size && !deletionGroups.length) return api

  if (metadata && lineOffset > 0) {
    const frontEl = body.querySelector(':scope > details.frontmatter')
    if (frontEl) {
      const cls = classifyBlockRange(1, lineOffset, sourceLines, addedLines, deletionGroups)
      if (cls) frontEl.classList.add(cls)
    }
  }

  const mappings = collectBlockMappings(body, mdSource, lineOffset, sourceLines)
  annotateRenderedBlocks(mappings, sourceLines, addedLines, deletionGroups)
  insertDeletedTableRowsAndListItems(deletionGroups, mappings.tables, mappings.lists)

  return api
}
