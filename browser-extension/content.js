/*
 * Mathua Always Learn
 *
 * The domains page only renders a "Learn" button for available/in-progress
 * topics; mastered topics get "Review" and locked topics get "View prerequisite
 * path". This content script adds a Learn link to every topic row, regardless
 * of state.
 *
 * It learns the currently open domain from the page's own API request (visible
 * through the Performance API), then maps each rendered row to its concept id
 * from that domain's topic list. Rows are re-scanned on DOM mutations, so the
 * buttons survive client-side navigation and React re-renders.
 */
(() => {
  'use strict'

  const STATE_LABELS = new Set([
    'mastered',
    'due for review',
    'in progress',
    'available',
    'upcoming',
    'locked',
  ])
  const DETAIL_RE = /\/api\/curriculum\/domains\/([^/?#]+)/

  let detail = null
  let detailUrl = ''
  let loading = false
  let scheduled = false


  function latestDetailUrl() {
    let entries = []
    try {
      entries = performance.getEntriesByType('resource')
    } catch {
      return ''
    }
    for (let i = entries.length - 1; i >= 0; i--) {
      const name = entries[i] && entries[i].name
      if (!name) continue
      let parsed
      try {
        parsed = new URL(name)
      } catch {
        continue
      }
      // Only reuse the page's own API request. A resource loaded from another
      // origin must never be refetched, even if its path happens to match.
      if (parsed.origin !== location.origin) continue
      if (parsed.protocol !== 'https:') continue
      if (!DETAIL_RE.test(parsed.pathname)) continue
      return parsed.origin + parsed.pathname
    }
    return ''
  }

  async function loadDetail() {
    const url = latestDetailUrl()
    if (!url || url === detailUrl || loading) return
    loading = true
    try {
      const res = await fetch(url, {
        credentials: 'same-origin',
        cache: 'no-store',
      })
      if (!res.ok) return
      const data = await res.json()
      if (data && Array.isArray(data.topics)) {
        detail = data
        detailUrl = url
      }
    } catch {
      // Leave detailUrl unset so the next scan retries.
    } finally {
      loading = false
      schedule()
    }
  }

  function rowInfo(li) {
    if (!li || li.tagName !== 'LI') return null
    const flex = li.firstElementChild
    if (!flex || !flex.classList || !flex.classList.contains('flex')) return null
    const textWrap = flex.firstElementChild
    if (!textWrap || !textWrap.children || textWrap.children.length < 2) return null
    const titleEl = textWrap.children[0]
    const stateEl = textWrap.children[1]
    if (!titleEl || !stateEl) return null
    const state = (stateEl.textContent || '').trim().toLowerCase()
    if (!STATE_LABELS.has(state)) return null
    return {
      flex,
      title: (titleEl.textContent || '').trim(),
      state,
    }
  }

  function topicRows() {
    const out = []
    for (const li of document.querySelectorAll('li')) {
      if (rowInfo(li)) out.push(li)
    }
    return out
  }

  function nativeLearnButtons(flex) {
    const out = []
    for (const button of flex.querySelectorAll('button')) {
      const text = (button.textContent || '').trim().toLowerCase()
      if (text === 'learn' || text === 'checking…' || text === 'checking...') {
        out.push(button)
      }
    }
    return out
  }

  function hasExistingLearn(flex) {
    return nativeLearnButtons(flex).length > 0
  }

  // The site's own Learn button runs the client-side eligibility check and
  // navigates in the current tab. Keep the check out of the way and open the
  // same destination in a new tab instead.
  function openNativeLearnInNewTab(flex, conceptId) {
    for (const button of nativeLearnButtons(flex)) {
      if (button.dataset.mathuaNewTab === '1') continue
      button.dataset.mathuaNewTab = '1'
      button.addEventListener(
        'click',
        (event) => {
          event.preventDefault()
          event.stopImmediatePropagation()
          window.open(
            '/learn?concept=' + encodeURIComponent(conceptId),
            '_blank',
            'noopener,noreferrer',
          )
        },
        true,
      )
    }
  }

  function findTopic(li, title) {
    if (!detail || !Array.isArray(detail.topics)) return null
    const exact = detail.topics.filter(
      (topic) => (topic.title || '').trim() === title,
    )
    if (exact.length === 1) return exact[0]
    // Duplicate titles (or a title that was re-rendered with different
    // whitespace) fall back to the row's position in the same list.
    const rows = topicRows()
    const index = rows.indexOf(li)
    if (index >= 0) {
      const byIndex = detail.topics[index]
      if (byIndex && (byIndex.title || '').trim() === title) return byIndex
    }
    return null
  }

  function addLearn(li) {
    const info = rowInfo(li)
    if (!info) return
    const { flex, title } = info
    if (flex.querySelector('[data-mathua-learn]')) return

    const topic = findTopic(li, title)
    if (!topic || !topic.conceptId) return

    // Available/in-progress rows already have a Learn button; make it open a
    // new tab rather than adding a duplicate.
    if (hasExistingLearn(flex)) {
      openNativeLearnInNewTab(flex, topic.conceptId)
      return
    }

    const link = document.createElement('a')
    link.href = '/learn?concept=' + encodeURIComponent(topic.conceptId)
    link.textContent = 'Learn'
    link.title = 'Open this topic in Learn mode in a new tab'
    link.target = '_blank'
    link.rel = 'noopener noreferrer'
    link.setAttribute('data-mathua-learn', '1')
    link.className =
      'mathua-ext-learn w-full sm:w-auto shrink-0 border border-mathua-blue text-mathua-blue hover:bg-mathua-blue-faint px-4 py-2 font-mono text-[11px] min-h-[36px] inline-flex items-center justify-center'

    const control = Array.from(flex.children).find(
      (el) => el.tagName === 'A' || el.tagName === 'BUTTON',
    )
    flex.insertBefore(link, control || null)
  }

  function onDomainsPage() {
    return (
      location.pathname === '/domains' ||
      location.pathname.startsWith('/domains/')
    )
  }

  function scan() {
    if (!onDomainsPage()) return
    if (!detail) {
      void loadDetail()
      return
    }
    for (const li of topicRows()) addLearn(li)
  }

  function schedule() {
    if (scheduled) return
    scheduled = true
    requestAnimationFrame(() => {
      scheduled = false
      scan()
    })
  }

  function boot() {
    const style = document.createElement('style')
    style.textContent =
      '.mathua-ext-learn{text-decoration:none!important}' +
      '.mathua-ext-learn:hover{text-decoration:none!important}'
    document.documentElement.appendChild(style)

    const observer = new MutationObserver(() => {
      schedule()
      void loadDetail()
    })
    observer.observe(document.documentElement, { childList: true, subtree: true })

    // The page's own API request may have happened before this script ran, and
    // client-side domain switches do not fire a navigation event. Poll gently.
    setInterval(() => {
      void loadDetail()
      schedule()
    }, 1000)

    schedule()
    void loadDetail()
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', boot, { once: true })
  } else {
    boot()
  }
})()
