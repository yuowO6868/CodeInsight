/**
 * 富内容块的协议与增量分块器。
 *
 * 载体：Markdown 正文里的围栏代码块（```svg / ```chart / ```interactive）。
 * 不新增 SSE 事件、不改后端存储：正文仍是 answer.text，历史回放天然兼容。
 * 流式时只有最后一个围栏可能未闭合；未闭合显示占位，闭合且校验通过后立即渲染。
 */
import { sanitizeSvg, type SvgNode } from './svgSanitize'

export const RICH_LANGS = ['svg', 'chart', 'interactive', 'suggestion'] as const
export type RichLang = (typeof RICH_LANGS)[number]

export function isRichLang(value: string): value is RichLang {
  return (RICH_LANGS as readonly string[]).includes(value)
}

// ─── 类型定义 ─────────────────────────────────────────────────

export interface ChartSeries {
  name: string
  data: number[]
}

export type ChartSpec =
  | {
      type: 'line' | 'bar'
      title?: string
      x: string[]
      series: ChartSeries[]
      xLabel?: string
      yLabel?: string
    }
  | {
      type: 'scatter'
      title?: string
      series: Array<{ name: string; points: Array<[number, number]> }>
      xLabel?: string
      yLabel?: string
    }
  | {
      type: 'pie'
      title?: string
      data: Array<{ label: string; value: number }>
    }

export interface StepsProps {
  title?: string
  steps: Array<{ title: string; detail?: string }>
}

export interface CallStackProps {
  title?: string
  steps: Array<{
    label?: string
    stack: Array<{ name: string; detail?: string }>
    note?: string
  }>
}

export interface DpTableProps {
  title?: string
  columns: string[]
  rows: string[]
  steps: Array<{
    label?: string
    table: Array<Array<string | number>>
    highlight?: Array<[number, number]>
  }>
}

export interface RevealProps {
  title?: string
  items: Array<{ title: string; content: string }>
}

export type InteractiveSpec =
  | { component: 'steps'; props: StepsProps }
  | { component: 'call-stack'; props: CallStackProps }
  | { component: 'dp-table'; props: DpTableProps }
  | { component: 'reveal'; props: RevealProps }

export interface SuggestionSpec {
  items: Array<{ label: string; question: string }>
}

export type RichParseResult =
  | { ok: true; kind: 'svg'; root: SvgNode }
  | { ok: true; kind: 'chart'; spec: ChartSpec }
  | { ok: true; kind: 'interactive'; spec: InteractiveSpec }
  | { ok: true; kind: 'suggestion'; spec: SuggestionSpec }
  | { ok: false; error: string }

export interface MarkdownPiece {
  type: 'markdown'
  key: string
  start: number
  text: string
}

export interface RichPiece {
  type: 'rich'
  key: string
  start: number
  lang: RichLang
  content: string
  parse: RichParseResult
}

export interface PendingPiece {
  type: 'pending'
  key: string
  start: number
  lang: RichLang
  content: string
}

export type RichPieceUnion = MarkdownPiece | RichPiece | PendingPiece

// ─── 校验工具 ─────────────────────────────────────────────────

const MAX_BLOCK_SOURCE = 40_000
const MAX_STRING = 160
const MAX_LABEL = 80

class BlockError extends Error {}

function invalid(message: string): never {
  throw new BlockError(message)
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value)
}

function readString(value: unknown, field: string, required: boolean, limit = MAX_STRING): string | undefined {
  if (value === undefined || value === null) {
    if (required) invalid(`缺少字段 ${field}`)
    return undefined
  }
  if (typeof value !== 'string') invalid(`${field} 必须是字符串`)
  const text = value.trim()
  if (required && !text) invalid(`${field} 不能为空`)
  if (text.length > limit) invalid(`${field} 过长`)
  return text || undefined
}

function readNumber(value: unknown, field: string): number {
  if (typeof value !== 'number' || !Number.isFinite(value)) invalid(`${field} 必须是有限数字`)
  return value
}

function readArray(value: unknown, field: string, max: number): unknown[] {
  if (!Array.isArray(value) || value.length === 0) invalid(`${field} 必须是非空数组`)
  if (value.length > max) invalid(`${field} 项数超过上限（${max}）`)
  return value
}

function readOptionalArray(value: unknown, field: string, max: number): unknown[] {
  if (value === undefined) return []
  if (!Array.isArray(value)) invalid(`${field} 必须是数组`)
  if (value.length > max) invalid(`${field} 项数超过上限（${max}）`)
  return value
}

function parseJson(content: string): unknown {
  const text = content.trim()
  if (!text) invalid('JSON 内容为空')
  if (text.length > MAX_BLOCK_SOURCE) invalid('内容超过大小上限')
  try {
    return JSON.parse(text) as unknown
  } catch {
    invalid('JSON 格式无效')
  }
}

// ─── Chart 校验 ───────────────────────────────────────────────

function validateChart(raw: unknown): ChartSpec {
  if (!isRecord(raw)) invalid('图表定义必须是 JSON 对象')
  const type = raw.type
  if (type !== 'line' && type !== 'bar' && type !== 'scatter' && type !== 'pie') {
    invalid('type 必须是 line/bar/scatter/pie')
  }
  const title = readString(raw.title, 'title', false, MAX_STRING)
  if (type === 'pie') {
    const items = readArray(raw.data, 'data', 12)
    const data = items.map((item, index) => {
      if (!isRecord(item)) invalid(`data[${index}] 必须是对象`)
      const label = readString(item.label, `data[${index}].label`, true, MAX_LABEL) ?? ''
      const value = readNumber(item.value, `data[${index}].value`)
      if (value < 0) invalid(`data[${index}].value 不能为负数`)
      return { label, value }
    })
    if (data.every(item => item.value === 0)) invalid('饼图数据总和必须大于 0')
    return { type, ...(title ? { title } : {}), data }
  }
  if (type === 'scatter') {
    const rawSeries = readArray(raw.series, 'series', 8)
    const series = rawSeries.map((entry, si) => {
      if (!isRecord(entry)) invalid(`series[${si}] 必须是对象`)
      const name = readString(entry.name, `series[${si}].name`, true, MAX_LABEL) ?? ''
      const rawPoints = readArray(entry.points, `series[${si}].points`, 200)
      const points = rawPoints.map((point, pi): [number, number] => {
        if (!Array.isArray(point) || point.length !== 2) invalid(`series[${si}].points[${pi}] 必须是 [x,y]`)
        return [readNumber(point[0], `series[${si}].points[${pi}][0]`), readNumber(point[1], `series[${si}].points[${pi}][1]`)]
      })
      return { name, points }
    })
    return {
      type,
      ...(title ? { title } : {}),
      series,
      ...(readString(raw.xLabel, 'xLabel', false, MAX_LABEL) ? { xLabel: String(raw.xLabel).trim() } : {}),
      ...(readString(raw.yLabel, 'yLabel', false, MAX_LABEL) ? { yLabel: String(raw.yLabel).trim() } : {}),
    }
  }
  const rawX = readArray(raw.x, 'x', 60)
  const x = rawX.map((label, i) => readString(label, `x[${i}]`, false, MAX_LABEL) ?? String(i))
  const rawSeries = readArray(raw.series, 'series', 8)
  const series = rawSeries.map((entry, si) => {
    if (!isRecord(entry)) invalid(`series[${si}] 必须是对象`)
    const name = readString(entry.name, `series[${si}].name`, true, MAX_LABEL) ?? ''
    const dataRaw = readArray(entry.data, `series[${si}].data`, 200)
    if (dataRaw.length !== x.length) invalid(`series[${si}].data 长度必须与 x 一致`)
    const data = dataRaw.map((value, i) => readNumber(value, `series[${si}].data[${i}]`))
    return { name, data }
  })
  return {
    type,
    ...(title ? { title } : {}),
    x,
    series,
    ...(readString(raw.xLabel, 'xLabel', false, MAX_LABEL) ? { xLabel: String(raw.xLabel).trim() } : {}),
    ...(readString(raw.yLabel, 'yLabel', false, MAX_LABEL) ? { yLabel: String(raw.yLabel).trim() } : {}),
  }
}

// ─── Interactive 校验 ─────────────────────────────────────────

function validateInteractive(raw: unknown): InteractiveSpec {
  if (!isRecord(raw)) invalid('交互块定义必须是 JSON 对象')
  const component = raw.component
  const props = raw.props
  if (typeof component !== 'string') invalid('缺少 component')
  if (!isRecord(props)) invalid('缺少 props')
  const title = readString(props.title, 'title', false, MAX_STRING)

  if (component === 'steps') {
    const rawSteps = readArray(props.steps, 'steps', 60)
    const steps = rawSteps.map((entry, index) => {
      if (!isRecord(entry)) invalid(`steps[${index}] 必须是对象`)
      const stepTitle = readString(entry.title, `steps[${index}].title`, true, MAX_LABEL) ?? ''
      const detail = readString(entry.detail, `steps[${index}].detail`, false, 600)
      return { title: stepTitle, ...(detail ? { detail } : {}) }
    })
    return { component, props: { ...(title ? { title } : {}), steps } }
  }

  if (component === 'call-stack') {
    const rawSteps = readArray(props.steps, 'steps', 60)
    const steps = rawSteps.map((entry, index) => {
      if (!isRecord(entry)) invalid(`steps[${index}] 必须是对象`)
      const label = readString(entry.label, `steps[${index}].label`, false, MAX_LABEL)
      const stackRaw = readOptionalArray(entry.stack, `steps[${index}].stack`, 24)
      const stack = stackRaw.map((frame, fi) => {
        if (!isRecord(frame)) invalid(`steps[${index}].stack[${fi}] 必须是对象`)
        const name = readString(frame.name, `steps[${index}].stack[${fi}].name`, true, MAX_LABEL) ?? ''
        const detail = readString(frame.detail, `steps[${index}].stack[${fi}].detail`, false, 200)
        return { name, ...(detail ? { detail } : {}) }
      })
      const note = readString(entry.note, `steps[${index}].note`, false, 400)
      return { ...(label ? { label } : {}), stack, ...(note ? { note } : {}) }
    })
    return { component, props: { ...(title ? { title } : {}), steps } }
  }

  if (component === 'dp-table') {
    const rawColumns = readArray(props.columns, 'columns', 20)
    const columns = rawColumns.map((label, i) => readString(label, `columns[${i}]`, false, MAX_LABEL) ?? String(i))
    const rawRows = readOptionalArray(props.rows, 'rows', 60)
    const rows = rawRows.map((label, i) => readString(label, `rows[${i}]`, false, MAX_LABEL) ?? String(i))
    const rawSteps = readArray(props.steps, 'steps', 60)
    const steps = rawSteps.map((entry, index) => {
      if (!isRecord(entry)) invalid(`steps[${index}] 必须是对象`)
      const label = readString(entry.label, `steps[${index}].label`, false, MAX_LABEL)
      const rawTable = readArray(entry.table, `steps[${index}].table`, 60)
      if (rawTable.length !== rows.length) invalid(`steps[${index}].table 行数必须与 rows 一致`)
      const table = rawTable.map((row, ri) => {
        if (!Array.isArray(row) || row.length !== columns.length) invalid(`steps[${index}].table[${ri}] 列数必须与 columns 一致`)
        return row.map((cell, ci) => {
          if (typeof cell === 'number') return readNumber(cell, `steps[${index}].table[${ri}][${ci}]`)
          if (typeof cell === 'string') {
            if (cell.length > MAX_LABEL) invalid(`steps[${index}].table[${ri}][${ci}] 过长`)
            return cell
          }
          invalid(`steps[${index}].table[${ri}][${ci}] 必须是字符串或数字`)
        })
      })
      const highlight = readOptionalArray(entry.highlight, `steps[${index}].highlight`, 60).map((pair, hi) => {
        if (!Array.isArray(pair) || pair.length !== 2) invalid(`steps[${index}].highlight[${hi}] 必须是 [行,列]`)
        const r = readNumber(pair[0], `steps[${index}].highlight[${hi}][0]`)
        const c = readNumber(pair[1], `steps[${index}].highlight[${hi}][1]`)
        if (!Number.isInteger(r) || !Number.isInteger(c) || r < 0 || r >= rows.length || c < 0 || c >= columns.length) {
          invalid(`steps[${index}].highlight[${hi}] 超出表格范围`)
        }
        return [r, c] as [number, number]
      })
      return { ...(label ? { label } : {}), table, ...(highlight.length ? { highlight } : {}) }
    })
    return { component, props: { ...(title ? { title } : {}), columns, rows, steps } }
  }

  if (component === 'reveal') {
    const rawItems = readArray(props.items, 'items', 20)
    const items = rawItems.map((entry, index) => {
      if (!isRecord(entry)) invalid(`items[${index}] 必须是对象`)
      const itemTitle = readString(entry.title, `items[${index}].title`, true, MAX_STRING) ?? ''
      const content = readString(entry.content, `items[${index}].content`, true, 2000) ?? ''
      return { title: itemTitle, content }
    })
    return { component, props: { ...(title ? { title } : {}), items } }
  }

  invalid(`不支持的交互组件：${component}`)
}

function validateSuggestion(raw: unknown): SuggestionSpec {
  if (!isRecord(raw)) invalid('建议块必须是 JSON 对象')
  const rawItems = readArray(raw.items, 'items', 4)
  const items = rawItems.map((entry, index) => {
    if (!isRecord(entry)) invalid(`items[${index}] 必须是对象`)
    const label = readString(entry.label, `items[${index}].label`, true, MAX_LABEL) ?? ''
    const question = readString(entry.question, `items[${index}].question`, true, 400) ?? ''
    return { label, question }
  })
  return { items }
}

// ─── 解析入口（带缓存，稳定已闭合块的引用） ──────────────────

const parseCache = new Map<string, RichParseResult>()
const MAX_CACHE = 120

function remember(key: string, result: RichParseResult): RichParseResult {
  if (parseCache.size >= MAX_CACHE) {
    const oldest = parseCache.keys().next().value
    if (oldest !== undefined) parseCache.delete(oldest)
  }
  parseCache.set(key, result)
  return result
}

export function parseRichContent(lang: RichLang, content: string): RichParseResult {
  const cacheKey = `${lang} ${content}`
  const cached = parseCache.get(cacheKey)
  if (cached) return cached
  let result: RichParseResult
  if (lang === 'svg') {
    const parsed = sanitizeSvg(content)
    result = parsed.ok ? { ok: true, kind: 'svg', root: parsed.root } : { ok: false, error: parsed.error }
  } else if (content.length > MAX_BLOCK_SOURCE) {
    result = { ok: false, error: '内容超过大小上限' }
  } else {
    try {
      const raw = parseJson(content)
      if (lang === 'chart') result = { ok: true, kind: 'chart', spec: validateChart(raw) }
      else if (lang === 'interactive') result = { ok: true, kind: 'interactive', spec: validateInteractive(raw) }
      else result = { ok: true, kind: 'suggestion', spec: validateSuggestion(raw) }
    } catch (error) {
      result = { ok: false, error: error instanceof BlockError ? error.message : '内容解析失败' }
    }
  }
  return remember(cacheKey, result)
}

// ─── 增量分块器 ───────────────────────────────────────────────

function stripTrailingNewline(text: string): string {
  return text.replace(/\r?\n$/, '')
}

function closingFence(line: string, char: string, length: number): boolean {
  const match = /^ {0,3}(`{3,}|~{3,})[ \t]*$/.exec(line)
  return Boolean(match && match[1][0] === char && match[1].length >= length)
}

/**
 * 把正文切成有序片段；已闭合的富块通过 parseRichContent 缓存保持对象稳定，
 * 后续 delta 到达时已渲染块不会被重建（React key 也保持稳定）。
 */
export function splitRichBlocks(text: string, streaming = false): RichPieceUnion[] {
  const pieces: RichPieceUnion[] = []
  if (!text) return pieces
  const pushMarkdown = (start: number, end: number) => {
    const chunk = text.slice(start, end)
    if (chunk.trim()) pieces.push({ type: 'markdown', key: `md-${start}`, start, text: chunk })
  }
  let mdStart = 0
  let pos = 0
  let richCount = 0
  let fence: null | {
    kind: 'normal' | 'rich'
    char: string
    length: number
    lang?: RichLang
    start: number
    contentStart: number
  } = null

  while (pos < text.length) {
    const nl = text.indexOf('\n', pos)
    const lineEnd = nl === -1 ? text.length : nl
    const nextPos = nl === -1 ? text.length : nl + 1
    const rawLine = text.slice(pos, lineEnd)
    const line = rawLine.endsWith('\r') ? rawLine.slice(0, -1) : rawLine
    const lineStart = pos
    if (!fence) {
      const match = /^ {0,3}(`{3,}|~{3,})(.*)$/.exec(line)
      if (match) {
        const marker = match[1]
        const info = match[2].trim()
        const lang = info.split(/\s+/)[0]?.toLowerCase() ?? ''
        if (isRichLang(lang)) {
          pushMarkdown(mdStart, lineStart)
          richCount += 1
          fence = { kind: 'rich', char: marker[0], length: marker.length, lang, start: lineStart, contentStart: nextPos }
        } else {
          fence = { kind: 'normal', char: marker[0], length: marker.length, start: lineStart, contentStart: nextPos }
        }
      }
    } else if (closingFence(line, fence.char, fence.length)) {
      if (fence.kind === 'rich') {
        const content = stripTrailingNewline(text.slice(fence.contentStart, lineStart))
        const lang = fence.lang as RichLang
        pieces.push({
          type: 'rich', key: `rich-${richCount}`, start: fence.start, lang, content,
          parse: parseRichContent(lang, content),
        })
        mdStart = nextPos
      }
      fence = null
    }
    pos = nextPos
  }

  if (fence && fence.kind === 'rich') {
    const content = stripTrailingNewline(text.slice(fence.contentStart))
    const lang = fence.lang as RichLang
    const key = `rich-${richCount}`
    if (streaming) pieces.push({ type: 'pending', key, start: fence.start, lang, content })
    else {
      const parsed = parseRichContent(lang, content)
      pieces.push({
        type: 'rich', key, start: fence.start, lang, content,
        parse: parsed.ok ? parsed : { ok: false, error: `内容未生成完整或格式无效：${parsed.error}` },
      })
    }
  } else {
    pushMarkdown(mdStart, text.length)
  }
  return pieces
}

/** 仅用于测试/排查：读取解析缓存键，确认缓存未无限增长。 */
export function richParseCacheSize(): number {
  return parseCache.size
}
