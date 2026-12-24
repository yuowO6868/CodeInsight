/**
 * 渲染经过白名单清洗的 SVG AST（见 svgSanitize.ts）。
 * 用 React 元素树重建，不调用 dangerouslySetInnerHTML；支持放大查看与响应式缩放。
 */
import { createElement, memo, useEffect, useRef, type ReactNode } from 'react'
import type { SvgNode } from './svgSanitize'

function reactAttrs(attrs: Record<string, string>): Record<string, string> {
  const out: Record<string, string> = {}
  for (const [name, value] of Object.entries(attrs)) {
    if (name === 'xmlns' || name.startsWith('xmlns:')) continue
    let key = name
    if (!name.startsWith('aria-') && !name.startsWith('data-') && name.includes('-')) {
      key = name.replace(/-([a-z])/g, (_, char: string) => char.toUpperCase())
    }
    out[key] = value
  }
  return out
}

function renderNode(node: SvgNode, key: string, root = false): ReactNode {
  const children = node.children.map((child, index) =>
    typeof child === 'string' ? child : renderNode(child, `${key}-${index}`),
  )
  const attrs = reactAttrs(node.attrs)
  if (root) {
    attrs.role = attrs.role ?? 'img'
    attrs.focusable = 'false'
  }
  return createElement(node.tag, { ...attrs, key }, ...children)
}

export const SvgBlock = memo(function SvgBlock({ root }: { root: SvgNode }) {
  const dialog = useRef<HTMLDialogElement>(null)
  useEffect(() => () => dialog.current?.close(), [])
  const main = renderNode(root, 'svg', true)
  return (
    <figure className="rich-block rich-svg" data-rich-block="svg">
      <div className="rich-svg-frame">{main}</div>
      <div className="rich-figure-bar">
        <button
          type="button"
          className="rich-zoom-trigger"
          aria-label="放大图形"
          onClick={() => dialog.current?.showModal()}
        >
          放大查看
        </button>
      </div>
      <dialog ref={dialog} className="rich-figure-dialog" aria-label="放大图形">
        <div className="rich-figure-dialog-header">
          <strong>图形</strong>
          <button type="button" autoFocus onClick={() => dialog.current?.close()}>
            关闭图形
          </button>
        </div>
        <div className="rich-figure-dialog-scroll">{renderNode(root, 'svg-zoom', true)}</div>
      </dialog>
    </figure>
  )
})

export default SvgBlock
