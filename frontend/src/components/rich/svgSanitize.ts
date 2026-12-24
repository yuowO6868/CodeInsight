/**
 * 模型生成的 SVG 是不可信输入：这里用纯函数解析 + 白名单清洗，
 * 不依赖 DOM（服务端渲染与单元测试同样可跑），也绝不把原始字符串交给 innerHTML。
 *
 * 规则：
 * - 只接受白名单元素；script/foreignObject/style/a/image/use 等一律拒绝整块；
 * - on* 事件属性、href/style/src 等一律拒绝整块；未知属性静默丢弃；
 * - 属性值不得包含 javascript:/data:/外部 url(...)；url(...) 只允许同文档 #id；
 * - 限制体积、节点数与嵌套深度，防止生成超大树拖垮界面。
 */

export type SvgNode = {
  tag: string
  attrs: Record<string, string>
  children: Array<SvgNode | string>
}

export type SvgSanitizeResult =
  | { ok: true; root: SvgNode }
  | { ok: false; error: string }

const MAX_SOURCE = 60_000
const MAX_NODES = 400
const MAX_DEPTH = 32
const MAX_TEXT = 20_000
const MAX_ATTR_VALUE = 800

const ALLOWED_TAGS = new Set([
  'svg', 'g', 'path', 'rect', 'circle', 'ellipse', 'line', 'polyline', 'polygon',
  'text', 'tspan', 'title', 'desc', 'defs', 'marker', 'linearGradient',
  'radialGradient', 'stop', 'clipPath', 'mask', 'pattern', 'animate', 'animateTransform',
])

// 只接受 presentation 属性与有限的 SMIL 属性；命名空间属性单独处理。
const ALLOWED_ATTRS = new Set([
  'viewBox', 'width', 'height', 'x', 'y', 'x1', 'y1', 'x2', 'y2', 'cx', 'cy', 'r',
  'rx', 'ry', 'd', 'points', 'transform',
  'fill', 'fill-opacity', 'fill-rule', 'stroke', 'stroke-width', 'stroke-opacity',
  'stroke-dasharray', 'stroke-dashoffset', 'stroke-linecap', 'stroke-linejoin',
  'stroke-miterlimit', 'opacity', 'paint-order', 'vector-effect',
  'font-family', 'font-size', 'font-weight', 'font-style', 'text-anchor',
  'dominant-baseline', 'alignment-baseline', 'dx', 'dy', 'rotate', 'letter-spacing',
  'word-spacing', 'text-decoration', 'preserveAspectRatio',
  'marker-start', 'marker-mid', 'marker-end', 'orient', 'markerWidth', 'markerHeight',
  'refX', 'refY', 'markerUnits', 'gradientUnits', 'gradientTransform', 'spreadMethod',
  'offset', 'stop-color', 'stop-opacity', 'clip-path', 'clipPathUnits', 'mask', 'maskUnits',
  'patternUnits', 'patternContentUnits', 'color-interpolation-filters',
  'id', 'role', 'aria-label', 'aria-hidden', 'aria-labelledby', 'aria-describedby',
  'shape-rendering', 'text-rendering', 'image-rendering',
  'attributeName', 'values', 'from', 'to', 'dur', 'begin', 'end', 'repeatCount',
  'repeatDur', 'calcMode', 'keyTimes', 'keySplines', 'additive', 'accumulate', 'type',
  'restart', 'min', 'max',
])

const FORBIDDEN_ATTRS = new Set([
  'href', 'xlink:href', 'src', 'srcset', 'style', 'action', 'formaction', 'xml:base',
])

class SvgParseError extends Error {}

function fail(error: string): SvgSanitizeResult {
  return { ok: false, error }
}

function decodeEntities(raw: string): string | null {
  if (!raw.includes('&')) return raw
  let out = ''
  let i = 0
  while (i < raw.length) {
    const amp = raw.indexOf('&', i)
    if (amp === -1) {
      out += raw.slice(i)
      break
    }
    out += raw.slice(i, amp)
    const semi = raw.indexOf(';', amp)
    if (semi === -1 || semi - amp > 12) {
      out += '&'
      i = amp + 1
      continue
    }
    const entity = raw.slice(amp + 1, semi)
    let decoded: string | null = null
    if (entity === 'amp') decoded = '&'
    else if (entity === 'lt') decoded = '<'
    else if (entity === 'gt') decoded = '>'
    else if (entity === 'quot') decoded = '"'
    else if (entity === 'apos') decoded = "'"
    else if (/^#\d+$/.test(entity)) {
      const code = Number(entity.slice(1))
      if (Number.isInteger(code) && code > 0 && code <= 0x10ffff) decoded = String.fromCodePoint(code)
    } else if (/^#x[0-9a-f]+$/i.test(entity)) {
      const code = parseInt(entity.slice(2), 16)
      if (Number.isInteger(code) && code > 0 && code <= 0x10ffff) decoded = String.fromCodePoint(code)
    }
    if (decoded === null) {
      out += '&'
      i = amp + 1
    } else {
      out += decoded
      i = semi + 1
    }
    if (out.length > MAX_TEXT) return null
  }
  return out
}

function checkAttrValue(name: string, value: string): string {
  const v = value.trim()
  if (v.length > MAX_ATTR_VALUE) throw new SvgParseError(`属性 ${name} 过长`)
  if (/javascript\s*:|vbscript\s*:|data\s*:|expression\s*\(|@import|behavior\s*:/i.test(v)) {
    throw new SvgParseError(`属性 ${name} 含有不安全的值`)
  }
  if (/url\s*\(/i.test(v)) {
    const refs = [...v.matchAll(/url\s*\(\s*['"]?([^'")]*)['"]?\s*\)/gi)]
    for (const ref of refs) {
      if (!/^#[A-Za-z][\w-]*$/.test(ref[1].trim())) {
        throw new SvgParseError(`属性 ${name} 引用了外部资源`)
      }
    }
  }
  if (name === 'id' && !/^[A-Za-z][\w-]*$/.test(v)) throw new SvgParseError('id 格式不安全')
  if (name === 'viewBox' && !/^-?\d+(\.\d+)?([ ,]+)-?\d+(\.\d+)?([ ,]+)-?\d+(\.\d+)?([ ,]+)-?\d+(\.\d+)?$/.test(v)) {
    throw new SvgParseError('viewBox 格式无效')
  }
  return v
}

function sanitizeAttr(name: string, value: string): [string, string] | null {
  if (/^on/i.test(name)) throw new SvgParseError(`禁止事件属性：${name}`)
  if (name === 'xmlns' || name.startsWith('xmlns:')) return null
  if (FORBIDDEN_ATTRS.has(name.toLowerCase())) throw new SvgParseError(`禁止属性：${name}`)
  if (!ALLOWED_ATTRS.has(name)) return null
  return [name, checkAttrValue(name, value)]
}

/** 纯文本/无标签的 SVG 解析与白名单清洗。抛出的 SvgParseError 由入口转为结果对象。 */
function parse(source: string): SvgNode {
  const input = source.trim()
  if (!input) throw new SvgParseError('SVG 内容为空')
  if (input.length > MAX_SOURCE) throw new SvgParseError('SVG 超过 60KB 上限')

  const stack: SvgNode[] = []
  let root: SvgNode | null = null
  let nodeCount = 0
  let textTotal = 0
  let i = 0

  const addText = (raw: string) => {
    if (!raw) return
    const decoded = decodeEntities(raw)
    if (decoded === null) throw new SvgParseError('SVG 文本过长')
    textTotal += decoded.length
    if (textTotal > MAX_TEXT) throw new SvgParseError('SVG 文本超过上限')
    if (stack.length === 0) {
      if (decoded.trim()) throw new SvgParseError('根节点之外包含文本')
      return
    }
    if (!decoded) return
    const parent = stack[stack.length - 1]
    const last = parent.children[parent.children.length - 1]
    if (typeof last === 'string') parent.children[parent.children.length - 1] = last + decoded
    else parent.children.push(decoded)
  }

  while (i < input.length) {
    const lt = input.indexOf('<', i)
    if (lt === -1) {
      addText(input.slice(i))
      break
    }
    if (lt > i) addText(input.slice(i, lt))
    if (input.startsWith('<!--', lt)) {
      const end = input.indexOf('-->', lt + 4)
      if (end < 0) throw new SvgParseError('注释未闭合')
      i = end + 3
      continue
    }
    if (input.startsWith('<![CDATA[', lt)) {
      const end = input.indexOf(']]>', lt + 9)
      if (end < 0) throw new SvgParseError('CDATA 未闭合')
      addText(input.slice(lt + 9, end))
      i = end + 3
      continue
    }
    if (input.startsWith('<!', lt) || input.startsWith('<?', lt)) {
      throw new SvgParseError('不支持 DOCTYPE、实体声明或处理指令')
    }
    if (input.startsWith('</', lt)) {
      let j = lt + 2
      while (/\s/.test(input[j] ?? '')) j++
      const m = /^[A-Za-z][A-Za-z0-9:_-]*/.exec(input.slice(j))
      if (!m) throw new SvgParseError('闭合标签格式无效')
      const name = m[0]
      j += name.length
      while (/\s/.test(input[j] ?? '')) j++
      if (input[j] !== '>') throw new SvgParseError('闭合标签未结束')
      const top = stack.pop()
      if (!top || top.tag !== name) throw new SvgParseError(`闭合标签不匹配：${name}`)
      i = j + 1
      continue
    }

    let j = lt + 1
    const nameMatch = /^[A-Za-z][A-Za-z0-9:_-]*/.exec(input.slice(j))
    if (!nameMatch) throw new SvgParseError('标签格式无效')
    const tag = nameMatch[0]
    if (!ALLOWED_TAGS.has(tag)) throw new SvgParseError(`不支持的 SVG 元素：${tag}`)
    j += tag.length
    const attrs: Record<string, string> = {}
    let selfClose = false
    while (true) {
      while (/\s/.test(input[j] ?? '')) j++
      if (j >= input.length) throw new SvgParseError('标签未闭合')
      if (input[j] === '>') {
        j += 1
        break
      }
      if (input[j] === '/' && input[j + 1] === '>') {
        j += 2
        selfClose = true
        break
      }
      const attrName = /^[A-Za-z_:][A-Za-z0-9:_.-]*/.exec(input.slice(j))
      if (!attrName) throw new SvgParseError('属性格式无效')
      const name = attrName[0]
      j += name.length
      while (/\s/.test(input[j] ?? '')) j++
      if (input[j] !== '=') throw new SvgParseError(`属性 ${name} 缺少值`)
      j += 1
      while (/\s/.test(input[j] ?? '')) j++
      const quote = input[j]
      if (quote !== '"' && quote !== "'") throw new SvgParseError(`属性 ${name} 必须使用引号`)
      const end = input.indexOf(quote, j + 1)
      if (end < 0) throw new SvgParseError(`属性 ${name} 未闭合`)
      const decoded = decodeEntities(input.slice(j + 1, end))
      if (decoded === null) throw new SvgParseError(`属性 ${name} 过长`)
      const safe = sanitizeAttr(name, decoded)
      if (safe) attrs[safe[0]] = safe[1]
      j = end + 1
    }

    nodeCount += 1
    if (nodeCount > MAX_NODES) throw new SvgParseError('SVG 节点过多')
    if (stack.length >= MAX_DEPTH) throw new SvgParseError('SVG 嵌套过深')
    const node: SvgNode = { tag, attrs, children: [] }
    if (stack.length === 0) {
      if (root) throw new SvgParseError('只允许一个 SVG 根节点')
      if (tag !== 'svg') throw new SvgParseError('根节点必须是 <svg>')
      root = node
    } else {
      stack[stack.length - 1].children.push(node)
    }
    if (!selfClose) stack.push(node)
    i = j
  }

  if (stack.length) throw new SvgParseError('SVG 标签未闭合')
  if (!root) throw new SvgParseError('未找到 <svg> 根节点')

  const viewBox = root.attrs.viewBox
  if (!viewBox) {
    const w = /^\d+(\.\d+)?(?:px)?$/.test(root.attrs.width ?? '') ? parseFloat(root.attrs.width) : NaN
    const h = /^\d+(\.\d+)?(?:px)?$/.test(root.attrs.height ?? '') ? parseFloat(root.attrs.height) : NaN
    if (!(w > 0 && h > 0)) throw new SvgParseError('SVG 需要 viewBox 或明确的 width/height')
    root.attrs.viewBox = `0 0 ${w} ${h}`
  }
  return root
}

export function sanitizeSvg(source: string): SvgSanitizeResult {
  try {
    return { ok: true, root: parse(source) }
  } catch (error) {
    if (error instanceof SvgParseError) return fail(error.message)
    return fail('SVG 解析失败')
  }
}
