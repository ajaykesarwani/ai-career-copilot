import { describe, expect, it, vi } from 'vitest'
import { ApiError, extractErrorMessage, normalizeBaseUrl, originPattern, parseRankResponse, rankCandidates } from '../src/api'

describe('normalizeBaseUrl', () => {
  it.each([
    ['http://localhost:8000', 'http://localhost:8000'],
    ['http://localhost:8000/', 'http://localhost:8000'],
    ['https://api.example.com/api/', 'https://api.example.com'], // pasted VITE_API_URL
    ['  https://api.example.com/v1/  ', 'https://api.example.com/v1'],
    ['http://127.0.0.1:9000', 'http://127.0.0.1:9000'],
  ])('%s → %s', (input, expected) => expect(normalizeBaseUrl(input)).toBe(expected))

  it.each(['', 'not a url', 'ftp://x.com', 'http://api.example.com', 'javascript:alert(1)'])('rejects %j', (bad) => {
    expect(() => normalizeBaseUrl(bad)).toThrow(ApiError)
  })

  it('builds an origin-wide permission pattern', () => {
    expect(originPattern('https://api.example.com/v1')).toBe('https://api.example.com/*')
  })
})

describe('extractErrorMessage', () => {
  it('handles every shape the backend can emit', () => {
    expect(extractErrorMessage({ error: 'Upload resumes first', detail: 'Upload resumes first' }, 'x')).toBe('Upload resumes first')
    expect(extractErrorMessage({ detail: 'Too many files' }, 'x')).toBe('Too many files')
    expect(extractErrorMessage({ detail: [{ msg: 'Input should be jd' }, { msg: 'too long' }] }, 'x')).toBe('Input should be jd; too long')
    expect(extractErrorMessage(null, 'fallback')).toBe('fallback')
    expect(extractErrorMessage('<html>502</html>', 'fallback')).toBe('fallback')
  })
})

describe('parseRankResponse', () => {
  const c = { id: 'c1', name: 'A', title: 'T', skills: [], years_exp: 1, score: 90, reasoning: 'r' }
  it('accepts {results, meta} and legacy arrays, drops malformed rows', () => {
    expect(parseRankResponse({ results: [c, { nope: true }], meta: { provider: 'groq' } }).results).toEqual([c])
    expect(parseRankResponse([c])).toEqual({ results: [c] })
  })
  it('rejects non-ranking payloads', () => {
    expect(() => parseRankResponse({ foo: 1 })).toThrow(ApiError)
    expect(() => parseRankResponse(null)).toThrow(ApiError)
  })
})

describe('rankCandidates', () => {
  const req = { query: 'jd', top_n: 3, mode: 'jd' as const }
  const reply = (body: unknown, status = 200) => vi.fn(async () => new Response(typeof body === 'string' ? body : JSON.stringify(body), { status })) as unknown as typeof fetch

  it('POSTs JSON to /api/recruiter/rank', async () => {
    const f = reply({ results: [] })
    await rankCandidates('https://a.com', req, { fetchImpl: f })
    expect(f).toHaveBeenCalledWith('https://a.com/api/recruiter/rank', expect.objectContaining({ method: 'POST', body: JSON.stringify(req) }))
  })

  it('surfaces server messages', async () => {
    await expect(rankCandidates('https://a.com', req, { fetchImpl: reply({ error: 'Upload resumes first' }, 400) })).rejects.toMatchObject({ message: 'Upload resumes first', status: 400 })
  })

  it('survives non-JSON error bodies (proxy 502 pages)', async () => {
    await expect(rankCandidates('https://a.com', req, { fetchImpl: reply('<html>Bad gateway</html>', 502) })).rejects.toMatchObject({ message: 'Server error (HTTP 502).', status: 502 })
  })

  it('maps network failure to an actionable message', async () => {
    const f = vi.fn().mockRejectedValue(new TypeError('Failed to fetch')) as unknown as typeof fetch
    await expect(rankCandidates('https://a.com', req, { fetchImpl: f })).rejects.toThrow(/Couldn't reach the server/)
  })

  it('times out', async () => {
    const hang = ((_u: string, init: RequestInit) => new Promise((_, rej) => init.signal?.addEventListener('abort', () => rej(new DOMException('aborted', 'AbortError'))))) as unknown as typeof fetch
    await expect(rankCandidates('https://a.com', req, { fetchImpl: hang, timeoutMs: 20 })).rejects.toThrow(/Timed out/)
  })

  it('supports caller cancellation', async () => {
    const hang = ((_u: string, init: RequestInit) => new Promise((_, rej) => init.signal?.addEventListener('abort', () => rej(new DOMException('aborted', 'AbortError'))))) as unknown as typeof fetch
    const ac = new AbortController()
    const p = rankCandidates('https://a.com', req, { fetchImpl: hang, signal: ac.signal })
    ac.abort()
    await expect(p).rejects.toThrow('Cancelled.')
  })
})

describe('v2 response enrichments', () => {
  it('passes optional explanation fields through untouched and tolerates their absence', () => {
    const rich = { id: 'c1', name: 'A', title: 'T', skills: [], years_exp: 1, score: 90, reasoning: 'r', matched_skills: ['typescript'], missing_skills: ['salesforce'], claimed_only_skills: [], email: 'a@x.com' }
    const out = parseRankResponse({ results: [rich], meta: { partial: true, cache_hit: true } })
    expect(out.results[0]).toEqual(rich)
    expect(out.meta?.partial).toBe(true)
  })
})
