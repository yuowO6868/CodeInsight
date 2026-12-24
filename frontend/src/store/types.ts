/**
 * 前端状态类型总集（组织法抄织忆：一个项目一个 `types.ts` 集中放）。
 * 与后端交换的形状一律用 `../api/types.ts` 的冻结类型，这里只放**前端视图状态**。
 */
import type {
  Citation,
  Fact,
  Inference,
  RetrievalLane,
  ToolStatus,
  LearningTarget,
  KnowledgeHit,
  ReadingContext,
} from '../api/types'

// ─── 对话 ─────────────────────────────────────────────────────

/** 工具时间线的一行（SSE `tool` 事件的投影）。 */
export interface ToolTimelineItem {
  name: string
  status: ToolStatus
  summary: string
}

/** 右栏证据面板的一格。SSE `evidence` 事件与非流式 `evidence[]` 统一到这里。 */
export interface PanelEvidence {
  target?: import('../api/types').CodeReadingContext | null
  source_kind?: 'workspace' | 'index' | null
  content_sha256?: string | null
  index_epoch?: number | null
  head_commit?: string | null
  path: string
  lineno: number
  end_lineno: number
  qualname: string | null
  snippet: string
  lanes: RetrievalLane[]
  concepts: string[]
  score?: number
}

export interface ChatMessage {
  rawText?: string
  responseKind?: 'answer' | 'rephrase' | 'clarification'
  evidenceReview?: import('../api/types').AnswerEvidenceReview | null
  exploration?: import('../api/types').ExplorationResult | null
  id: string
  role: 'user' | 'assistant'
  text: string
  streaming?: boolean
  timestamp: string
  readingContext?: ReadingContext | null
  requestId?: string
  legacy?: boolean
  sourceHeadCommit?: string | null
  /** 出错时渲染错误卡而不是气泡（code 见契约 §0.3）。 */
  error?: { code: string; title: string; hint: string }
  /** 旧分类字段保持可读，正文不依赖其分类结果（ADR 0040）。 */
  facts?: Fact[]
  inferences?: Inference[]
  citations?: Citation[]
  abstained?: boolean
  /** 尚未完成；独立于旧 abstained 字段，不表示检索无命中。 */
  incomplete?: boolean
  abstentionReason?: string
  /** 本轮的工具时间线（边流边长）。 */
  tools?: ToolTimelineItem[]
  /** 工具调用轮的过渡说明，与正式正文分开展示。 */
  commentary?: string[]
  /** 第一阶段项目认知 Agent 产出的内部材料，不进入正式正文。 */
  cognition?: string
  /** 本轮积累的证据（边流边长，右栏实时渲染）。 */
  evidence?: PanelEvidence[]
  knowledgeSources?: KnowledgeHit[]
  learningEntries?: LearningTarget[]
  learningTargets?: LearningTarget[]
  webSources?: import('../api/types').WebSource[]
  knowledgeLinks?: import('../api/types').KnowledgeLink[]
  knowledgeError?: string | null
  /** 编排执行元数据（契约 §16.2）。识别为开发任务时非空，渲染 ExecutionCard。 */
  execution?: import('../api/types').ExecutionMetadata | null
}

export interface ChatStore {
  forgetProject: (pid: number) => void
  updateExecution: (pid: number, cid: string, messageId: string, next: import('../api/types').ExecutionMetadata) => void
  projectId: number | null
  currentTitle: string
  currentArchived: boolean
  listLoading: boolean
  draft: string
  error: string
  loading: boolean
  conversations: import('../api/types').Conversation[]
  nextCursor: number | null
  turnsCursor: number | null
  taskId: string | null
  search: string
  allProjects: boolean
  archived: boolean
  find: string
  focusRequest: string | null
  setDraft: (value: string) => void
  setFind: (value: string) => void
  refreshConversations: (more?: boolean, silent?: boolean) => Promise<void>
  searchConversations: (query: string, all?: boolean, archived?: boolean) => void
  openConversation: (pid: number, cid: string, focusRequest?: string) => Promise<void>
  newConversation: (pid: number) => Promise<void>
  clearActiveConversation: () => void
  forgetConversation: (pid: number, cid: string) => Promise<void>
  updateConversation: (cid: string, patch: Record<string, unknown>, pid?: number) => Promise<void>
  loadMore: () => Promise<void>
  pollRunning: () => Promise<void>
  restoreQuestion: (message: ChatMessage) => void
  messages: ChatMessage[]
  streaming: boolean
  /** 连续追问用；空串 = 尚未创建会话（空白启动界面）。 */
  conversationId: string
  /** 是否处于“新建对话”的空白启动界面；此时不创建也不加载任何会话。 */
  composing: boolean
  /** 启动界面当前选中的项目；null = 不在项目中工作。 */
  composeProjectId: number | null
  /** 首次发送后等待后端确认的临时会话 ID；确认前不写进地址栏。 */
  pendingConversationId: string | null
  /** 进入空白启动界面；不调用任何创建会话接口。 */
  startCompose: (pid: number | null, options?: { preserveDraft?: boolean; fresh?: boolean }) => void
  /** 启动界面里切换项目（不打开/创建会话）。 */
  setComposeProject: (pid: number | null) => void
  /** 输入区联网开关：默认允许主模型按需联网，可手动关闭。 */
  webEnabled: boolean
  setWebEnabled: (value: boolean) => void
  /** 输入区开发模式开关：开启后本轮强制生成待批准的执行任务（缺省关闭）。 */
  devMode: boolean
  setDevMode: (value: boolean) => void
  /** 当前流的中止器（"停止"按钮用）。 */
  _abortController: AbortController | null

  sendMessage: (projectId: number, question: string, options?: { preserveDraft?: boolean; reading?: ReadingContext | null; origin?: import('../api/types').ActionOrigin; webEnabled?: boolean; devMode?: boolean }) => Promise<void>
  stopStreaming: () => void
  reset: () => void
  /**
   * 切到另一个项目：**按项目分别保存会话**，切回来时恢复该项目的对话。
   * 后端会话键是 `project_id:conversation_id`，所以前端也不能串台。
   */
  activateProject: (projectId: number) => Promise<void>
  switchProject: (projectId: number) => Promise<void>
}

// ─── 项目 ─────────────────────────────────────────────────────

export interface IndexActivity {
  projectId: number
  name: string
  phase: 'indexing' | 'syncing' | 'ready' | 'failed' | 'unavailable' | 'paused'
  observedAt: number
  message?: string
  detail?: import('../api/types').ProjectDetail
  request?: import('../api/types').CreateProjectRequest
}

export interface ProjectStore {
  removeProject: (pid: number) => Promise<void>
  projects: import('../api/types').ProjectSummary[]
  currentProjectId: number | null
  /** 当前项目的详情（含 status 与计数；导入轮询期间实时更新）。 */
  currentDetail: import('../api/types').ProjectDetail | null
  files: import('../api/types').FileEntry[]
  /**
   * 已按文件加载的符号：path → 符号列表。
   *
   * 契约 §0.4 把 `limit` 上限压在 500——一次性拉全量符号拿不到
   * （织忆 688 文件 / 6543 符号），所以改成**展开哪个文件拉哪个**。
   */
  symbolsByPath: Map<string, import('../api/types').SymbolListItem[]>
  /** 正在拉符号的文件（展开时转圈用）。 */
  loadingPaths: Set<string>
  loading: boolean
  error: string
  /** 导入项目进行中（对话框按钮的禁用态与状态行共用）。 */
  importing: boolean
  importError: string
  indexActivities: Record<number, IndexActivity>
  resumeIndexing: (id: number) => void
  dismissIndexActivity: (id: number) => void
  retryIndexing: (id: number) => Promise<void>

  init: () => Promise<void>
  focusProject: (id: number, options?: { activateConversation?: boolean }) => Promise<void>
  selectProject: (id: number) => Promise<void>
  /** 轻量轮询当前项目状态与版本；后台自动索引完成时刷新文件与版本。 */
  refreshIndexState: () => Promise<void>
  importProject: (rootPath: string, name?: string, ref?: string) => Promise<number | null>
  relocateProject: (id: number, rootPath: string) => Promise<boolean>
  /** 展开文件时按需拉它的符号（已拉过则直接返回）。 */
  loadSymbolsForPath: (path: string) => Promise<void>
}

// ─── 工作台（当前选中什么、右栏显示什么） ─────────────────────

/** 右栏形态：证据面板，或概念卡（**右栏替换**，已对齐 C-Q3）。 */
export type RightPanel =
  | { mode: 'exploration'; projectId: number; conversationId: string; requestId: string; target: LearningTarget }
  | { mode: 'evidence'; messageId?: string }
  | { mode: 'symbol'; qualname: string; lineno?: number; version?: string }
  | { mode: 'concept'; conceptId: string }
  | { mode: 'knowledge-tree' }
  | { mode: 'knowledge'; target: LearningTarget }
  | { mode: 'webpage'; url: string; title?: string; snippet?: string; pageId?: number }
  | { mode: 'file'; path: string; lineno: number; version?: string; indexEpoch?: number; sourceKind?: 'workspace' | 'index'; contentSha?: string; versionMissing?: boolean }

export interface WorkbenchStore {
  workspaceKey: string | null
  tabs: Array<{ id: string; panel: RightPanel; title: string }>
  activeTab: string
  closedTabs: RightPanel[]
  pinned: boolean
  followEvidence: boolean
  newEvidence: boolean
  readingMode: 'follow' | 'fixed' | 'none'
  indexVersion: string | null
  chatScroll: number | null
  codePositions: Record<string, { scrollTop: number; scrollLeft: number }>
  setChatScroll: (value: number) => void
  saveCodePosition: (key: string, value: { scrollTop: number; scrollLeft: number }) => void
  setIndexVersion: (version: string | null) => void
  activateTab: (id: string) => void
  closeTab: (id: string) => void
  closeOtherTabs: () => void
  reopenTab: () => void
  setPinned: (value: boolean) => void
  setFollowEvidence: (value: boolean) => void
  notifyEvidence: () => void
  openEvidence: (messageId?: string) => void
  openMaterial: (panel: RightPanel) => void
  fixReading: (reading?: ReadingContext) => void
  followReading: () => void
  selectedPath: string | null
  /** 展开的目录（path → true）。 */
  expandedDirs: Record<string, boolean>
  /** 展开了符号列表的文件（path → true）。 */
  expandedFiles: Record<string, boolean>
  treeFilter: string
  rightPanel: RightPanel
  history: Array<{ panel: RightPanel; path: string | null; reading: ReadingContext | null }>
  historyIndex: number
  reading: ReadingContext | null
  scrollPositions: Record<string, number>
  directoryQuery: string
  setDirectoryQuery: (query: string) => void

  selectFile: (path: string, lineno?: number, version?: string | null, indexEpoch?: number, sourceKind?: 'workspace' | 'index', contentSha?: string | null) => void
  bindFileVersion: (path: string, lineno: number, version: string | null, indexEpoch?: number, sourceKind?: 'workspace' | 'index', contentSha?: string) => void
  /** `lineno` 定位到符号在文件里的确切行（教材/证据跳回代码时用）。 */
  selectSymbol: (qualname: string, path: string, lineno?: number, version?: string | null) => void
  openConcept: (conceptId: string) => void
  backToEvidence: () => void
  toggleDir: (path: string) => void
  toggleFile: (path: string) => void
  setTreeFilter: (q: string) => void
  openKnowledge: (target: LearningTarget) => void
  openKnowledgeTree: () => void
  openWebpage: (input: { url: string; title?: string; snippet?: string; pageId?: number }) => void
  goBack: () => void
  goForward: () => void
  returnToCode: () => void
  setReading: (reading: ReadingContext | null) => void
  saveScroll: (key: string, position: number) => void
  resetProject: () => void
}
