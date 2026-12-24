// Pure helpers for the recruiter page — no React, no DOM — so they can be unit tested with `node --test`.

/** "typescript, React ; k8s" -> ["typescript","React","k8s"] (max 10, de-duplicated case-insensitively). */
export function parseSkillList(text) {
  const seen = new Set()
  const out = []
  for (const raw of String(text || '').split(/[,;\n]/)) {
    const skill = raw.trim().slice(0, 40)
    const key = skill.toLowerCase()
    if (skill && !seen.has(key)) {
      seen.add(key)
      out.push(skill)
    }
  }
  return out.slice(0, 10)
}

export function scoreTone(score) {
  if (score >= 80) return { bg: '#dcfce7', color: '#166534', border: '#86efac' }
  if (score >= 60) return { bg: '#fef9c3', color: '#854d0e', border: '#fde047' }
  return { bg: '#fee2e2', color: '#991b1b', border: '#fca5a5' }
}

// Spreadsheet apps execute cells that start with = + - @ as formulas. Résumé-derived text is
// attacker-controlled, so neutralise those cells (CSV injection) before exporting.
function csvCell(value) {
  let s = Array.isArray(value) ? value.join('; ') : String(value ?? '')
  if (/^[=+\-@\t\r]/.test(s)) s = `'${s}`
  return `"${s.replace(/"/g, '""')}"`
}

const CSV_COLUMNS = [
  ['rank', (_, i) => i + 1],
  ['name', (c) => c.name],
  ['title', (c) => c.title],
  ['score', (c) => c.score],
  ['email', (c) => c.email],
  ['linkedin', (c) => c.linkedin_url],
  ['location', (c) => c.location],
  ['years_exp', (c) => c.years_exp],
  ['matched_skills', (c) => c.matched_skills],
  ['missing_skills', (c) => c.missing_skills],
  ['reasoning', (c) => c.reasoning],
  ['source_files', (c) => (c.source_files?.length ? c.source_files : [c.source_file])],
]

export function resultsToCsv(results) {
  const header = CSV_COLUMNS.map(([name]) => name).join(',')
  const rows = (results || []).map((c, i) => CSV_COLUMNS.map(([, get]) => csvCell(get(c, i))).join(','))
  return [header, ...rows].join('\r\n')
}

/** One-line funnel summary shown under the results heading. */
export function describeFunnel(meta) {
  if (!meta) return ''
  const parts = [`Indexed ${meta.total_indexed}`]
  if (meta.filtered_out) parts.push(`filtered out ${meta.filtered_out}`)
  parts.push(`shortlisted ${meta.pre_filtered}`, `ranked ${meta.reranked}`)
  const tail = [meta.cache_hit ? 'cached' : `${(meta.latency_ms / 1000).toFixed(1)}s`, meta.provider]
  return `${parts.join(' → ')} · ${tail.join(' · ')}`
}
