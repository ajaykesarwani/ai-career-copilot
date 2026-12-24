import React, { useState, useRef, useEffect } from 'react'
import { Card, Btn, Input, Textarea, Select, Tabs } from '../components/UI.jsx'
import { api } from '../hooks/useApi.js'
import { describeFunnel, parseSkillList, resultsToCsv, scoreTone } from '../lib/recruiterUtils.js'

function Chip({ children, tone = 'neutral', title }) {
  const tones = {
    neutral: { background: 'var(--surface-2)', color: 'var(--brand)', border: '1px solid var(--border-2)' },
    match: { background: '#dcfce7', color: '#166534', border: '1px solid #86efac' },
    weak: { background: '#fef9c3', color: '#854d0e', border: '1px solid #fde047' },
    miss: { background: '#fff', color: '#991b1b', border: '1px dashed #fca5a5' },
  }
  return (
    <span title={title} style={{ fontSize: '.7rem', padding: '2px 8px', borderRadius: 20, ...tones[tone] }}>
      {children}
    </span>
  )
}

function downloadCsv(results) {
  const blob = new Blob([resultsToCsv(results)], { type: 'text/csv;charset=utf-8' })
  const url = URL.createObjectURL(blob)
  const a = document.createElement('a')
  a.href = url
  a.download = `ranked-candidates-${new Date().toISOString().slice(0, 10)}.csv`
  a.click()
  URL.revokeObjectURL(url)
}

export default function RecruiterSearch() {
  const fileInputRef = useRef(null)

  const [selectedFiles, setSelectedFiles] = useState([])
  const [candidates, setCandidates] = useState([])
  const [uploadStats, setUploadStats] = useState(null)
  const [uploading, setUploading] = useState(false)
  const [uploadError, setUploadError] = useState('')
  const [dragOver, setDragOver] = useState(false)
  const [showUploader, setShowUploader] = useState(false) // add-more-resumes dropzone while a pool exists
  const [appendMode, setAppendMode] = useState(true)
  const rankAbort = useRef(null)
  const [minYears, setMinYears] = useState('')
  const [mustHaveText, setMustHaveText] = useState('')
  const [requirements, setRequirements] = useState(null)

  const [mode, setMode] = useState('query') // 'query' | 'jd'
  const [rankerMode, setRankerMode] = useState('llm') // 'llm' | 'hybrid_no_llm'
  const [query, setQuery] = useState('')
  const [topN, setTopN] = useState(10)
  const [clarifying, setClarifying] = useState(false)
  const [questions, setQuestions] = useState([])
  const [answerText, setAnswerText] = useState('')
  const [enhancedQuery, setEnhancedQuery] = useState('')
  const [searchError, setSearchError] = useState('')

  const [ranking, setRanking] = useState(false)
  const [results, setResults] = useState([])
  const [rankMeta, setRankMeta] = useState(null)

  // The server keeps the pool across page refreshes; restore it instead of pretending it's gone.
  useEffect(() => {
    const ctrl = new AbortController()
    api.getRecruiterPool(ctrl.signal)
      .then((pool) => {
        if (pool.count > 0) {
          setCandidates(pool.candidates || [])
          setUploadStats({ rawCount: pool.count, uniqueCount: pool.count, duplicatesMerged: 0, errors: [], restored: true })
        }
      })
      .catch(() => {})
    return () => ctrl.abort()
  }, [])

  const resetAll = () => {
    setSelectedFiles([])
    setCandidates([])
    setUploadStats(null)
    setUploadError('')
    setMode('query')
    setRankerMode('llm')
    setQuery('')
    setTopN(10)
    setClarifying(false)
    setQuestions([])
    setAnswerText('')
    setEnhancedQuery('')
    setSearchError('')
    setRanking(false)
    setResults([])
    setRankMeta(null)
    setShowUploader(false)
    setAppendMode(true)
    setMinYears('')
    setMustHaveText('')
    setRequirements(null)
    rankAbort.current?.abort()
    if (fileInputRef.current) fileInputRef.current.value = ''
  }

  const handleFileSelection = (fileList) => {
    const files = Array.from(fileList || [])
    if (!files.length) return
    if (files.length > 100) {
      setUploadError('Maximum 100 resumes per upload.')
      return
    }
    setUploadError('')
    setSelectedFiles(files)
  }

  const handleUpload = async () => {
    if (!selectedFiles.length) {
      setUploadError('Select at least one resume file first.')
      return
    }
    setUploadError('')
    setUploading(true)
    setResults([])
    setRankMeta(null)
    setQuestions([])
    setAnswerText('')
    setEnhancedQuery('')
    try {
      const mode = appendMode && candidates.length > 0 ? 'append' : 'replace'
      const data = await api.uploadRecruiterResumes(selectedFiles, { mode })
      setCandidates(data.candidates || [])
      setSelectedFiles([])
      setShowUploader(false)
      if (fileInputRef.current) fileInputRef.current.value = ''
      setUploadStats({
        rawCount: data.raw_count ?? (data.candidates || []).length,
        uniqueCount: data.count ?? (data.candidates || []).length,
        duplicatesMerged: data.duplicates_merged ?? 0,
        errors: Array.isArray(data.errors) ? data.errors : [],
      })
    } catch (e) {
      setUploadError(e.message || 'Upload failed. Please try again.')
    } finally {
      setUploading(false)
    }
  }

  const runRank = async (finalQuery, rankMode = mode, engine = rankerMode) => {
    // A newer search cancels the older one, so a slow earlier response can never overwrite fresher results.
    rankAbort.current?.abort()
    const ctrl = new AbortController()
    rankAbort.current = ctrl
    setRanking(true)
    setSearchError('')
    try {
      const data = await api.rankRecruiterCandidates({
        query: finalQuery,
        topN: Number(topN) || 10,
        mode: rankMode,
        rankerMode: engine,
        minYears: Math.max(0, parseInt(minYears, 10) || 0),
        mustHave: parseSkillList(mustHaveText),
        signal: ctrl.signal,
      })
      if (ctrl.signal.aborted) return
      setResults(Array.isArray(data.results) ? data.results : [])
      setRankMeta(data.meta || null)
      setRequirements(data.requirements || null)
    } catch (e) {
      if (e.name === 'AbortError' && rankAbort.current !== ctrl) return // superseded, not an error
      setSearchError(e.name === 'AbortError' ? 'The request timed out. Try again.' : e.message || 'AI ranking failed. Try again.')
    } finally {
      if (rankAbort.current === ctrl) {
        setRanking(false)
        rankAbort.current = null
      }
    }
  }

  const handleAnalyzeAndRank = async () => {
    const trimmed = query.trim()
    if (!trimmed) {
      setSearchError(mode === 'jd' ? 'Paste a job description first.' : 'Enter a role or candidate search query first.')
      return
    }
    setSearchError('')
    setQuestions([])
    setAnswerText('')
    setEnhancedQuery('')
    setResults([])
    setRankMeta(null)

    if (mode === 'jd' || rankerMode === 'hybrid_no_llm') {
      await runRank(trimmed, mode, rankerMode)
      return
    }

    setClarifying(true)

    try {
      const data = await api.clarifyRecruiterQuery(trimmed)
      if (data.needs_clarification && Array.isArray(data.questions) && data.questions.length > 0) {
        setQuestions(data.questions)
        setClarifying(false)
        return
      }

      const enhanced = (data.enhanced_query || trimmed).trim()
      setEnhancedQuery(enhanced)
      setClarifying(false)
      await runRank(enhanced, 'query')
    } catch (e) {
      setClarifying(false)
      setSearchError(e.message || 'Query analysis failed.')
    }
  }

  const handleConfirmAndSearch = async () => {
    const extra = answerText.trim()
    const combined = extra ? `${query.trim()}\n\nClarifications:\n${extra}` : query.trim()
    await runRank(combined)
  }

  const isBusy = clarifying || ranking

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: '1.25rem', maxWidth: 980 }}>
      <div>
        <h1 style={{ fontSize: '1.4rem', fontWeight: 700, marginBottom: '.25rem' }}>
          Recruiter Candidate Search
        </h1>
        <p style={{ fontSize: '.875rem', color: 'var(--text-2)' }}>
          Upload up to 100 resumes, clarify your hiring query, and rank candidates using deep semantic analysis.
        </p>
      </div>

      {/* Section 1: Upload */}
      <Card>
        <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: '.75rem' }}>
          <div style={{ fontWeight: 600, fontSize: '.95rem' }}>1. Upload Resumes</div>
          {candidates.length > 0 && (
            <div style={{ display: 'flex', alignItems: 'center', gap: '.6rem', flexWrap: 'wrap' }}>
              <span style={{ fontSize: '.85rem', fontWeight: 600, color: '#166534' }}>
                ✅ {candidates.length} unique resume{candidates.length === 1 ? '' : 's'} {uploadStats?.restored ? 'restored from your last session' : 'loaded'}
                {uploadStats?.duplicatesMerged > 0
                  ? ` (${uploadStats.duplicatesMerged} duplicate${uploadStats.duplicatesMerged === 1 ? '' : 's'} merged from ${uploadStats.rawCount})`
                  : ''}
              </span>
              <Btn variant="secondary" size="sm" onClick={() => setShowUploader((v) => !v)} disabled={isBusy || uploading}>
                {showUploader ? 'Cancel' : 'Add more resumes'}
              </Btn>
              <Btn variant="secondary" size="sm" onClick={async () => { await api.clearRecruiterPool().catch(() => {}); resetAll() }} disabled={isBusy || uploading}>
                Clear &amp; start over
              </Btn>
            </div>
          )}
        </div>

        {uploadStats?.errors?.length > 0 && (
          <div
            role="alert"
            style={{
              margin: '0 0 .75rem', padding: '.6rem .85rem', fontSize: '.8rem', lineHeight: 1.5,
              borderRadius: 'var(--radius-sm)', background: '#fffbeb', border: '1px solid #fde68a', color: '#92400e',
            }}
          >
            <strong>
              {uploadStats.errors.length} file{uploadStats.errors.length === 1 ? ' was' : 's were'} skipped:
            </strong>
            <ul style={{ margin: '.3rem 0 0', paddingLeft: '1.1rem' }}>
              {uploadStats.errors.map((e) => (
                <li key={e.filename}>
                  <code>{e.filename}</code> — {e.error}
                </li>
              ))}
            </ul>
          </div>
        )}

        {(candidates.length === 0 || showUploader) && (
          <>
            {candidates.length > 0 && (
              <label style={{ display: 'flex', alignItems: 'center', gap: 6, fontSize: '.8rem', color: 'var(--text-2)', marginBottom: '.6rem' }}>
                <input type="checkbox" checked={appendMode} onChange={(e) => setAppendMode(e.target.checked)} />
                Add to the {candidates.length} loaded resume{candidates.length === 1 ? '' : 's'} (duplicates are merged) instead of replacing them
              </label>
            )}
            <div
              onClick={() => fileInputRef.current?.click()}
              onDragOver={(e) => { e.preventDefault(); setDragOver(true) }}
              onDragLeave={() => setDragOver(false)}
              onDrop={(e) => {
                e.preventDefault()
                setDragOver(false)
                handleFileSelection(e.dataTransfer.files)
              }}
              style={{
                border: `2px dashed ${dragOver ? 'var(--brand)' : 'var(--border-2)'}`,
                borderRadius: 'var(--radius-sm)',
                background: dragOver ? 'var(--surface-2)' : 'var(--surface-1)',
                padding: '1.5rem',
                textAlign: 'center',
                cursor: 'pointer',
                transition: 'all var(--transition)',
              }}
            >
              <input
                ref={fileInputRef}
                type="file"
                multiple
                accept=".pdf,.docx,.doc,.txt"
                style={{ display: 'none' }}
                onChange={(e) => handleFileSelection(e.target.files)}
              />
              <div style={{ fontSize: '1.5rem', marginBottom: '.35rem' }}>📂</div>
              <div style={{ fontWeight: 600, fontSize: '.9rem', color: 'var(--text)' }}>
                {selectedFiles.length > 0
                  ? `${selectedFiles.length} file${selectedFiles.length === 1 ? '' : 's'} selected`
                  : 'Click or drag & drop resumes here'}
              </div>
              <div style={{ fontSize: '.78rem', color: 'var(--text-3)', marginTop: '.25rem' }}>
                PDF, DOCX, or TXT · Max 100 files · Max 10MB each
              </div>
            </div>

            {selectedFiles.length > 0 && (
              <div style={{ marginTop: '.75rem', display: 'flex', flexWrap: 'wrap', gap: 6 }}>
                {selectedFiles.map((f, i) => (
                  <span
                    key={`${f.name}-${i}`}
                    style={{
                      fontSize: '.74rem', padding: '2px 8px', borderRadius: 20,
                      background: 'var(--surface-2)', color: 'var(--text-2)',
                      border: '1px solid var(--border-2)',
                    }}
                  >
                    📄 {f.name}
                  </span>
                ))}
              </div>
            )}

            <div style={{ marginTop: '.85rem' }}>
              <Btn onClick={handleUpload} disabled={uploading || selectedFiles.length === 0}>
                {uploading ? 'Parsing resumes…' : 'Upload Resumes'}
              </Btn>
            </div>
          </>
        )}

        {uploadError && (
          <div style={{ marginTop: '.75rem', fontSize: '.82rem', color: 'var(--danger)' }}>
            {uploadError}
          </div>
        )}
      </Card>

      {/* Section 2: Search (appears after upload) */}
      {candidates.length > 0 && (
        <Card>
          <div style={{ fontWeight: 600, fontSize: '.95rem', marginBottom: '.75rem' }}>
            2. Search &amp; Rank
          </div>

          <div style={{ maxWidth: 340, marginBottom: '.85rem' }}>
            <Tabs
              tabs={[
                { id: 'query', label: 'Search Query' },
                { id: 'jd', label: 'Paste Job Description' },
              ]}
              active={mode}
              onChange={(next) => {
                setMode(next)
                setQuestions([])
                setEnhancedQuery('')
                setSearchError('')
              }}
            />
          </div>

          {mode === 'query' ? (
            <Input
              label="Candidate Search Query"
              placeholder="e.g. Senior Python ML engineer, 5+ yrs, NLP, LLM experience"
              value={query}
              onChange={(e) => setQuery(e.target.value)}
              onKeyDown={(e) => {
                if (e.key === 'Enter' && !isBusy) handleAnalyzeAndRank()
              }}
            />
          ) : (
            <Textarea
              label="Job Description"
              rows={5}
              placeholder="Paste the full job description here — candidates will be pre-filtered and semantically ranked directly against it."
              value={query}
              onChange={(e) => setQuery(e.target.value)}
            />
          )}

          <div style={{ display: 'flex', flexWrap: 'wrap', alignItems: 'flex-end', gap: '.75rem', marginTop: '.85rem' }}>
            <Input
              label="Must-have skills (optional)"
              placeholder="e.g. TypeScript, Kubernetes"
              value={mustHaveText}
              onChange={(e) => setMustHaveText(e.target.value)}
              style={{ width: 250 }}
            />
            <Input
              label="Min. years"
              type="number"
              min="0"
              max="50"
              placeholder="any"
              value={minYears}
              onChange={(e) => setMinYears(e.target.value)}
              style={{ width: 90 }}
            />
          </div>

          <div style={{ display: 'flex', flexWrap: 'wrap', alignItems: 'flex-end', gap: '.75rem', marginTop: '.85rem' }}>
            <Select
              label="Show top:"
              value={topN}
              onChange={(e) => setTopN(Number(e.target.value))}
              style={{ width: 110 }}
            >
              {[5, 10, 15, 20].map((n) => (
                <option key={n} value={n}>{n}</option>
              ))}
            </Select>

            <Select
              label="Ranking engine:"
              value={rankerMode}
              onChange={(e) => setRankerMode(e.target.value)}
              style={{ width: 190 }}
            >
              <option value="llm">LLM Rerank (Gemini/Groq)</option>
              <option value="hybrid_no_llm">Hybrid (No LLM · RRF)</option>
            </Select>

            <Btn onClick={handleAnalyzeAndRank} disabled={isBusy}>
              {clarifying
                ? 'Understanding your search…'
                : ranking
                  ? `Analyzing ${candidates.length} candidates semantically…`
                  : rankerMode === 'hybrid_no_llm'
                    ? 'Rank (No LLM)'
                    : 'Analyze & Rank'}
            </Btn>
          </div>

          {clarifying && (
            <div style={{ marginTop: '.75rem', fontSize: '.84rem', color: 'var(--brand)', fontWeight: 500 }}>
              Understanding your search…
            </div>
          )}

          {ranking && (
            <div role="status" aria-live="polite" style={{ marginTop: '.75rem', fontSize: '.84rem', color: 'var(--brand)', fontWeight: 500 }}>
              Analyzing {candidates.length} candidate{candidates.length === 1 ? '' : 's'} semantically…
            </div>
          )}

          {searchError && (
            <div role="alert" style={{ marginTop: '.75rem', fontSize: '.82rem', color: 'var(--danger)' }}>
              {searchError}
            </div>
          )}

          {/* Clarification questions card */}
          {questions.length > 0 && (
            <div style={{
              marginTop: '1rem', padding: '1rem',
              borderRadius: 'var(--radius-sm)',
              background: 'var(--surface-2)', border: '1px solid var(--border-2)',
              display: 'flex', flexDirection: 'column', gap: '.7rem',
            }}>
              <div style={{ fontWeight: 600, fontSize: '.86rem', color: 'var(--brand)' }}>
                Please clarify a few details to improve ranking:
              </div>
              <ul style={{ margin: 0, paddingLeft: '1.2rem', fontSize: '.85rem', color: 'var(--text-2)', lineHeight: 1.6 }}>
                {questions.map((q, i) => (
                  <li key={i}>{q}</li>
                ))}
              </ul>
              <Textarea
                label="Your answers"
                rows={3}
                placeholder="Type your answers here..."
                value={answerText}
                onChange={(e) => setAnswerText(e.target.value)}
              />
              <div>
                <Btn onClick={handleConfirmAndSearch} disabled={ranking}>
                  {ranking
                    ? `Analyzing ${candidates.length} candidates semantically…`
                    : 'Confirm & Search'}
                </Btn>
              </div>
            </div>
          )}

          {/* Collapsible enhanced profile box */}
          {enhancedQuery && (
            <details
              style={{
                marginTop: '1rem', padding: '.75rem 1rem',
                borderRadius: 'var(--radius-sm)',
                background: 'var(--surface-1)', border: '1px solid var(--border)',
              }}
            >
              <summary style={{ cursor: 'pointer', fontWeight: 600, fontSize: '.84rem', color: 'var(--brand)' }}>
                Enhanced Profile
              </summary>
              <p style={{ marginTop: '.5rem', marginBottom: 0, fontSize: '.84rem', color: 'var(--text-2)', lineHeight: 1.55 }}>
                {enhancedQuery}
              </p>
            </details>
          )}
        </Card>
      )}

      {/* Results section */}
      {results.length > 0 && (
        <Card>
          <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: '1rem', flexWrap: 'wrap', gap: '.5rem' }}>
            <div>
              <div style={{ fontWeight: 600, fontSize: '.95rem' }}>
                3. Top {results.length} Ranked Candidate{results.length === 1 ? '' : 's'}
              </div>
              {rankMeta && (
                <div style={{ fontSize: '.74rem', color: 'var(--text-3)', marginTop: 2 }}>{describeFunnel(rankMeta)}</div>
              )}
              {rankMeta?.degraded && (
                <div role="status" style={{ fontSize: '.74rem', color: '#92400e', marginTop: 2 }}>
                  AI reranking was unavailable, so these results use keyword + semantic matching only.
                </div>
              )}
              {rankMeta?.partial && (
                <div role="status" style={{ fontSize: '.74rem', color: '#92400e', marginTop: 2 }}>
                  AI reranking failed for part of the shortlist; some candidates are ordered by retrieval signals only.
                </div>
              )}
            </div>
            <div style={{ display: 'flex', gap: '.5rem' }}>
              <Btn variant="secondary" size="sm" onClick={() => downloadCsv(results)}>
                Export CSV
              </Btn>
              <Btn variant="secondary" size="sm" onClick={() => { setResults([]); setShowUploader(true) }} disabled={isBusy}>
                Add more resumes
              </Btn>
            </div>
          </div>

          {requirements && (requirements.must_have?.length > 0 || requirements.nice_to_have?.length > 0 || requirements.min_years > 0) && (
            <div style={{ marginBottom: '1rem', padding: '.65rem .85rem', borderRadius: 'var(--radius-sm)', background: 'var(--surface-2)', border: '1px solid var(--border-2)', fontSize: '.78rem', color: 'var(--text-2)' }}>
              <strong>Understood requirements</strong>
              <div style={{ display: 'flex', flexWrap: 'wrap', gap: 4, marginTop: 6, alignItems: 'center' }}>
                {requirements.must_have?.map((t) => <Chip key={`m-${t}`} tone="neutral">{t}</Chip>)}
                {requirements.nice_to_have?.map((t) => <Chip key={`n-${t}`} tone="weak" title="nice to have">{t} (nice)</Chip>)}
                {requirements.min_years > 0 && <span>· {requirements.min_years}+ years</span>}
              </div>
            </div>
          )}

          <div style={{ display: 'flex', flexDirection: 'column', gap: '.85rem' }}>
            {results.map((c, idx) => {
              const badge = scoreTone(c.score)
              return (
                <div
                  key={c.id}
                  style={{
                    padding: '1rem',
                    border: '1px solid var(--border)',
                    borderRadius: 'var(--radius-sm)',
                    background: 'var(--surface-1)',
                  }}
                >
                  <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'flex-start', gap: '1rem' }}>
                    <div>
                      <div style={{ display: 'flex', alignItems: 'center', gap: '.5rem' }}>
                        <span style={{
                          fontWeight: 700, color: 'var(--brand)', fontSize: '.82rem',
                          background: 'var(--surface-2)', border: '1px solid var(--border-2)',
                          padding: '1px 8px', borderRadius: 20,
                        }}>
                          #{idx + 1}
                        </span>
                        <span style={{ fontWeight: 700, fontSize: '.98rem' }}>
                          {c.name || 'Unnamed candidate'}
                        </span>
                      </div>
                      <div style={{ fontSize: '.8rem', color: 'var(--text-2)', marginTop: 3 }}>
                        {c.title || 'Role not detected'}{c.years_exp ? ` · ${c.years_exp} years exp.` : ''}{c.location ? ` · ${c.location}` : ''}
                      </div>
                      {(c.email || c.linkedin_url) && (
                        <div style={{ fontSize: '.76rem', marginTop: 3, display: 'flex', gap: '.75rem', flexWrap: 'wrap' }}>
                          {c.email && <a href={`mailto:${c.email}`} style={{ color: 'var(--brand)' }}>✉ {c.email}</a>}
                          {c.linkedin_url && /^https?:\/\//i.test(c.linkedin_url) && <a href={c.linkedin_url} target="_blank" rel="noopener noreferrer" style={{ color: 'var(--brand)' }}>in LinkedIn</a>}
                        </div>
                      )}
                      {(c.source_files?.length > 0 || c.source_file) && (
                        <div style={{ fontSize: '.74rem', color: 'var(--text-3)', marginTop: 2 }}>
                          📄 {(c.source_files?.length > 0 ? c.source_files : [c.source_file]).join(' · ')}
                        </div>
                      )}
                    </div>

                    <div style={{
                      padding: '.3rem .75rem',
                      borderRadius: 20,
                      fontWeight: 700,
                      fontSize: '.85rem',
                      background: badge.bg,
                      color: badge.color,
                      border: `1px solid ${badge.border}`,
                      whiteSpace: 'nowrap',
                    }}
                      title={c.llm_score != null ? `AI judgement ${c.llm_score} · match signals ${c.retrieval_score}` : `Match signals ${c.retrieval_score ?? c.score}`}
                    >
                      {c.score} / 100
                    </div>
                  </div>

                  {c.reasoning && (
                    <p style={{
                      marginTop: '.65rem', marginBottom: 0,
                      fontSize: '.85rem', lineHeight: 1.55, color: 'var(--text-2)',
                    }}>
                      {c.reasoning}
                    </p>
                  )}

                  {(c.strengths?.length > 0 || c.gaps?.length > 0) && (
                    <div style={{ display: 'flex', gap: '1.25rem', flexWrap: 'wrap', marginTop: '.55rem', fontSize: '.78rem', lineHeight: 1.5 }}>
                      {c.strengths?.length > 0 && <div style={{ color: '#166534' }}>{c.strengths.map((t) => <div key={t}>＋ {t}</div>)}</div>}
                      {c.gaps?.length > 0 && <div style={{ color: '#991b1b' }}>{c.gaps.map((t) => <div key={t}>－ {t}</div>)}</div>}
                    </div>
                  )}

                  {(c.matched_skills?.length > 0 || c.missing_skills?.length > 0) && (
                    <div style={{ display: 'flex', flexWrap: 'wrap', gap: 4, marginTop: '.65rem' }} aria-label="Skill match">
                      {c.matched_skills?.map((t) => (
                        c.claimed_only_skills?.includes(t)
                          ? <Chip key={`w-${t}`} tone="weak" title="Listed in skills, but not demonstrated in role or projects">{t} · listed only</Chip>
                          : <Chip key={`g-${t}`} tone="match" title="Demonstrated in role or projects">✓ {t}</Chip>
                      ))}
                      {c.missing_skills?.map((t) => <Chip key={`x-${t}`} tone="miss" title="Required but not found">✗ {t}</Chip>)}
                    </div>
                  )}

                  {c.skills?.length > 0 && (
                    <div style={{ display: 'flex', flexWrap: 'wrap', gap: 4, marginTop: '.65rem' }}>
                      {c.skills.slice(0, 12).map((s) => (
                        <span
                          key={s}
                          style={{
                            fontSize: '.7rem', padding: '2px 8px', borderRadius: 20,
                            background: 'var(--surface-2)', color: 'var(--brand)',
                            border: '1px solid var(--border-2)',
                          }}
                        >{s}</span>
                      ))}
                    </div>
                  )}
                </div>
              )
            })}
          </div>
        </Card>
      )}
    </div>
  )
}
