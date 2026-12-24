import { afterEach, describe, expect, it } from 'vitest'
import { extractJobPosting } from '../src/jd-extractor'

const setPage = (html: string) => {
  document.documentElement.innerHTML = `<head></head><body>${html}</body>`
}
const jsonLd = (obj: unknown) => `<script type="application/ld+json">${JSON.stringify(obj)}</script>`

afterEach(() => {
  window.getSelection()?.removeAllRanges()
  document.documentElement.innerHTML = '<head></head><body></body>'
})

describe('extractJobPosting', () => {
  it('does NOT leak <script>/<style> text into the job description (v0.1 regression)', () => {
    setPage(`<script>window.dataLayer=[];var secret=1</script><style>.a{color:red}</style>
      <main><h1>Senior TS Engineer</h1><p>${'Build Chrome extensions in TypeScript. '.repeat(10)}</p></main>`)
    const job = extractJobPosting()
    expect(job.text).toContain('Senior TS Engineer')
    expect(job.text).not.toMatch(/dataLayer|secret|color:red/)
  })

  it('prefers schema.org JobPosting JSON-LD and converts its HTML description', () => {
    setPage(
      jsonLd({
        '@context': 'https://schema.org',
        '@graph': [
          { '@type': 'WebSite', name: 'Ignore me' },
          {
            '@type': ['JobPosting'],
            title: 'AI Engineer (Full Stack, TypeScript)',
            hiringOrganization: { '@type': 'Organization', name: 'PipeLaunch' },
            jobLocationType: 'TELECOMMUTE',
            employmentType: ['FULL_TIME'],
            description: '<p>Build the <b>candidate search</b> product.</p><ul><li>TypeScript</li><li>LLMs</li></ul>',
          },
        ],
      }) + '<main>nav junk that should not be used</main>',
    )
    const job = extractJobPosting()
    expect(job.source).toBe('json-ld')
    expect(job.title).toBe('AI Engineer (Full Stack, TypeScript)')
    expect(job.text).toContain('Company: PipeLaunch')
    expect(job.text).toContain('Remote: yes')
    expect(job.text).toMatch(/candidate search/)
    expect(job.text).toMatch(/TypeScript\nLLMs/) // list items stay on separate lines
    expect(job.text).not.toMatch(/<\/?(p|b|ul|li)>/)
    expect(job.text).not.toContain('nav junk')
  })

  it('skips malformed JSON-LD instead of failing', () => {
    setPage(`<script type="application/ld+json">{not json</script><main>${'Real description text. '.repeat(20)}</main>`)
    expect(extractJobPosting().source).toBe('main')
  })

  it('user selection beats everything else', () => {
    setPage(`<main id="m">${'Lots of page content here. '.repeat(20)}</main><p id="sel">Pick this exact requirement paragraph</p>`)
    const range = document.createRange()
    range.selectNodeContents(document.getElementById('sel')!)
    window.getSelection()!.addRange(range)
    const job = extractJobPosting()
    expect(job).toMatchObject({ source: 'selection', text: 'Pick this exact requirement paragraph' })
  })

  it('uses known job-board containers before generic main', () => {
    setPage(`<main>${'sidebar noise '.repeat(30)}<div id="jobDescriptionText">${'Indeed description body. '.repeat(15)}</div></main>`)
    const job = extractJobPosting()
    expect(job.source).toBe('site-selector')
    expect(job.text).not.toContain('sidebar noise')
  })

  it('drops nav/footer chrome in the fallback', () => {
    setPage(`<nav>Home Pricing Login</nav><main>${'Substantive role text. '.repeat(20)}</main><footer>© Cookie policy</footer>`)
    const { text } = extractJobPosting()
    expect(text).not.toMatch(/Pricing|Cookie/)
  })

  it('truncates on a paragraph boundary and reports it', () => {
    const para = 'x'.repeat(95)
    setPage(`<main>${Array.from({ length: 100 }, () => `<p>${para}</p>`).join('')}</main>`)
    const job = extractJobPosting(1000)
    expect(job.truncated).toBe(true)
    expect(job.text.length).toBeLessThanOrEqual(1000)
    expect(job.text.endsWith(para)).toBe(true) // never cuts a paragraph in half
  })

  it('is fully self-contained — survives chrome.scripting serialisation', () => {
    // executeScript({func}) sends fn.toString() into the page and evaluates it with no
    // access to this module's scope. Re-create it exactly that way; any reference to a
    // module-level helper would throw ReferenceError here.
    setPage(`<main><h1>Isolated</h1><p>${'body text '.repeat(40)}</p></main>`)
    const isolated = new Function(`return (${extractJobPosting.toString()})`)() as typeof extractJobPosting
    expect(isolated(6000).text).toContain('Isolated')
  })
})
