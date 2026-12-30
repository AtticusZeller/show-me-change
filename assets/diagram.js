const diagramTheme = {
  startOnLoad: false,
  securityLevel: 'strict',
  htmlLabels: false,
  suppressErrorRendering: true,
  fontFamily: 'Inter, system-ui, PingFang SC, Noto Sans CJK SC, sans-serif',
  theme: 'base',
  themeVariables: {
    fontSize: '15px', primaryColor: '#ffffff', primaryTextColor: '#24334c', primaryBorderColor: '#bcc9e0',
    secondaryColor: '#edf9f6', tertiaryColor: '#f4f6ff', lineColor: '#6876c7', textColor: '#24334c',
    clusterBkg: '#f5f7ff', clusterBorder: '#d9dff7', edgeLabelBackground: '#ffffff',
    actorBkg: '#eef1ff', actorBorder: '#b9c2f0', actorTextColor: '#33479a', actorLineColor: '#c3cce0',
    signalColor: '#6676be', signalTextColor: '#34446a', noteBkgColor: '#fff6e5', noteBorderColor: '#efd399',
    pie1: '#8b9bf6', pie2: '#61c6b8', pie3: '#ffb976', pie4: '#e48bac', pie5: '#82bbeb', pie6: '#b39dee',
    pieStrokeColor: '#fff', pieStrokeWidth: '3px', pieOuterStrokeWidth: '0px', pieOpacity: '0.88',
    pieTitleTextSize: '19px', pieSectionTextColor: '#172440', pieLegendTextColor: '#24334c',
  },
  flowchart: {
    useMaxWidth: false, inheritDir: true, curve: 'basis', padding: 14, diagramPadding: 10,
    nodeSpacing: 20, rankSpacing: 54, wrappingWidth: 166, subGraphTitleMargin: { top: 3, bottom: 36 },
  },
  sequence: { actorMargin: 36, height: 46, width: 135, mirrorActors: false },
  themeCSS: `
    .node .label-container, .cluster > rect { stroke-width: 1.2px; }
    .node.default > rect.basic:not([rx]) { rx: 10px; }
    .node > .label-container { filter: drop-shadow(0px 2px 2px #273b6810); }
    .node.default > polygon { fill: #eeefff; stroke: #929fe6; }
    .cluster > rect { rx: 16px; }
    .cluster-label tspan { font-weight: 600; }
    .cluster-label text { fill: #3f50a7; }
    .crossing-title text { fill: #3f50a7; stroke: #f5f7ff; stroke-width: 6px; paint-order: stroke; stroke-linejoin: round; }
    .pieTitleText, .slice { font-weight: 600; }
    .panel .cluster-label .badge { x: -40px; y: -2px; width: 30px; height: 24px; rx: 7px; fill: #5663cf; stroke: none; }
    .panel .cluster-label .ordinal { fill: white; font-size: 12px; font-weight: 600; }
    .panel .node.default > rect.basic { stroke: #bfcbef; }
    .panel.alternate .cluster > rect { fill: #fff7f1; stroke: #f5dfcd; }
    .panel.alternate .cluster-label tspan { fill: #9d481d; }
    .panel.alternate .cluster-label .badge { fill: #c96533; }
    .panel.alternate .node.default > rect.basic { stroke: #ecc9ae; }
    .panel.alternate .edgeLabel .label text { fill: #a3481b; }
    .panel.alternate .flowchart-link { stroke: #cf784c; }
    .marker .arrowMarkerPath { fill: context-stroke; stroke: context-stroke; }
    .node .label tspan[font-weight=normal] { font-weight: 500; }
    .flowchart-link.edge-pattern-dotted { stroke-dasharray: 4 4; }
    .flowchart-link.edge-thickness-normal { stroke-width: 1.65px; }
    .edgeLabel .label text { fill: #4559a1; font-size: 13px; }
    .edgeLabel .label rect { rx: 6px; opacity: 1; }
    rect.actor { rx: 9px; }
    .actor-line { stroke-dasharray: 4 5; }
  `,
}

function layoutFlowchart(diagram, source) {
  for (const root of diagram.querySelectorAll('g.root')) {
    const labels = root.querySelectorAll(':scope > .clusters > .cluster > .cluster-label')
    if (labels.length < 2 && root.parentElement.matches('.nodes')) continue
    for (const label of labels) {
      label.classList.add('crossing-title')
      root.append(label)
    }
  }
  const graph = diagram.querySelector('g.root')
  const panels = graph?.querySelector(':scope > .nodes')?.children
  if (!panels || panels.length < 2 || diagram.querySelector('.flowchartTitleText')) return
  if (graph.querySelector(':scope > .edgePaths > *, :scope > .clusters > *')) return
  const order = Array.from(source.matchAll(/^\s*subgraph\s+([^\s\[]+)/gm), match => 'diagram-' + match[1])
  const groups = []
  for (const panel of panels) {
    const cluster = panel.querySelector(':scope > .clusters > .cluster:only-child')
    const box = cluster?.querySelector(':scope > rect')
    const title = cluster?.querySelector(':scope > .cluster-label')
    const index = order.indexOf(cluster?.id)
    if (!panel.matches('.root') || !box || !title || index < 0 || panel.querySelector('.nodes .root')) return
    if (!title.transform.baseVal.numberOfItems) return
    const inset = title.transform.baseVal.getItem(0).matrix.e - box.x.baseVal.value
    const width = box.width.baseVal.value
    groups.push({ panel, box, title, index, width, titleWidth: width - 2 * inset })
  }
  const width = Math.max(...groups.map(g => Math.max(g.width, g.titleWidth + 80)))
  const gap = 14
  let top = 1
  groups.sort((a, b) => a.index - b.index)
  for (const [i, { panel, box, title, width: innerWidth }] of groups.entries()) {
    panel.classList.add('panel')
    panel.classList.toggle('alternate', i % 2 === 0)
    const x = box.x.baseVal.value - (width - innerWidth) / 2
    const y = box.y.baseVal.value
    panel.setAttribute('transform', `translate(${1 - x},${top - y})`)
    box.setAttribute('x', x)
    box.setAttribute('width', width)
    title.setAttribute('transform', `translate(${x + 58},${y + 18})`)
    const badge = document.createElementNS(diagram.namespaceURI, 'rect')
    badge.setAttribute('class', 'badge')
    const ordinal = document.createElementNS(diagram.namespaceURI, 'text')
    ordinal.setAttribute('x', -25)
    ordinal.setAttribute('y', 14)
    ordinal.setAttribute('text-anchor', 'middle')
    ordinal.setAttribute('class', 'ordinal')
    ordinal.textContent = String(i + 1).padStart(2, '0')
    title.prepend(badge, ordinal)
    top += box.height.baseVal.value + gap
  }
  diagram.setAttribute('viewBox', `0 0 ${width + 2} ${top - gap + 1}`)
}

const compact = matchMedia('(max-width: 519px)')
function applyTheme() {
  const flowchart = compact.matches
    ? { ...diagramTheme.flowchart, padding: 9, nodeSpacing: 12, rankSpacing: 32, wrappingWidth: 132 }
    : diagramTheme.flowchart
  window.mermaid?.initialize({ ...diagramTheme, flowchart })
}
applyTheme()
compact.addEventListener('change', applyTheme)

window.onmessage = async ({ source, data, ports }) => {
  if (source !== parent || !ports.length) return
  try {
    const { svg } = await mermaid.render('diagram', data)
    const template = document.createElement('template')
    template.innerHTML = svg
    const diagram = template.content.querySelector('svg')
    if (diagram.classList.contains('flowchart')) layoutFlowchart(diagram, data)
    const { width, height } = diagram.viewBox.baseVal
    if (width && height) {
      diagram.setAttribute('width', width)
      diagram.setAttribute('height', height)
    }
    ports[0].postMessage(new XMLSerializer().serializeToString(diagram))
  } catch {
    ports[0].postMessage(null)
  }
}
