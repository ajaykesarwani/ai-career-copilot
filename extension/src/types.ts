/** Wire types for POST /api/recruiter/rank. Kept in one place so popup and API client agree. */

export interface RankedCandidate {
  id: string
  name: string
  title: string
  skills: string[]
  years_exp: number
  source_file?: string
  source_files?: string[]
  score: number
  reasoning: string
  /** Optional enrichments from the v2 ranking pipeline; older backends omit them. */
  email?: string
  linkedin_url?: string
  matched_skills?: string[]
  missing_skills?: string[]
  claimed_only_skills?: string[]
  strengths?: string[]
  gaps?: string[]
}

export interface RankMeta {
  total_indexed: number
  pre_filtered: number
  reranked: number
  provider: string
  latency_ms: number
  mode: string
  /** True when both LLM providers failed and the non-LLM hybrid ranker answered instead. */
  degraded?: boolean
  degraded_reason?: string
  /** Some rerank batches failed; affected candidates are ordered by retrieval signals only. */
  partial?: boolean
  cache_hit?: boolean
}

export interface RankResponse {
  results: RankedCandidate[]
  meta?: RankMeta
}

export interface RankRequest {
  query: string
  top_n: number
  mode: 'jd' | 'query'
}

export type JobSource = 'selection' | 'json-ld' | 'site-selector' | 'main' | 'page'

export interface ExtractedJob {
  text: string
  source: JobSource
  title?: string
  truncated: boolean
}
