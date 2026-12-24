import type { LearningTarget } from '../../api/types'

export function resolveLearningLink(
  href: string | undefined,
  targets: readonly LearningTarget[],
  streaming = false,
) {
  if (streaming || !href || !/^\/learn\/[A-Za-z0-9_-]+(?:#[A-Za-z0-9_-]+)?$/.test(href))
    return null
  return targets.find((target) => target.href === href) ?? null
}
