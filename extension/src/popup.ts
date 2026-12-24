import { ApiError, normalizeBaseUrl, originPattern, rankCandidates } from './api'
import { extractJobPosting } from './jd-extractor'
import type { ExtractedJob, RankMeta, RankedCandidate } from './types'

const MAX_JD_CHARS = 6000
const STORAGE_KEY = 'recruiterMatch.v1'
const DEFAULT_API = 'http://localhost:8000'

interface Persisted {
  apiUrl: string
  jd: string
  topN: number
}

const $ = <T extends HTMLElement>(id: string): T => {
  const node = document.getElementById(id)
  if (!node) throw new Error(`#${id} missing from popup.html`)
  return node as T
}

const apiUrlInput = $<HTMLInputElement>('apiUrl')
const jdInput = $<HTMLTextAreaElement>('jdInput')
const topNSelect = $<HTMLSelectElement>('topN')
const grabBtn = $<HTMLButtonElement>('grabBtn')
const rankBtn = $<HTMLButtonElement>('rankBtn')
const statusEl = $<HTMLDivElement>('status')
const resultsEl = $<HTMLDivElement>('results')

let inflight: AbortController | null = null

// ── tiny helpers ─────────────────────────────────────────────────────────────

function setStatus(message: string, kind: 'info' | 'error' | 'warn' = 'info'): void {
  statusEl.textContent = message
  statusEl.className = kind === 'info' ? '' : kind
}

function h<K extends keyof HTMLElementTagNameMap>(
  tag: K,
  className?: string,
  text?: string,
  ...children: Node[]
): HTMLElementTagNameMap[K] {
  const node = document.createElement(tag)
  if (className) node.className = className
  if (text !== undefined) node.textContent = text // textContent, never innerHTML: model/résumé text is untrusted
  node.append(...children)
  return node
}

/** "✓ typescript, react · ~ python (listed only) · ✗ salesforce" — why this candidate ranked where they did. */
function skillSummary(c: RankedCandidate): string {
  const claimed = new Set(c.claimed_only_skills ?? [])
  const demonstrated = (c.matched_skills ?? []).filter((t) => !claimed.has(t))
  return [
    demonstrated.length ? `✓ ${demonstrated.join(', ')}` : '',
    claimed.size ? `~ ${[...claimed].join(', ')} (listed only)` : '',
    c.missing_skills?.length ? `✗ ${c.missing_skills.join(', ')}` : '',
  ]
    .filter(Boolean)
    .join(' · ')
}

const scoreClass = (score: number): 'high' | 'mid' | 'low' => (score >= 80 ? 'high' : score >= 60 ? 'mid' : 'low')

async function load(): Promise<Persisted> {
  const stored = (await chrome.storage.local.get(STORAGE_KEY))[STORAGE_KEY] as Partial<Persisted> | undefined
  return { apiUrl: stored?.apiUrl ?? DEFAULT_API, jd: stored?.jd ?? '', topN: stored?.topN ?? 3 }
}

const save = (): Promise<void> =>
  chrome.storage.local.set({
    [STORAGE_KEY]: { apiUrl: apiUrlInput.value.trim(), jd: jdInput.value, topN: Number(topNSelect.value) } satisfies Persisted,
  })

// ── permissions ──────────────────────────────────────────────────────────────

/**
 * The manifest grants localhost only. Any other backend (e.g. the Render deploy)
 * needs a runtime grant for that exact origin — least privilege, and the browser
 * shows the user precisely which host they are approving.
 * Must run inside the click handler so the user gesture is still valid.
 */
async function ensureHostAccess(baseUrl: string): Promise<void> {
  const origins = [originPattern(baseUrl)]
  if (await chrome.permissions.contains({ origins })) return
  if (!(await chrome.permissions.request({ origins }))) {
    throw new ApiError(`Permission to contact ${new URL(baseUrl).origin} was not granted.`)
  }
}

// ── rendering ────────────────────────────────────────────────────────────────

function renderResults(candidates: RankedCandidate[], meta?: RankMeta): void {
  resultsEl.replaceChildren()

  if (!candidates.length) {
    resultsEl.append(h('div', 'card', undefined, h('div', 'meta', 'No matching candidates returned.')))
    return
  }

  if (meta) {
    const funnel = `Indexed ${meta.total_indexed} → shortlisted ${meta.pre_filtered} → ranked ${meta.reranked} · ${(meta.latency_ms / 1000).toFixed(1)}s · ${meta.provider}`
    setStatus(
      meta.degraded
        ? `${funnel}. AI rerank unavailable — showing keyword/semantic match only.`
        : meta.partial
          ? `${funnel}. AI rerank failed for part of the shortlist.`
          : funnel,
      meta.degraded || meta.partial ? 'warn' : 'info',
    )
  } else {
    setStatus(`Showing top ${candidates.length} candidates`)
  }

  candidates.forEach((c, idx) => {
    const files = c.source_files?.length ? c.source_files.join(' · ') : (c.source_file ?? '')
    const exp = c.years_exp ? ` · ${c.years_exp} yrs` : ''
    const card = h(
      'div',
      'card',
      undefined,
      h(
        'div',
        'card-top',
        undefined,
        h('div', undefined, undefined, h('div', 'name', `#${idx + 1} ${c.name || 'Unnamed candidate'}`), h('div', 'meta', `${c.title || 'Role not detected'}${exp}`)),
        h('span', `score ${scoreClass(c.score)}`, `${c.score}/100`),
      ),
    )
    if (c.reasoning) card.append(h('p', 'reason', c.reasoning))
    const skillLine = skillSummary(c)
    if (skillLine) card.append(h('div', 'skills', skillLine))
    if (c.email) card.append(h('div', 'file', `✉ ${c.email}`)) // plain text: no href built from résumé-derived data
    if (files) card.append(h('div', 'file', `📄 ${files}`))
    resultsEl.append(card)
  })
}

// ── actions ──────────────────────────────────────────────────────────────────

async function grabJobFromTab(): Promise<void> {
  setStatus('Reading active tab…')
  try {
    const [tab] = await chrome.tabs.query({ active: true, currentWindow: true })
    if (tab?.id === undefined) return setStatus('No active tab found.', 'error')

    // On-demand injection under `activeTab`: no always-on content script, no <all_urls>,
    // and it works on tabs that were already open before the extension was installed.
    const [injection] = await chrome.scripting.executeScript({
      target: { tabId: tab.id },
      func: extractJobPosting,
      args: [MAX_JD_CHARS],
    })
    const job = injection?.result as ExtractedJob | undefined
    if (!job?.text) return setStatus('No text detected. Select the job description on the page and retry.', 'error')

    jdInput.value = job.text
    await save()
    const label = { selection: 'your selection', 'json-ld': 'the structured job posting', 'site-selector': 'the job description section', main: 'the main page content', page: 'the page text' }[job.source]
    const what = job.title ? `“${job.title}”` : label
    setStatus(`Captured ${what} (${job.text.length.toLocaleString()} chars${job.truncated ? ', truncated' : ''}).`, job.source === 'page' ? 'warn' : 'info')
  } catch {
    setStatus("Can't read this page (browser-internal and store pages are blocked). Paste the JD manually.", 'error')
  }
}

async function rank(): Promise<void> {
  if (inflight) return inflight.abort() // button doubles as Cancel while a request is running

  const jd = jdInput.value.trim()
  if (!jd) return setStatus('Grab or paste a job description first.', 'error')

  const controller = (inflight = new AbortController())
  rankBtn.textContent = 'Cancel'
  resultsEl.replaceChildren()
  try {
    const base = normalizeBaseUrl(apiUrlInput.value)
    await ensureHostAccess(base)
    await save()
    setStatus('Ranking candidates against the JD…')
    const { results, meta } = await rankCandidates(base, { query: jd, top_n: Number(topNSelect.value), mode: 'jd' }, { signal: controller.signal })
    renderResults(results, meta)
  } catch (err) {
    setStatus(err instanceof Error ? err.message : 'Request failed.', 'error')
  } finally {
    inflight = null
    rankBtn.textContent = `Find top ${topNSelect.value}`
  }
}

// ── init ─────────────────────────────────────────────────────────────────────

void load().then((s) => {
  apiUrlInput.value = s.apiUrl
  jdInput.value = s.jd
  topNSelect.value = String(s.topN)
  rankBtn.textContent = `Find top ${topNSelect.value}`
})

topNSelect.addEventListener('change', () => {
  if (!inflight) rankBtn.textContent = `Find top ${topNSelect.value}`
  void save()
})
jdInput.addEventListener('change', () => void save())
grabBtn.addEventListener('click', () => void grabJobFromTab())
rankBtn.addEventListener('click', () => void rank())
