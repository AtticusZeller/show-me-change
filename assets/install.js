const init = () => {
  const btn = document.getElementById('install')
  const help = document.getElementById('installHelp')
  if (!btn || !help) return

  const standaloneQuery = window.matchMedia?.('(display-mode: standalone)')
  const isInstalled = () =>
    Boolean(
      standaloneQuery?.matches ||
        window.matchMedia?.('(display-mode: minimal-ui)').matches ||
        window.matchMedia?.('(display-mode: window-controls-overlay)').matches ||
        navigator.standalone === true,
    )

  const ua = navigator.userAgent || ''
  const isIOS =
    /iPhone|iPad|iPod/i.test(ua) || (navigator.platform === 'MacIntel' && navigator.maxTouchPoints > 1)
  const isIPad = /iPad/i.test(ua) || (navigator.platform === 'MacIntel' && navigator.maxTouchPoints > 1)
  const isIOSSafari = isIOS && /Safari/i.test(ua) && !/CriOS|FxiOS|EdgiOS|OPiOS|DuckDuckGo/i.test(ua)
  const isAndroid = /Android/i.test(ua)
  const isSecure = Boolean(window.isSecureContext)

  let deferredPrompt = null
  let prompting = false

  const fallbackMessage = () => {
    if (isIOS) {
      if (isIOSSafari) {
        return isIPad
          ? '点 Safari 顶部分享按钮，选择「添加到主屏幕」。'
          : '点 Safari 底部分享按钮，选择「添加到主屏幕」。'
      }
      return '请用 Safari 打开后点分享按钮，选择「添加到主屏幕」。'
    }
    if (isAndroid) {
      return isSecure
        ? '点 Chrome 右上角 ⋮ →「安装应用」或「添加到主屏幕」。'
        : '当前为 HTTP 连接，无法一键安装；点 Chrome 右上角 ⋮ →「添加到主屏幕」创建快捷方式。'
    }
    return ''
  }

  const closeHelp = () => {
    help.hidden = true
    if (btn.hasAttribute('aria-controls')) btn.setAttribute('aria-expanded', 'false')
  }

  const sync = () => {
    if (isInstalled()) {
      deferredPrompt = null
      btn.hidden = true
      closeHelp()
      return
    }
    if (deferredPrompt) {
      closeHelp()
      btn.hidden = false
      btn.disabled = prompting
      btn.textContent = '安装'
      btn.setAttribute('aria-label', '安装 Show Me Change')
      btn.removeAttribute('aria-controls')
      btn.removeAttribute('aria-expanded')
      return
    }
    const text = fallbackMessage()
    if (!text) {
      btn.hidden = true
      closeHelp()
      return
    }
    btn.hidden = false
    btn.disabled = false
    btn.textContent = '安装'
    btn.setAttribute('aria-label', '添加到主屏幕说明')
    btn.setAttribute('aria-controls', help.id)
    btn.setAttribute('aria-expanded', String(!help.hidden))
    help.textContent = text
  }

  window.addEventListener('beforeinstallprompt', (event) => {
    event.preventDefault()
    if (isInstalled()) return
    deferredPrompt = event
    sync()
  })

  window.addEventListener('appinstalled', () => {
    deferredPrompt = null
    prompting = false
    btn.hidden = true
    closeHelp()
  })

  standaloneQuery?.addEventListener?.('change', sync)

  btn.addEventListener('click', async () => {
    if (prompting || isInstalled()) return
    if (deferredPrompt) {
      const promptEvent = deferredPrompt
      deferredPrompt = null
      prompting = true
      btn.disabled = true
      try {
        await promptEvent.prompt()
        const choice = await promptEvent.userChoice
        if (choice?.outcome === 'accepted') {
          btn.hidden = true
          closeHelp()
          return
        }
      } catch {
      } finally {
        prompting = false
        btn.disabled = false
      }
      sync()
      return
    }
    const text = fallbackMessage()
    if (!text) {
      btn.hidden = true
      closeHelp()
      return
    }
    help.textContent = text
    help.hidden = !help.hidden
    btn.setAttribute('aria-expanded', String(!help.hidden))
  })

  document.addEventListener('keydown', (event) => {
    if (event.key === 'Escape' && !help.hidden) {
      closeHelp()
      btn.focus()
    }
  })

  document.addEventListener('click', (event) => {
    if (!help.hidden && !btn.contains(event.target) && !help.contains(event.target)) {
      closeHelp()
    }
  })

  sync()
}

if (document.readyState === 'loading') {
  document.addEventListener('DOMContentLoaded', init, { once: true })
} else {
  init()
}
