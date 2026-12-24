/**
 * CodeInsight 前端类型定义 · 冻结
 *
 * 与根目录 `API.md` 配套。契约改动必须先按 `AGENTS.md` 对齐，
 * 同步契约、类型、实现和测试。
 *
 * 约定：
 * - 字段名沿用后端的 snake_case，**不做 camelCase 转换**（少一层映射，少一处错）。
 * - 联合类型用 `as const` 数组 + 派生类型，保证与后端枚举一致。
 */

// ─────────────────────────────────────────────────────────────
// 枚举
// ─────────────────────────────────────────────────────────────

export const SYMBOL_KINDS = [
  'module',
  'class',
  'function',
  'method',
  'property',
  'constant',
] as const
export type SymbolKind = (typeof SYMBOL_KINDS)[number]

export const EDGE_KINDS = [
  'call',
  'inherits',
  'imports',
  'decorator',
  'references',
  'returns',
] as const
export type EdgeKind = (typeof EDGE_KINDS)[number]

/** 关系图默认展开的边（契约 §4.5）。`imports` 是模块级边，默认不画。 */
export const GRAPH_EDGE_KINDS = ['call', 'inherits', 'decorator', 'references'] as const
export type GraphEdgeKind = (typeof GRAPH_EDGE_KINDS)[number]

export const CONCEPT_DEPTHS = ['quick', 'project', 'deep'] as const
export type ConceptDepth = (typeof CONCEPT_DEPTHS)[number]

export const FILE_ROLES = [
  'source',
  'test',
  'vendored',
  'generated',
  'config',
  'doc',
] as const
export type FileRole = (typeof FILE_ROLES)[number]

export const CONCEPT_CATEGORIES = [
  'auth',
  'cache',
  'db',
  'concurrency',
  'async',
  'http',
  'config',
  'pattern',
  'data-structure',
  'security',
  'observability',
  'testing',
  'build',
  'other',
] as const
export type ConceptCategory = (typeof CONCEPT_CATEGORIES)[number]

export const RETRIEVAL_LANES = ['bm25', 'dense', 'symbol', 'concept', 'neighbor'] as const
export type RetrievalLane = (typeof RETRIEVAL_LANES)[number]

export const TOOL_STATUSES = ['running', 'ok', 'error'] as const
export type ToolStatus = (typeof TOOL_STATUSES)[number]

export const INDEX_MODES = ['full', 'incremental'] as const
export type IndexMode = (typeof INDEX_MODES)[number]

export const PROJECT_STATUSES = ['indexing', 'ready', 'failed', 'stale'] as const
export type ProjectStatus = (typeof PROJECT_STATUSES)[number]

// ─────────────────────────────────────────────────────────────
// 通用
// ─────────────────────────────────────────────────────────────

/** 错误响应体。全站只有这一个错误变体（契约 §0.3）。 */
export interface ApiErrorBody {
  error: {
    code: string
    title: string
    hint: string
    detail: string
  }
}

/** 错误码全集。未知 code 按 `internal_error` 兜底，不要白屏。 */
export type ApiErrorCode =
  | 'conversation_busy'
  | 'reading_invalid'
  | 'aborted'
  | 'not_found'
  | 'bad_request'
  | 'project_not_found'
  | 'symbol_not_found'
  | 'concept_not_found'
  | 'not_indexed'
  | 'index_running'
  | 'upstream_error'
  | 'timeout'
  | 'internal_error'

/** 列表响应统一形状（契约 §0.4）。 */
export interface ListResponse<T> {
  items: T[]
  total: number
}

/** 一条指向代码的引用。`path:lineno` 是本项目的核心承诺。 */
export interface Citation {
  target?: CodeReadingContext | null
  source_kind?: 'workspace' | 'index' | null
  content_sha256?: string | null
  index_epoch?: number | null
  head_commit?: string | null
  path: string
  lineno: number
  end_lineno: number
  qualname: string | null
  snippet: string
}

/** 兼容字段：与有效位置对应的原文片段，不代表解释经过语义验证。 */
export interface Fact {
  text: string
  citation: Citation
}

/** 兼容旧记录的解读；新主问答不把无引用文字自动归入此字段。 */
export interface Inference {
  text: string
  confidence: number
}

/** 检索命中或成功读取的材料；读取项无 chunk_id/score。 */
export interface Evidence {
  target?: CodeReadingContext | null
  chunk_id?: number | null
  path: string
  lineno: number
  end_lineno: number
  qualname: string | null
  snippet: string
  score?: number
  lanes: RetrievalLane[]
  concept_ids: string[]
}

/** 关系图上的一条边引用（调用者 / 被调者 / 引用处）。 */
export interface RelationRef {
  target?: CodeReadingContext | null
  qualname: string
  path: string
  lineno: number
  confidence: number
  uncertain?: boolean
  note?: string | null
}

// ─────────────────────────────────────────────────────────────
// 健康检查 / 项目
// ─────────────────────────────────────────────────────────────

export interface HealthResponse {
  runtime_revision?: string
  restart_required?: boolean
  status: string
  version: string
  db_path: string
  db_exists: boolean
  schema_applied: boolean
  projects: number
}

/** `GET /projects` 列表项（契约 §3.2）。 */
export interface ProjectSummary {
  id: number
  name: string
  root_path: string
  head_commit: string | null
  head_branch: string | null
  indexed_at: string | null
  index_epoch: number
  files: number
  symbols: number
  chunks: number
}

/** 本机系统文件夹选择框；取消时路径为 null，不会创建项目。 */
export interface FolderSelectionResponse {
  root_path: string | null
}

/** `POST /projects` 请求体（契约 §3.3）。 */
export interface CreateProjectRequest {
  root_path: string
  ref?: string
  name?: string
}

/** 按原项目 ID 重新定位源码目录并重建索引，保留历史。 */
export interface RelocateProjectRequest {
  root_path: string
}

/** `POST /projects` 响应（202）。 */
export interface CreateProjectResponse {
  id: number
  name: string
  root_path: string
  status: 'indexing'
  head_commit: string | null
  head_branch: string | null
}

export interface RemoveProjectResponse {
  project_id: number
  removed: boolean
  source_deleted: false
}

/** `GET /projects/{id}` 响应（契约 §3.4）。 */
export interface ProjectDetail extends ProjectSummary {
  source_available?: boolean
  index_error?: string | null
  status: ProjectStatus
  edges: number
  concepts: number
  concept_instances: number
}

/** `GET /projects/{id}/overview` 响应（契约 §3.5）。 */
export interface ProjectOverview {
  head_commit?: string | null
  index_epoch?: number
  project_intro?: { text: string; source: CodeReadingContext; kind: string } | null
  exploration_entries?: ExplorationAction[]
  project_id: number
  architecture_summary: string
  languages: Array<{ language: string; files: number; lines: number }>
  frameworks: string[]
  entry_points: EntryPoint[]
  core_modules: CoreModule[]
  dependencies: Dependency[]
  stats: ProjectStats
}

export interface EntryPoint {
  kind: 'file' | 'console_script' | 'framework_app'
  target: string
  source_path: string | null
  doc: string | null
}

export interface CoreModule {
  qualname: string
  path: string
  responsibility: string | null
  docstring: string | null
  is_core: boolean
  out_degree: number
  in_degree: number
}

export interface Dependency {
  name: string
  version: string
  source: 'pyproject' | 'requirements' | 'import'
  declared: boolean
}

export interface ProjectStats {
  files: number
  python_files: number
  symbols: number
  edges: number
  concepts: number
  flows: number
}

/** `GET /projects/{id}/files` 返回裸数组（契约 §3.6）。 */
export interface FileEntry {
  source_kind?: 'workspace' | 'index'
  workspace_scan_truncated?: boolean
  workspace_unavailable?: boolean
  path: string
  language: string
  role: FileRole
  content_sha256: string
  size_bytes: number
  line_count: number
  symbol_count: number
}

// ─────────────────────────────────────────────────────────────
// 符号
// ─────────────────────────────────────────────────────────────

/** 符号列表项与详情共用的字段（契约 §4.1 / §4.2）。 */
export interface SymbolBase {
  target?: CodeReadingContext | null
  id: number
  qualname: string
  name: string
  kind: SymbolKind
  path: string
  lineno: number
  end_lineno: number
  header: string | null
  docstring: string | null
  n_lines: number
  is_async: boolean
  is_private: boolean
  is_dunder: boolean
  in_degree: number
  out_degree: number
  concept_ids: string[]
}

export interface SymbolListItem extends SymbolBase {}

export interface SymbolDetail extends SymbolBase {
  callers: RelationRef[]
  callees: RelationRef[]
  references: RelationRef[]
  source: string
  /** 同名多义时为 true（契约 §4.2）。 */
  ambiguous?: boolean
  alternatives?: Array<{ qualname: string; path: string; lineno: number }>
}

/** `GET .../symbols` 查询参数（契约 §4.1）。 */
export interface SymbolQuery {
  q?: string
  kind?: SymbolKind
  path?: string
  limit?: number
  offset?: number
}

/** `GET .../callers` / `callees` 响应（契约 §4.3）。 */
export interface RelationListResponse extends ListResponse<RelationRef> {}

// ─────────────────────────────────────────────────────────────
// 关系图（契约 §4.5）
// ─────────────────────────────────────────────────────────────

export interface GraphNode {
  target?: CodeReadingContext | null
  id: number
  qualname: string
  name: string
  kind: SymbolKind
  path: string
  lineno: number
  end_lineno: number
  is_async: boolean
  is_private: boolean
  in_degree: number
  out_degree: number
  /** 该符号命中的概念——节点上的概念标签就靠它（源文档 §2.2）。 */
  concept_ids: string[]
  /** 距中心的跳数；概览图为 null。 */
  depth: number | null
}

export interface GraphEdge {
  src: number
  dst: number
  kind: EdgeKind
  lineno: number | null
  confidence: number
  /** `confidence < 1`：动态调用等静态分析定不了的关系。 */
  uncertain: boolean
}

export interface GraphResponse {
  mode: 'focus' | 'overview'
  center: { qualname: string; path: string; lineno: number } | null
  depth: number | null
  kinds: EdgeKind[]
  nodes: GraphNode[]
  edges: GraphEdge[]
  /** 有节点因上限未返回；前端必须显式提示。 */
  truncated: boolean
}

export interface GraphQuery {
  qualname?: string
  depth?: number
  max_nodes?: number
  kinds?: EdgeKind[]
}

// ─────────────────────────────────────────────────────────────
// 流程
// ─────────────────────────────────────────────────────────────

export interface FlowStep {
  target?: CodeReadingContext | null
  ordinal: number
  qualname: string | null
  path: string | null
  lineno: number | null
  note: string | null
}

export interface Flow {
  basis?: 'static_candidate'
  edges?: Array<{ source: number; target: number; kind: 'call'; uncertain: boolean; confidence: number }>
  effect_candidates?: Array<{ dst_name: string; confidence: number }>
  id: number
  name: string
  description: string | null
  entry_qualname: string | null
  steps: FlowStep[]
}

// ─────────────────────────────────────────────────────────────
// 知识层
// ─────────────────────────────────────────────────────────────

export interface ConceptListItem {
  concept_id: string
  name: string
  category: ConceptCategory
  summary: string
  instance_count: number
  first_instance_path: string | null
}

export interface ConceptDetail {
  learning_targets?: LearningTarget[]
  concept_id: string
  name: string
  category: ConceptCategory
  summary: string
  principles: string | null
  tradeoffs: string | null
  alternatives: string | null
  references: string[]
  instance_count: number
  instance_paths: string[]
}

export interface ConceptInstance {
  target?: CodeReadingContext | null
  id: number
  concept_id: string
  path: string
  lineno: number
  qualname: string | null
  symbol_id: number | null
  /** 命中了哪条检测规则——前端必须显示它。 */
  evidence: string
  confidence: number
  snippet: string
}

/** `POST .../explain` 请求体（契约 §6.4）。 */
export interface ExplainConceptRequest {
  depth: ConceptDepth
}

export interface ConceptExplanation {
  learning_targets?: LearningTarget[]
  error?: string | null
  concept_id: string
  depth: ConceptDepth
  summary: string
  facts: Fact[]
  inferences: Inference[]
  instances: ConceptInstance[]
  /** `quick` 级恒为 false（不调 LLM）。 */
  llm_used: boolean
}

// ─────────────────────────────────────────────────────────────
// 变更
// ─────────────────────────────────────────────────────────────

export type SymbolChangeKind =
  | 'added'
  | 'removed'
  | 'signature_changed'
  | 'body_changed'
  | 'docstring_changed'
  | 'moved'

export interface ChangedFile {
  path: string
  status: 'A' | 'M' | 'D' | 'R'
  changed_symbols?: number
}

export interface ChangedSymbol {
  target?: CodeReadingContext | null
  qualname: string
  path: string
  lineno: number
  change: SymbolChangeKind
}

export interface TestOutcome {
  nodeid: string
  outcome: 'passed' | 'failed' | 'skipped' | 'error'
  duration_s: number | null
}

export interface StaleDesignDecision {
  doc_id: string
  title: string
  reason: string
}

/** `GET /projects/{id}/changes` 响应（契约 §7.1）。 */
export interface ChangesResponse {
  since: string | null
  head: string | null
  summary: string
  files: {
    added: ChangedFile[]
    modified: ChangedFile[]
    deleted: ChangedFile[]
  }
  changed_symbols: ChangedSymbol[]
  impacted: {
    modules: string[]
    symbols: Array<{ qualname: string; path: string; lineno: number }>
    concept_ids: string[]
  }
  tests: TestOutcome[]
  stale_design_decisions: StaleDesignDecision[]
}

/** 时间线的一格（契约 §7.2）。全量索引不知道逐状态文件数时为 null，不要当 0。 */
export interface TimelineItem {
  id: string
  kind: 'index' | 'change'
  mode: IndexMode | null
  ok: boolean
  at: string | null
  base_commit: string | null
  head_commit: string | null
  summary: string
  files: {
    added: number | null
    modified: number | null
    deleted: number | null
    total: number
  }
  symbols_changed: number | null
  symbols_added: number | null
  symbols_removed: number | null
  files_total: number | null
  source: string | null
  stale_design_decisions: Array<{ doc_id: string; title: string }>
}

/** `GET /projects/{id}/timeline` 响应（契约 §7.2）。 */
export interface TimelineResponse {
  head: string | null
  total: number
  items: TimelineItem[]
}

// ─────────────────────────────────────────────────────────────
// 问答
// ─────────────────────────────────────────────────────────────

export interface QueryRequest {
  action_origin?: ActionOrigin
  request_id?: string
  project_id: number
  question: string
  /** 带同一个值 = 连续追问。 */
  conversation_id?: string
  reading_context?: ReadingContext
  /** 输入区联网开关；false 时本次不注册联网工具，缺省按本地联网设置。 */
  web_enabled?: boolean
  /** 输入区开发模式开关；true 时本轮强制生成待批准的执行任务。 */
  dev_mode?: boolean
}

/** `POST /query` 响应（契约 §8.1）。 */
export interface AnswerEvidenceReview {
  status: 'verified' | 'partial' | 'knowledge' | 'unverified' | 'no_match' | 'unavailable'
  message: string
  checks: Array<{ tool: string; status: 'matched' | 'no_match' | 'unavailable'; target: string }>
  unverified_citations: string[]
  source_version: { project_id: number; head_commit: string | null; index_epoch: number } | null
  followup_from?: string | null
}

export interface AnswerEvidenceMetadata {
  raw_text?: string
  response_kind?: 'answer' | 'rephrase' | 'clarification'
  evidence_review?: AnswerEvidenceReview | null
}

export interface QueryResponse extends KnowledgeAnswerMetadata, AnswerEvidenceMetadata {
  conversation_id?: string
  request_id?: string
  source_head_commit?: string | null
  text: string
  facts: Fact[]
  inferences: Inference[]
  citations: Citation[]
  tools_used: string[]
  /** 旧客户端兼容；新回答不因缺少引用置真，不用于整篇评级。 */
  abstained: boolean
  abstention_reason: string
  /** 尚未生成完整最终答案，不能当成正常完成；包括显式轮次限额或模型空输出。 */
  incomplete: boolean
  evidence: Evidence[]
  /** 编排执行元数据（契约 §16.2）。仅识别为开发任务时有值。 */
  execution?: ExecutionMetadata | null
}

// ─────────────────────────────────────────────────────────────
// SSE 事件（契约 §8.3）
// ─────────────────────────────────────────────────────────────

export interface SseMetaEvent {
  request_id?: string
  task_id: string
  conversation_id: string
  model: string
  tools: string[]
  /** 执行器可用（契约 §16.1）：false 时前端不展示开发任务相关 UI。 */
  execution_enabled?: boolean
}

export interface SseDeltaEvent {
  text: string
}

/** 工具调用轮的过渡说明：从正式正文移出，作为可回看的查阅说明。 */
export interface SseCommentaryEvent {
  text: string
}

export interface SseToolEvent {
  name: string
  status: ToolStatus
  summary: string
}

export interface SseEvidenceEvent {
  target?: CodeReadingContext | null
  source_kind?: 'workspace' | 'index' | null
  content_sha256?: string | null
  head_commit?: string | null
  index_epoch?: number | null
  path: string
  lineno: number
  end_lineno: number
  qualname: string | null
  snippet: string
  lanes: RetrievalLane[]
  concepts: string[]
}

export interface SseAnswerEvent extends KnowledgeAnswerMetadata, AnswerEvidenceMetadata {
  tools_used?: string[]
  evidence?: Evidence[]
  source_head_commit?: string | null
  text?: string
  facts: Fact[]
  inferences: Inference[]
  citations: Citation[]
  /** 旧客户端兼容；新回答不因缺少引用置真，不用于整篇评级。 */
  abstained: boolean
  reason: string
  /** 尚未生成完整最终答案；与 abstained 是两回事。 */
  incomplete: boolean
  /** 编排执行元数据（契约 §16.2）。仅识别为开发任务时有值。 */
  execution?: ExecutionMetadata | null
}

export interface SseErrorEvent {
  code: ApiErrorCode
  title: string
  hint: string
}

export interface SseDoneEvent {
  /** 旧客户端兼容；新回答不因缺少引用置真，不用于整篇评级。 */
  abstained: boolean
  reason: string
}

/** SSE 事件名全集（契约 §8.3）。 */
export type SseEventName =
  | 'meta'
  | 'delta'
  | 'commentary'
  | 'tool'
  | 'evidence'
  | 'answer'
  | 'error'
  | 'done'

/** 事件名 → data 形状的映射。 */
export interface SseEventMap {
  meta: SseMetaEvent
  delta: SseDeltaEvent
  commentary: SseCommentaryEvent
  tool: SseToolEvent
  evidence: SseEvidenceEvent
  answer: SseAnswerEvent
  error: SseErrorEvent
  done: SseDoneEvent
}

export type SseEvent = {
  [K in SseEventName]: { event: K; data: SseEventMap[K] }
}[SseEventName]

/** 请求 0001 的知识扩展；知识来源不能当作项目 Citation。 */
export interface KnowledgeReadingContext {
  kind: 'knowledge'
  topic_id: string
  section_id?: string | null
  version: string
  title?: string
  section_title?: string | null
  selection?: { ranges: Array<{ section_id: string; start_offset: number; end_offset: number }> }
  preview?: string
}
export interface CodeReadingContext {
  source_kind?: 'workspace' | 'index'
  index_epoch?: number
  kind: 'code'
  project_id: number
  path: string
  lineno: number
  end_lineno?: number
  head_commit?: string | null
  content_sha256?: string
  selection?: { start_column: number; end_column: number }
  preview?: string
}

export interface Conversation {
  exploration_state?: ExplorationState
  id: string
  project_id: number
  project_name: string
  title: string
  pinned: boolean
  archived: boolean
  unread: boolean
  status: string | null
  task_id: string | null
  updated_at: string
  snippet?: string
  match_request_id?: string
}
export interface ConversationTurn {
  request_id: string
  task_id: string | null
  question: string
  reading_context: ReadingContext | null
  status: string
  legacy: boolean
  created_at: string
  answer: Omit<Partial<SseAnswerEvent>, 'evidence'> & {
    text?: string
    error?: { code: string; title: string; hint: string }
    tools?: SseToolEvent[]
    evidence?: Array<SseEvidenceEvent & { concept_ids?: string[] }>
  }
}
export interface Page<T> { items: T[]; next_cursor: number | null }
export type ReadingContext = KnowledgeReadingContext | CodeReadingContext
export interface KnowledgeAsset {
  id: string
  topic_id: string
  section_id: string
  title: string
  description: string
  width: number
  height: number
  author: string
  license: string
  source_ids: string[]
  sha256: string
  href: string
  media_type: string
}
export interface KnowledgeTopic {
  id: string
  title: string
  summary: string
  group: string
  version: string
  body: string
  sections: Array<{ id: string; title: string; content: string }>
  concept_ids: string[]
  sources: KnowledgeSource[]
  prerequisite_targets: LearningTarget[]
  related_targets: LearningTarget[]
  learning_targets: LearningTarget[]
  dialect: string | null
  assets?: KnowledgeAsset[]
  /** 统一知识库条目类型：textbook=内置教材，topic=项目专题，reference=参考资料。 */
  kind?: 'textbook' | 'topic' | 'reference'
  source_type?: string
  source_url?: string
  project_id?: number | null
  head_commit?: string | null
  index_epoch?: number | null
  metadata?: Record<string, unknown>
  created_at?: string
  updated_at?: string
}
export interface KnowledgeTree {
  version: string
  groups: Array<{
    title: string
    kind?: string
    topics: Array<{ id: string; title: string; summary: string; version: string; href: string; kind?: string; source_type?: string; source_url?: string; project_id?: number | null }>
  }>
}
export interface KnowledgeItemSummary {
  id: string
  title: string
  summary: string
  kind: 'topic' | 'reference'
  version: string
  href: string
  source_type: string
  source_url: string
  project_id: number | null
  head_commit?: string | null
  index_epoch?: number | null
  metadata?: Record<string, unknown>
  section_count?: number
  updated_at?: string
  created_at?: string
}
export interface KnowledgeLibraryData {
  version: string
  textbooks: Array<{ title: string; kind?: string; topics: KnowledgeTree['groups'][number]['topics'] }>
  topics: KnowledgeItemSummary[]
  references: KnowledgeItemSummary[]
}
export interface KnowledgeSearch {
  items: KnowledgeHit[]
  total: number
  version: string
}
export interface LearningTarget {
  topic_id: string
  section_id: string | null
  /** 章节可读标题（如「跟着例子理解」）；`section_id` 是内部锚点，不给人看。 */
  section_title?: string | null
  title: string
  version: string
  href: string
}
export interface KnowledgeSource {
  id: string
  title: string
  author: string
  url: string
  version: string
  license: string
  license_url: string
  retrieved_at: string
  sha256: string
  modifications: string
}
export interface KnowledgeHit {
  target: LearningTarget
  /** 章节原文（注入模型上下文用，保留 Markdown）。 */
  snippet: string
  /** 给界面看的纯文本摘要（无 Markdown 标记）。 */
  summary?: string
  score: number
  sources: KnowledgeSource[]
  kind?: 'textbook' | 'topic' | 'reference'
  source_type?: string
  source_url?: string
  project_id?: number | null
}
/** 联网搜索 / 读页返回的外部来源；与项目代码引用分开放。 */
export interface WebSource {
  title: string
  url: string
  snippet?: string
  summary?: string
  site_name?: string
  site_icon?: string
  date?: string | null
  authority?: number | null
  rerank_score?: number | null
  source?: string
  page_id?: number | null
  fetched_at?: string | null
}
export interface KnowledgeLink extends LearningTarget {
  kind?: 'textbook' | 'topic' | 'reference' | string
  summary?: string
  source_type?: string
}
// ─────────────────────────────────────────────────────────────
// 编排执行（契约 §16，请求 0018）
// ─────────────────────────────────────────────────────────────

/** 执行计划（批准卡的内容）。 */
export interface ExecutionPlan {
  intent: string
  files: string[]
  approach: string
  risks: string[]
}

export const EXECUTION_STATUSES = [
  'planned',
  'executing',
  'review',
  'merged',
  'rejected',
  'aborted',
  'failed',
] as const
export type ExecutionStatus = (typeof EXECUTION_STATUSES)[number]

/** 一次 diff 的汇总（全部来自 git 事实）。 */
export interface DiffSummary {
  files_changed: number
  insertions: number
  deletions: number
  files: Array<{ path: string; status: string; add: number; del: number }>
}

/** 执行进度的一帧（驱动器回流）。 */
export interface ExecutionProgress {
  kind: string
  tool: string
  file: string | null
  detail: string
}

/** 变更学习卡（merged 后生成；全部来自增量索引的 change_record）。 */
export interface ChangeLearningCard {
  facts: Fact[]
  impacted: { modules: string[]; symbols: Array<{ qualname: string; path: string; lineno: number }> }
  concept_ids: string[]
}

/** answer.execution 元数据（契约 §16.2；旧客户端忽略）。 */
export interface ExecutionMetadata {
  task_id: string
  status: ExecutionStatus
  plan: ExecutionPlan
  progress: ExecutionProgress[]
  diff_summary: DiffSummary | null
  change_card: ChangeLearningCard | null
  summary: string
  /** 自动合入停在 review 时的降级原因（计划外改动/工作区不干净/合入失败）。 */
  auto_merge_note?: string | null
  error?: string | null
}

export interface KnowledgeAnswerMetadata {
  commentary?: string[]
  cognition?: string
  reply_model_id?: string
  exploration?: ExplorationResult | null
  knowledge_sources?: KnowledgeHit[]
  learning_entries?: LearningTarget[]
  learning_targets?: LearningTarget[]
  web_sources?: WebSource[]
  /** 按当前问题语义关联的知识库资料（阅读入口，不是回答证据）。 */
  knowledge_links?: KnowledgeLink[]
  reading_status?: string
  knowledge_error?: string | null
}

export interface ActionOrigin {
  kind: 'answer' | 'overview'
  action_id: string
  index_epoch: number
  request_id?: string
}
export interface ExplorationAction {
  dependency?: 'index' | 'source' | 'knowledge' | 'none'
  id: string
  kind: 'follow_up' | 'code' | 'knowledge' | 'graph' | 'timeline'
  label: string
  reason: string
  question: string
  target: (ReadingContext & { qualname?: string | null; href?: string }) | null
}
export interface ExplorationResult {
  origin?: ActionOrigin
  project_id: number
  head_commit: string | null
  index_epoch: number
  takeaways: string[]
  actions: ExplorationAction[]
  flow: { title: string; nodes: Array<{ id: string; label: string; role: string; target: CodeReadingContext & { qualname?: string | null } }>; edges: Array<{ source: string; target: string; kind: string; uncertain: boolean }> } | null
}
export interface ExplorationState {
  current_question?: string
  target?: ReadingContext | null
  head_commit?: string | null
  index_epoch?: number
  stale?: boolean
  items?: Array<{ text: string; request_id: string; target?: ReadingContext | null }>
}

// ─── 模型设置 ─────────────────────────────────────────────────

export type ModelProtocol = 'openai' | 'anthropic'

/** 供应商下的一个模型型号。 */
export interface ProviderModel {
  id: string
  name: string
  model: string
  active?: boolean
}

/** 一个供应商（协议/地址/密钥），可携带多个模型型号。 */
export interface ModelProvider {
  id: string
  name: string
  protocol: ModelProtocol
  base_url: string
  /** 后端只回是否已保存 Key，明文永不下发。 */
  api_key_set: boolean
  timeout_s: number
  models: ProviderModel[]
}

export interface ActiveModel {
  provider_id: string
  model_id: string
}

export interface ModelSettings {
  providers: ModelProvider[]
  active: ActiveModel | null
  reply?: ActiveModel | null
  active_source?: 'profile' | 'env' | 'none'
  reply_source?: 'profile' | 'follow'
  env_fallback: {
    available: boolean
    protocol: ModelProtocol
    base_url: string
    model: string
  }
}

export interface ProviderModelInput {
  id?: string
  name?: string
  model: string
}

export interface ProviderInput {
  id?: string
  name?: string
  protocol: ModelProtocol
  base_url: string
  /** 省略或空串 = 沿用已保存 Key。 */
  api_key?: string
  clear_api_key?: boolean
  timeout_s?: number
  models: ProviderModelInput[]
}

export interface ModelSettingsRequest {
  providers: ProviderInput[]
  active: ActiveModel | null
  /** 可选的主对话模型；null/省略表示跟随项目认知模型。 */
  reply?: ActiveModel | null
}

export interface ModelTestRequest {
  id?: string
  protocol: ModelProtocol
  base_url: string
  model: string
  api_key?: string
  timeout_s?: number
}

export interface ModelTestResult {
  ok: boolean
  reply?: string
  model_id?: string
  elapsed_ms: number
  error?: string
}

export interface ModelDiscoverRequest {
  id?: string
  protocol: ModelProtocol
  base_url: string
  api_key?: string
  timeout_s?: number
}

export interface ModelDiscoverResult {
  ok: boolean
  models?: string[]
  count?: number
  elapsed_ms: number
  error?: string
}

// ─── 联网服务与网页材料 ─────────────────────────────────────────

export interface WebSettings {
  enabled: boolean
  reuse_deepseek_key: boolean
  base_url: string
  timeout_s: number
  api_key_set: boolean
  key_source: 'dedicated' | 'model' | 'env' | 'missing' | string
  available: boolean
}

export interface WebSettingsRequest {
  enabled?: boolean
  api_key?: string
  clear_api_key?: boolean
  reuse_deepseek_key?: boolean
  base_url?: string
  timeout_s?: number
}

export interface WebTestRequest {
  api_key?: string
  reuse_deepseek_key?: boolean
  base_url?: string
  timeout_s?: number
}

export interface WebTestResult {
  ok: boolean
  source?: string
  results?: number
  elapsed_ms: number
  code?: string
  error?: string
}

export interface WebPage {
  id?: number | null
  url: string
  title: string
  content: string
  summary: string
  site_name?: string
  published_at?: string | null
  metadata?: Record<string, unknown>
  fetched_at?: string | null
}

export interface OpenWebPageResult {
  page: WebPage
  fetched: boolean
  error: string | null
  code: string | null
}

export interface WebSaveResult {
  topic: KnowledgeTopic
  has_content: boolean
  fetched: boolean
  error: string | null
}

// ─── 用户认知记录 ─────────────────────────────────────────────

export interface CognitionRecord {
  id: number
  project_id: number | null
  category: string
  category_label?: string
  key: string
  summary: string
  detail: string
  evidence?: unknown[]
  metadata?: Record<string, unknown>
  weight?: number
  created_at?: string
  updated_at?: string
  score?: number
}

export interface CognitionList {
  items: CognitionRecord[]
  total: number
  categories: Array<{ id: string; label: string }>
  preference_summary?: string
}
