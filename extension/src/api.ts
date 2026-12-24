import type { RankRequest, RankResponse, RankedCandidate } from './types'

export class ApiError extends Error {
  constructor(
    message: string,
    readonly status?: number,
  ) {
    super(message)
    this.name = 'ApiError'
  }
}

const LOCAL_HOSTS = new Set(['localhost', '127.0.0.1', '[::1]'])

/**
 * Validates and canonicalises the user-entered backend URL.
 *  - http(s) only; plain http is allowed solely for localhost (no cleartext candidate data over the network)
 *  - strips a trailing slash and a trailing `/api` (people paste the SPA's VITE_API_URL)
 */
export function normalizeBaseUrl(input: string): string {
  let url: URL
  try {
    url = new URL(input.trim())
  } catch {
    throw new ApiError('Enter a valid URL, e.g. https://your-api.example.com')
  }
  if (url.protocol !== 'https:' && !(url.protocol === 'http:' && LOCAL_HOSTS.has(url.hostname))) {
    throw new ApiError('Use https:// — plain http:// is only allowed for localhost.')
  }
  const path = url.pathname.replace(/\/+$/, '').replace(/\/api$/, '')
  return `${url.origin}${path}`
}

/** Match pattern for chrome.permissions: grants the origin, not just one path. */
export function originPattern(baseUrl: string): string {
  return `${new URL(baseUrl).origin}/*`
}

/** Pulls a human-readable message out of FastAPI (`detail`, string or validation array) or `{error}` bodies. */
export function extractErrorMessage(body: unknown, fallback: string): string {
  if (body && typeof body === 'object') {
    const { detail, error } = body as { detail?: unknown; error?: unknown }
    if (typeof error === 'string' && error) return error
    if (typeof detail === 'string' && detail) return detail
    if (Array.isArray(detail)) {
      const msgs = detail
        .map((d) => (d && typeof d === 'object' && 'msg' in d ? String((d as { msg: unknown }).msg) : ''))
        .filter(Boolean)
      if (msgs.length) return msgs.join('; ')
    }
  }
  return fallback
}

const isCandidate = (v: unknown): v is RankedCandidate =>
  !!v && typeof v === 'object' && typeof (v as RankedCandidate).id === 'string' && typeof (v as RankedCandidate).score === 'number'

/** Accepts the current `{results, meta}` shape and the legacy bare-array shape; rejects anything else. */
export function parseRankResponse(body: unknown): RankResponse {
  const raw = Array.isArray(body) ? body : (body as { results?: unknown } | null)?.results
  if (!Array.isArray(raw)) throw new ApiError('Unexpected response from server.')
  const results = raw.filter(isCandidate)
  const meta = Array.isArray(body) ? undefined : (body as RankResponse).meta
  return meta ? { results, meta } : { results }
}

export interface RankOptions {
  timeoutMs?: number
  signal?: AbortSignal
  fetchImpl?: typeof fetch
}

export async function rankCandidates(baseUrl: string, req: RankRequest, opts: RankOptions = {}): Promise<RankResponse> {
  const { timeoutMs = 60_000, signal, fetchImpl = fetch } = opts
  const controller = new AbortController()
  const onAbort = () => controller.abort()
  signal?.addEventListener('abort', onAbort, { once: true })
  const timer = setTimeout(() => controller.abort('timeout'), timeoutMs)

  try {
    const res = await fetchImpl(`${baseUrl}/api/recruiter/rank`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(req),
      signal: controller.signal,
    })
    // Reverse proxies and cold-starting hosts return HTML/empty bodies on 502/503.
    const body: unknown = await res.json().catch(() => null)
    if (!res.ok) throw new ApiError(extractErrorMessage(body, `Server error (HTTP ${res.status}).`), res.status)
    return parseRankResponse(body)
  } catch (err) {
    if (err instanceof ApiError) throw err
    if (signal?.aborted) throw new ApiError('Cancelled.')
    if (controller.signal.aborted) throw new ApiError(`Timed out after ${Math.round(timeoutMs / 1000)}s. The server may be waking up — try again.`)
    throw new ApiError("Couldn't reach the server. Check the URL and that the backend is running.")
  } finally {
    clearTimeout(timer)
    signal?.removeEventListener('abort', onAbort)
  }
}
