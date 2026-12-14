// Client of the gateway HTTP API (see docs/openapi.json). Streaming uses fetch + SSE parsing
// because EventSource cannot POST a JSON body.
import { authedFetch } from '@/lib/auth'

export interface Citation {
  number: number
  doc_id: string
  text: string
  parent_text: string | null
  score: number
  cited: boolean
  metadata: Record<string, string>
}

export interface Plan {
  original: string
  rewritten: string
  expansions: string[]
  sub_questions: string[]
}

export type ConfidenceLabel = 'low' | 'medium' | 'high'

export interface Sources {
  citations: Citation[]
  confidence: number
  confidence_label: ConfidenceLabel
  grounded: boolean
}

export interface Finding {
  kind: string
  detail: string
  score: number
}

export interface RouteInfo {
  selected: string
  strategy: 'static' | 'content' | 'metric' | 'explicit'
  reason: string
  complexity: number | null
  cascade: string[]
  fallbacks: string[]
}

/** Tokens of one request; all zero when no language model was called. */
export interface Usage {
  estimated_prompt_tokens: number
  input_tokens: number
  output_tokens: number
}

/** How an answer was served from the cache; `model` wrote it for an earlier request. */
export interface CacheInfo {
  kind: 'exact' | 'semantic'
  similarity: number
  model: string
}

export interface AnswerBody {
  answer_id: string
  question: string
  blocked: boolean
  findings: Finding[]
  answer: string
  grounded: boolean
  clarification: boolean
  confidence: number
  confidence_label: ConfidenceLabel
  citations: Citation[]
  plan: Plan
  prompt: string
  conversation_id: string
  model: string
  route: RouteInfo | null
  cache: CacheInfo | null
  usage: Usage
  truncated: boolean
}

export interface DocumentStatus {
  id: string
  filename: string
  doc_id: string
  status: 'queued' | 'processing' | 'indexed' | 'quarantined' | 'failed'
  chunks: number
  error: string | null
}

export interface StreamHandlers {
  plan(plan: Plan): void
  sources(sources: Sources): void
  token(text: string): void
  done(answer: AnswerBody): void
}

export class ApiError extends Error {
  status: number
  retryAfter: number | null

  constructor(message: string, status = 0, retryAfter: number | null = null) {
    super(message)
    this.status = status
    this.retryAfter = retryAfter
  }
}

async function failure(response: Response): Promise<ApiError> {
  let detail = `HTTP ${response.status}`
  try {
    const body = (await response.json()) as { detail?: unknown }
    if (typeof body.detail === 'string') detail = body.detail
  } catch {
    // not JSON: keep the status line
  }
  const wait = Number(response.headers.get('Retry-After'))
  return new ApiError(detail, response.status, wait > 0 ? wait : null)
}

/** Parse `event:` / `data:` blocks; returns the unparsed tail to prepend to the next chunk. */
export function parseSse(buffer: string, emit: (event: string, data: unknown) => void): string {
  const blocks = buffer.replace(/\r\n/g, '\n').split('\n\n')
  const tail = blocks.pop() ?? ''
  for (const block of blocks) {
    let event = 'message'
    const data: string[] = []
    for (const line of block.split('\n')) {
      if (line.startsWith('event:')) event = line.slice(6).trim()
      else if (line.startsWith('data:')) data.push(line.slice(5).trimStart())
    }
    if (data.length) emit(event, JSON.parse(data.join('\n')))
  }
  return tail
}

export async function streamAnswer(
  question: string,
  conversationId: string | null,
  handlers: StreamHandlers,
  signal?: AbortSignal,
): Promise<void> {
  const response = await authedFetch('/v1/answers/stream', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json', Accept: 'text/event-stream' },
    body: JSON.stringify(conversationId ? { question, conversation_id: conversationId } : { question }),
    signal,
  })
  if (!response.ok || !response.body) throw await failure(response)
  const reader = response.body.getReader()
  const decoder = new TextDecoder()
  let buffer = ''
  let finished = false
  const emit = (event: string, data: unknown) => {
    if (event === 'plan') handlers.plan(data as Plan)
    else if (event === 'sources') handlers.sources(data as Sources)
    else if (event === 'token') handlers.token((data as { text: string }).text)
    else if (event === 'done') {
      finished = true
      handlers.done(data as AnswerBody)
    } else if (event === 'error') throw new ApiError((data as { detail: string }).detail)
  }
  for (;;) {
    const { value, done } = await reader.read()
    if (done) break
    buffer = parseSse(buffer + decoder.decode(value, { stream: true }), emit)
  }
  parseSse(buffer + '\n\n', emit)
  if (!finished) throw new ApiError('The answer stream ended early.')
}

export async function uploadDocument(file: File): Promise<DocumentStatus> {
  const form = new FormData()
  form.append('file', file)
  const response = await authedFetch('/v1/documents', { method: 'POST', body: form })
  if (!response.ok) throw await failure(response)
  return (await response.json()) as DocumentStatus
}

export async function documentStatus(id: string): Promise<DocumentStatus> {
  const response = await authedFetch(`/v1/documents/${encodeURIComponent(id)}`)
  if (!response.ok) throw await failure(response)
  return (await response.json()) as DocumentStatus
}

export interface LineageLink {
  number: number
  doc_id: string
  version: string
  content_hash: string
  chunk_hash: string
  passage: string
}

export interface Lineage {
  answer_id: string
  created_at: string | null
  question: string
  prompt: string
  model: string
  policy: string
  cached: boolean
  links: LineageLink[]
  findings: Finding[]
}

export async function answerLineage(answerId: string): Promise<Lineage> {
  const response = await authedFetch(`/v1/answers/${encodeURIComponent(answerId)}/lineage`)
  if (!response.ok) throw await failure(response)
  return (await response.json()) as Lineage
}

// --- compliance reviews (agents) ---

export type ReviewStatus =
  | 'running'
  | 'awaiting_approval'
  | 'completed'
  | 'stopped'
  | 'denied'
  | 'cancelled'
  | 'failed'

export interface ToolCall {
  agent: string
  tool: string
  arguments: Record<string, unknown>
  status: 'running' | 'ok' | 'error' | 'blocked' | 'denied'
  output: string
}

export interface Approval {
  id: string
  review_id: string
  agent: string
  tool: string
  arguments: Record<string, unknown>
  reason: string
  status: 'pending' | 'approved' | 'denied' | 'expired' | 'cancelled'
  decided_by: string | null
}

export interface Review {
  id: string
  question: string
  status: ReviewStatus
  stop_reason: string | null
  answer: string
  error: string
  trail: ToolCall[]
  approvals: Approval[]
  created_at: string
}

async function json<T>(url: string, init?: RequestInit): Promise<T> {
  const response = await authedFetch(url, init)
  if (!response.ok) throw await failure(response)
  return (await response.json()) as T
}

const post = (body: unknown): RequestInit => ({
  method: 'POST',
  headers: { 'Content-Type': 'application/json' },
  body: JSON.stringify(body),
})

export const startReview = (question: string) => json<Review>('/v1/reviews', post({ question }))
export const getReview = (id: string) => json<Review>(`/v1/reviews/${encodeURIComponent(id)}`)
export const pendingApprovals = () => json<Approval[]>('/v1/approvals')
export const decideApproval = (id: string, decision: 'approve' | 'deny', decidedBy: string) =>
  json<Review>(
    `/v1/approvals/${encodeURIComponent(id)}/decision`,
    post({ decision, decided_by: decidedBy }),
  )
