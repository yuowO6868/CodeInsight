import { createElement } from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import { describe, expect, it } from 'vitest'
import LearningMarkdown from '../src/components/learning/LearningMarkdown'
import {
  parseRichContent,
  splitRichBlocks,
  type RichPiece,
} from '../src/components/rich/blocks'
import { sanitizeSvg } from '../src/components/rich/svgSanitize'

const chartJson = JSON.stringify({
  type: 'line',
  title: '实验数据',
  x: ['a', 'b'],
  series: [{ name: '基线', data: [1, 2] }],
})
const svgSource = '<svg viewBox="0 0 100 60"><rect x="5" y="5" width="30" height="20" fill="#0369a1"/><text x="10" y="40">A → B</text></svg>'
const stepsJson = JSON.stringify({
  component: 'steps',
  props: { title: 'DFS 执行', steps: [{ title: '访问 A', detail: '打印 A' }, { title: '访问 B' }] },
})

describe('富块增量分块器', () => {
  it('普通 Markdown 保持单一分片，无富块时行为不变', () => {
    const pieces = splitRichBlocks('普通一段\n\n- 列表')
    expect(pieces).toHaveLength(1)
    expect(pieces[0]).toMatchObject({ type: 'markdown', start: 0, key: 'md-0', text: '普通一段\n\n- 列表' })
  })

  it('多块按原文顺序切分并保留起止偏移', () => {
    const text = `开头\n\n\`\`\`chart\n${chartJson}\n\`\`\`\n\n中间\n\n\`\`\`svg\n${svgSource}\n\`\`\`\n\n\`\`\`interactive\n${stepsJson}\n\`\`\`\n\n结尾`
    const pieces = splitRichBlocks(text)
    expect(pieces.map(p => p.type)).toEqual(['markdown', 'rich', 'markdown', 'rich', 'rich', 'markdown'])
    const firstRich = pieces[1] as RichPiece
    expect(firstRich.lang).toBe('chart')
    expect(firstRich.parse.ok && firstRich.parse.kind).toBe('chart')
    expect(text.slice(firstRich.start, firstRich.start + 3)).toBe('```')
    expect(pieces[2]).toMatchObject({ type: 'markdown' })
    expect((pieces[2] as { text: string }).text.trim()).toBe('中间')
    expect((pieces.at(-1) as { text: string }).text.trim()).toBe('结尾')
  })

  it('普通代码围栏里的 ```chart 不会被误判为富块', () => {
    const text = '前言\n\n````md\n```chart\n{}\n```\n````\n\n后文'
    const pieces = splitRichBlocks(text)
    expect(pieces).toHaveLength(1)
    expect(pieces[0].type).toBe('markdown')
  })

  it('流式未闭合块显示占位，闭合后立即成为富块，后续 delta 不重建已闭合块', () => {
    const opening = '开头\n\n```chart\n{"type":"line","title":"实验'
    const first = splitRichBlocks(opening, true)
    expect(first.map(p => p.type)).toEqual(['markdown', 'pending'])
    expect(first[1]).toMatchObject({ key: 'rich-1', lang: 'chart' })

    const closed = `开头\n\n\`\`\`chart\n${chartJson}\n\`\`\`\n\n结尾`
    const second = splitRichBlocks(closed, true)
    expect(second.map(p => p.type)).toEqual(['markdown', 'rich', 'markdown'])
    const rich = second[1] as RichPiece
    expect(rich.key).toBe('rich-1')
    expect(rich.parse.ok).toBe(true)

    const third = splitRichBlocks(closed + '继续增长', true)
    const richAgain = third[1] as RichPiece
    expect(richAgain.key).toBe(rich.key)
    expect(richAgain.parse).toBe(rich.parse)
    expect(richAgain.content).toBe(rich.content)
  })

  it('校验失败给出原因而不是抛错', () => {
    expect(parseRichContent('chart', 'not json')).toMatchObject({ ok: false })
    expect(parseRichContent('chart', JSON.stringify({ type: 'line', x: ['a'], series: [{ name: 's', data: [1, 2] }] }))).toMatchObject({ ok: false })
    expect(parseRichContent('chart', JSON.stringify({ type: 'pie', data: [{ label: 'a', value: 0 }] }))).toMatchObject({ ok: false })
    expect(parseRichContent('interactive', JSON.stringify({ component: 'eval', props: {} }))).toMatchObject({ ok: false })
    expect(parseRichContent('interactive', JSON.stringify({
      component: 'dp-table',
      props: { columns: ['0', '1'], rows: ['r'], steps: [{ table: [[1, 2]], highlight: [[1, 5]] }] },
    }))).toMatchObject({ ok: false })
    expect(parseRichContent('suggestion', JSON.stringify({ items: [{ label: '缺少问题' }] }))).toMatchObject({ ok: false })
    expect(parseRichContent('suggestion', JSON.stringify({ items: [] }))).toMatchObject({ ok: false })
    expect(parseRichContent('suggestion', JSON.stringify({
      items: [{ label: '比较 BFS', question: 'DFS 和 BFS 的区别？' }],
    }))).toMatchObject({ ok: true, kind: 'suggestion' })
  })
})

describe('SVG 安全清洗', () => {
  it('白名单内的 SVG 通过，缺 viewBox 时由宽高推导', () => {
    const result = sanitizeSvg('<svg width="100" height="60"><rect x="1" y="2" width="3" height="4" fill="url(#none)"/></svg>')
    expect(result.ok).toBe(true)
    if (result.ok) {
      expect(result.root.attrs.viewBox).toBe('0 0 100 60')
      expect(result.root.children[0]).toMatchObject({ tag: 'rect' })
    }
  })

  it('拒绝脚本、事件属性、样式、外链与危险标签', () => {
    const cases = [
      '<svg viewBox="0 0 10 10"><script>alert(1)</script></svg>',
      '<svg viewBox="0 0 10 10" onload="alert(1)"><rect/></svg>',
      '<svg viewBox="0 0 10 10"><rect onclick="alert(1)"/></svg>',
      '<svg viewBox="0 0 10 10"><rect style="fill:red"/></svg>',
      '<svg viewBox="0 0 10 10"><rect fill="url(https://evil.example/x)"/></svg>',
      '<svg viewBox="0 0 10 10"><foreignObject><div>x</div></foreignObject></svg>',
      '<svg viewBox="0 0 10 10"><image href="https://evil.example/a.png"/></svg>',
      '<svg viewBox="0 0 10 10"><rect fill="javascript:alert(1)"/></svg>',
      '<svg viewBox="0 0 10 10"><rect x="1"',
    ]
    for (const source of cases) expect(sanitizeSvg(source).ok, source).toBe(false)
  })

  it('丢弃未知但无害的属性，保留受控的 SMIL 动画属性', () => {
    const result = sanitizeSvg('<svg viewBox="0 0 10 10"><rect class="hidden" foo="bar" x="1" y="2" width="3" height="4"><animate attributeName="opacity" values="0;1;0" dur="2s" repeatCount="indefinite"/></rect></svg>')
    expect(result.ok).toBe(true)
    if (result.ok) {
      const rect = result.root.children[0]
      expect(typeof rect).toBe('object')
      if (typeof rect === 'object' && 'attrs' in rect) {
        expect(rect.attrs).toMatchObject({ x: '1', y: '2', width: '3', height: '4' })
        expect(rect.attrs).not.toHaveProperty('class')
        expect(rect.attrs).not.toHaveProperty('foo')
        expect(rect.children[0]).toMatchObject({ tag: 'animate' })
      }
    }
  })
})

describe('LearningMarkdown 富内容渲染（教材与回答共用）', () => {
  it('一条正文里混排 Markdown、Chart、SVG、Interactive', () => {
    const text = `开头 **说明**\n\n\`\`\`chart\n${chartJson}\n\`\`\`\n\n\`\`\`svg\n${svgSource}\n\`\`\`\n\n\`\`\`interactive\n${stepsJson}\n\`\`\``
    const html = renderToStaticMarkup(createElement(LearningMarkdown, { text, variant: 'answer' }))
    expect(html).toContain('rich-chart')
    expect(html).toContain('实验数据')
    expect(html).toContain('基线')
    expect(html).toContain('data-rich-block="svg"')
    expect(html).toContain('viewBox="0 0 100 60"')
    expect(html).toContain('放大查看')
    expect(html).toContain('data-rich-block="interactive"')
    expect(html).toContain('第 1 / 2 步')
    expect(html).toContain('访问 A')
    expect(html).not.toContain('rich-pending')
  })

  it('流式未闭合显示占位，闭合后立即渲染且无需整条回答完成', () => {
    const partial = `开头\n\n\`\`\`chart\n{"type":"line","title":"实`
    const pending = renderToStaticMarkup(createElement(LearningMarkdown, { text: partial, variant: 'answer', streaming: true }))
    expect(pending).toContain('正在生成图表')
    expect(pending).not.toContain('rich-chart')
    const closed = `开头\n\n\`\`\`chart\n${chartJson}\n\`\`\`\n\n后面还在生成`
    const rendered = renderToStaticMarkup(createElement(LearningMarkdown, { text: closed, variant: 'answer', streaming: true }))
    expect(rendered).toContain('rich-chart')
    expect(rendered).not.toContain('rich-pending')
    expect(rendered).toContain('后面还在生成')
  })

  it('非法富块回退到可读提示并保留原文，不执行内容', () => {
    const bad = '<svg viewBox="0 0 10 10"><script>alert(1)</script></svg>'
    const html = renderToStaticMarkup(createElement(LearningMarkdown, { text: `\`\`\`svg\n${bad}\n\`\`\``, variant: 'answer' }))
    expect(html).toContain('无法渲染图形')
    expect(html).toContain('查看生成原文')
    expect(html).not.toContain('<script')
    expect(html).toContain('&lt;script&gt;')
  })

  it('数学公式渲染为 KaTeX，且不信任模型给出的危险链接命令', () => {
    const plain = renderToStaticMarkup(createElement(LearningMarkdown, {
      text: '内联 $E = mc^2$，块级：\n\n$$\n\\frac{a}{b}\n$$\n\n危险：$\\href{javascript:alert(1)}{x}$',
      variant: 'answer',
    }))
    expect(plain).toContain('class="katex"')
    expect(plain).toContain('katex-display')
    expect(plain).not.toContain('href="javascript:')
  })

  it('代码块启用语法高亮且保留复制按钮与语言标签', () => {
    const html = renderToStaticMarkup(createElement(LearningMarkdown, {
      text: '```python\ndef f(x):\n    return x + 1\n```',
      variant: 'answer',
    }))
    expect(html).toContain('reply-code-toolbar')
    expect(html).toContain('aria-label="复制代码"')
    expect(html).toContain('hljs')
    expect(html).toContain('hljs-keyword')
  })

  it('下一步建议块渲染为可点击按钮', () => {
    const html = renderToStaticMarkup(createElement(LearningMarkdown, {
      text: '结论。\n\n```suggestion\n{"items":[{"label":"比较 BFS","question":"DFS 和 BFS 的区别？"}]}\n```',
      variant: 'answer',
    }))
    expect(html).toContain('rich-suggestions')
    expect(html).toContain('接着可以问')
    expect(html).toContain('比较 BFS')
    expect(html).toContain('aria-label="下一步建议"')
  })

  it('教材变体保持普通代码块布局，且富块不破坏选区原文偏移', () => {
    const text = `前言\n\n\`\`\`python\nprint(1)\n\`\`\`\n\n\`\`\`chart\n${chartJson}\n\`\`\`\n\n后文`
    const html = renderToStaticMarkup(createElement(LearningMarkdown, { text, selectable: true }))
    expect(html).not.toContain('reply-code-toolbar')
    expect(html).toContain('rich-chart')
    const maps = [...html.matchAll(/data-source-map="([^"]+)"/g)].map(match => JSON.parse(match[1].replaceAll('&quot;', '"')) as number[])
    expect(maps.length).toBeGreaterThan(0)
    const tailMap = maps.find(map => text.slice(map[0], map.at(-1)) === '后文')
    expect(tailMap).toBeTruthy()
    expect(text.slice(tailMap![0], tailMap!.at(-1))).toBe('后文')
    // 富块内 JSON 不被映射成教材原文选区
    expect(maps.some(map => text.slice(map[0], map.at(-1)).includes('实验数据'))).toBe(false)
  })
})
