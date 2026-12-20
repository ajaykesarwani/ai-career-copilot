// Minimal ambient typings for chrome tabs API (keeps extension zero-dependency).
declare const chrome: {
  tabs: {
    query: (queryInfo: { active: boolean; currentWindow: boolean }) => Promise<Array<{ id?: number }>>
    sendMessage: <T>(tabId: number, message: { type: string }) => Promise<T>
  }
}

interface RankedCandidate {
  id: string
  name: string
  title: string
  skills: string[]
  years_exp: number
  source_file?: string
  source_files?: string[]
  score: number
  reasoning: string
}

interface RankMeta {
  total_indexed: number
  pre_filtered: number
  reranked: number
  provider: string
  latency_ms: number
  mode: string
}

interface RankResponse {
  results?: RankedCandidate[]
  meta?: RankMeta
  error?: string
}

const apiUrlInput = document.getElementById('apiUrl') as HTMLInputElement
const jdInput = document.getElementById('jdInput') as HTMLTextAreaElement
const grabBtn = document.getElementById('grabBtn') as HTMLButtonElement
const rankBtn = document.getElementById('rankBtn') as HTMLButtonElement
const statusEl = document.getElementById('status') as HTMLDivElement
const resultsEl = document.getElementById('results') as HTMLDivElement

function setStatus(message: string, isError = false): void {
  statusEl.textContent = message
  statusEl.className = isError ? 'error' : ''
}

function escapeHtml(text: string): string {
  const div = document.createElement('div')
  div.textContent = text
  return div.innerHTML
}

function scoreClass(score: number): 'high' | 'mid' | 'low' {
  if (score >= 80) return 'high'
  if (score >= 60) return 'mid'
  return 'low'
}

function renderResults(candidates: RankedCandidate[], meta?: RankMeta): void {
  if (!candidates.length) {
    resultsEl.innerHTML = '<div class="card"><div class="meta">No matching candidates returned.</div></div>'
    return
  }

  const telemetry = meta
    ? `Indexed ${meta.total_indexed} → Pre-filtered ${meta.pre_filtered} → Reranked ${meta.reranked} · ${(meta.latency_ms / 1000).toFixed(1)}s · ${meta.provider}`
    : `Showing top ${candidates.length} candidates`
  setStatus(telemetry)

  resultsEl.innerHTML = candidates
    .map((c, idx) => {
      const files = c.source_files?.length ? c.source_files.join(' · ') : c.source_file ?? ''
      const exp = c.years_exp ? ` · ${c.years_exp} yrs` : ''
      return `
        <div class="card">
          <div class="card-top">
            <div>
              <div class="name">#${idx + 1} ${escapeHtml(c.name || 'Unnamed candidate')}</div>
              <div class="meta">${escapeHtml(c.title || 'Role not detected')}${exp}</div>
            </div>
            <span class="score ${scoreClass(c.score)}">${c.score}/100</span>
          </div>
          ${c.reasoning ? `<p class="reason">${escapeHtml(c.reasoning)}</p>` : ''}
          ${files ? `<div class="file">📄 ${escapeHtml(files)}</div>` : ''}
        </div>
      `
    })
    .join('')
}

grabBtn.addEventListener('click', async () => {
  setStatus('Reading active tab…')
  try {
    const [tab] = await chrome.tabs.query({ active: true, currentWindow: true })
    if (!tab?.id) {
      setStatus('No active tab found.', true)
      return
    }
    const resp = await chrome.tabs.sendMessage<{ text: string; source: 'selection' | 'page' }>(
      tab.id,
      { type: 'GET_PAGE_TEXT' },
    )
    if (!resp?.text) {
      setStatus('No text detected. Select the JD on the page and retry.', true)
      return
    }
    jdInput.value = resp.text
    setStatus(`Captured ${resp.source} (${resp.text.length} chars).`)
  } catch {
    setStatus('Could not read tab — refresh the page or paste the JD manually.', true)
  }
})

rankBtn.addEventListener('click', async () => {
  const jd = jdInput.value.trim()
  if (!jd) {
    setStatus('Grab or paste a job description first.', true)
    return
  }

  const base = apiUrlInput.value.trim().replace(/\/+$/, '')
  rankBtn.disabled = true
  resultsEl.innerHTML = ''
  setStatus('Ranking candidates against JD…')

  try {
    const res = await fetch(`${base}/api/recruiter/rank`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ query: jd, top_n: 3, mode: 'jd' }),
    })

    const data = (await res.json()) as RankResponse | RankedCandidate[]
    if (!res.ok) {
      const msg = !Array.isArray(data) && data.error ? data.error : `HTTP ${res.status}`
      setStatus(msg, true)
      return
    }

    if (Array.isArray(data)) {
      renderResults(data)
    } else {
      renderResults(data.results ?? [], data.meta)
    }
  } catch (err) {
    setStatus(err instanceof Error ? err.message : 'Request failed.', true)
  } finally {
    rankBtn.disabled = false
  }
})
