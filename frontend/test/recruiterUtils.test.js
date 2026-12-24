import test from 'node:test'
import assert from 'node:assert/strict'
import { describeFunnel, parseSkillList, resultsToCsv, scoreTone } from '../src/lib/recruiterUtils.js'

test('parseSkillList splits, trims, dedupes case-insensitively and caps', () => {
  assert.deepEqual(parseSkillList(' TypeScript, react ;K8s\nreact, '), ['TypeScript', 'react', 'K8s'])
  assert.deepEqual(parseSkillList(''), [])
  assert.deepEqual(parseSkillList(undefined), [])
  assert.equal(parseSkillList(Array.from({ length: 15 }, (_, i) => `s${i}`).join(',')).length, 10)
  assert.equal(parseSkillList('x'.repeat(100))[0].length, 40)
})

test('scoreTone buckets', () => {
  assert.equal(scoreTone(95).color, '#166534')
  assert.equal(scoreTone(60).color, '#854d0e')
  assert.equal(scoreTone(10).color, '#991b1b')
})

test('CSV: header, quoting, arrays and rank', () => {
  const csv = resultsToCsv([{ name: 'Ada "The" Lovelace', title: 'Eng, Senior', score: 91, matched_skills: ['a', 'b'], source_file: 'a.pdf' }])
  const [header, row] = csv.split('\r\n')
  assert.match(header, /^rank,name,title,score,email/)
  assert.ok(row.startsWith('"1","Ada ""The"" Lovelace","Eng, Senior","91"'))
  assert.ok(row.includes('"a; b"') && row.includes('"a.pdf"'))
})

test('CSV neutralises spreadsheet formula injection from résumé-derived text', () => {
  const csv = resultsToCsv([{ name: '=HYPERLINK("http://evil","x")', title: '+cmd|calc', reasoning: '@SUM(A1)', score: 1 }])
  const row = csv.split('\r\n')[1]
  assert.ok(row.includes(`"'=HYPERLINK(""http://evil"",""x"")"`))
  assert.ok(row.includes(`"'+cmd|calc"`) && row.includes(`"'@SUM(A1)"`))
})

test('CSV of nothing is just a header', () => {
  assert.equal(resultsToCsv([]).split('\r\n').length, 1)
})

test('describeFunnel', () => {
  assert.equal(describeFunnel(null), '')
  assert.equal(
    describeFunnel({ total_indexed: 50, filtered_out: 10, pre_filtered: 20, reranked: 10, latency_ms: 2300, provider: 'groq' }),
    'Indexed 50 → filtered out 10 → shortlisted 20 → ranked 10 · 2.3s · groq',
  )
  assert.match(describeFunnel({ total_indexed: 5, pre_filtered: 5, reranked: 5, cache_hit: true, provider: 'x' }), /cached/)
})
