import type { ExtractedJob } from './types'

/**
 * Pulls the job description out of the current page.
 *
 * ⚠️  This function is serialised by `chrome.scripting.executeScript({ func })` and
 * re-evaluated inside the page. It therefore MUST be self-contained: no imports
 * used at runtime, no references to module-level constants or helpers. Everything
 * it needs is declared inside its own body. (Type-only imports are erased.)
 *
 * Strategy, highest-precision first:
 *   1. The user's own text selection.
 *   2. schema.org `JobPosting` JSON-LD — published by LinkedIn, Greenhouse, Lever,
 *      Indeed, Workable and most ATSs for Google for Jobs; structured and stable.
 *   3. Known job-board description containers.
 *   4. <main> / <article> / [role=main].
 *   5. <body>.
 * Every DOM-text path drops script/style/nav/etc. — `textContent` on <body>
 * would otherwise include inline JS and CSS, which is what the first version of
 * this extension sent to the ranking model as the "job description".
 */
export function extractJobPosting(maxChars: number = 6000): ExtractedJob {
  const NOISE = 'script,style,noscript,template,svg,nav,header,footer,aside,form,iframe,button,[aria-hidden="true"]'
  const BLOCKS = 'p,div,li,ul,ol,br,h1,h2,h3,h4,h5,h6,tr,section,article,blockquote'
  const SITE_SELECTORS = [
    '.jobs-description__content', // LinkedIn (logged-in)
    '.show-more-less-html__markup', // LinkedIn (public)
    '.description__text', // LinkedIn (public, alt)
    '#jobDescriptionText', // Indeed
    '#content .job__description', // Greenhouse (embedded)
    '#app_body', // Greenhouse (hosted)
    '.posting-page .content', // Lever
    '[data-ui="job-description"]', // Workable
    '[data-testid="job-description"]',
    '[class*="job-description" i]',
    '[id*="job-description" i]',
  ]

  const tidy = (s: string): string =>
    s
      .replace(/\r/g, '')
      .replace(/[\t\u00a0 ]+/g, ' ')
      .replace(/ *\n */g, '\n')
      .replace(/\n{3,}/g, '\n\n')
      .trim()

  /** Visible text of a subtree with block boundaries preserved as newlines. */
  const textOf = (root: Element): string => {
    const clone = root.cloneNode(true) as Element
    clone.querySelectorAll(NOISE).forEach((n) => n.remove())
    clone.querySelectorAll(BLOCKS).forEach((n) => n.append('\n'))
    return tidy(clone.textContent ?? '')
  }

  const htmlToText = (html: string): string => {
    const doc = new DOMParser().parseFromString(html, 'text/html')
    return textOf(doc.body)
  }

  const clip = (text: string): { text: string; truncated: boolean } => {
    if (text.length <= maxChars) return { text, truncated: false }
    const cut = text.slice(0, maxChars)
    const para = cut.lastIndexOf('\n')
    return { text: (para > maxChars * 0.7 ? cut.slice(0, para) : cut).trim(), truncated: true }
  }

  const done = (text: string, source: ExtractedJob['source'], title?: string): ExtractedJob => ({
    ...clip(text),
    source,
    ...(title ? { title } : {}),
  })

  // 1 ── selection
  const selection = (window.getSelection()?.toString() ?? '').trim()
  if (selection.length > 20) return done(tidy(selection), 'selection')

  // 2 ── JSON-LD JobPosting
  const asList = (v: unknown): unknown[] => (Array.isArray(v) ? v : v == null ? [] : [v])
  const str = (v: unknown): string => {
    if (typeof v === 'string') return v.trim()
    if (Array.isArray(v)) return v.map(str).filter(Boolean).join(', ')
    if (v && typeof v === 'object') return str((v as Record<string, unknown>)['name'] ?? '')
    return ''
  }
  const isJobPosting = (n: unknown): n is Record<string, unknown> =>
    !!n &&
    typeof n === 'object' &&
    asList((n as Record<string, unknown>)['@type']).some((t) => String(t).toLowerCase() === 'jobposting')
  const flatten = (n: unknown, out: unknown[] = []): unknown[] => {
    if (Array.isArray(n)) n.forEach((x) => flatten(x, out))
    else if (n && typeof n === 'object') {
      out.push(n)
      flatten((n as Record<string, unknown>)['@graph'], out)
    }
    return out
  }

  for (const script of Array.from(document.querySelectorAll('script[type="application/ld+json"]'))) {
    let data: unknown
    try {
      data = JSON.parse(script.textContent ?? '')
    } catch {
      continue // malformed JSON-LD is common in the wild; skip it, don't fail
    }
    const posting = flatten(data).find(isJobPosting)
    if (!posting) continue

    const p = posting
    const title = str(p['title'])
    const loc = asList(p['jobLocation']).map((l) => {
      const addr = (l as Record<string, unknown> | undefined)?.['address'] as Record<string, unknown> | undefined
      return addr ? [addr['addressLocality'], addr['addressRegion'], addr['addressCountry']].map(str).filter(Boolean).join(', ') : ''
    })
    const description = typeof p['description'] === 'string' ? htmlToText(p['description']) : ''
    const parts = [
      title && `Job title: ${title}`,
      str(p['hiringOrganization']) && `Company: ${str(p['hiringOrganization'])}`,
      loc.filter(Boolean).length && `Location: ${loc.filter(Boolean).join(' | ')}`,
      p['jobLocationType'] === 'TELECOMMUTE' && 'Remote: yes',
      str(p['employmentType']) && `Employment type: ${str(p['employmentType'])}`,
      str(p['skills']) && `Skills: ${str(p['skills'])}`,
      str(p['qualifications']) && `Qualifications: ${str(p['qualifications'])}`,
      str(p['experienceRequirements']) && `Experience: ${str(p['experienceRequirements'])}`,
      str(p['responsibilities']) && `Responsibilities: ${str(p['responsibilities'])}`,
      description,
    ].filter(Boolean) as string[]
    const text = tidy(parts.join('\n'))
    if (text.length > 80) return done(text, 'json-ld', title || undefined)
  }

  // 3 ── known containers (first one with substantive text wins)
  for (const sel of SITE_SELECTORS) {
    let el: Element | null = null
    try {
      el = document.querySelector(sel)
    } catch {
      continue
    }
    if (!el) continue
    const text = textOf(el)
    if (text.length > 200) return done(text, 'site-selector')
  }

  // 4/5 ── generic fallbacks
  const main = document.querySelector('main, article, [role="main"]')
  if (main) {
    const text = textOf(main)
    if (text.length > 200) return done(text, 'main')
  }
  return done(textOf(document.body), 'page')
}
