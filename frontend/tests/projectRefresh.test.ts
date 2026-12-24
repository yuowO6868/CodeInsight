/** 当前项目状态的轻量轮询：后台索引推进后刷新文件、版本与项目摘要。 */
import { beforeEach, describe, expect, it, vi } from 'vitest'
import type { ProjectDetail } from '../src/api/types'

const getProject = vi.fn()
const getProjectFiles = vi.fn()

vi.mock('../src/api/dataSource', () => ({
  api: {
    listProjects: vi.fn(async () => []),
    getProject: (...args: unknown[]) => getProject(...args),
    getProjectFiles: (...args: unknown[]) => getProjectFiles(...args),
    listProjectSymbols: vi.fn(async () => ({ items: [], total: 0 })),
  },
  isMockMode: false,
}))

const { projectStore } = await import('../src/store/projectStore')
const { workbenchStore } = await import('../src/store/workbenchStore')

function detail(overrides: Partial<ProjectDetail> = {}): ProjectDetail {
  return {
    id: 1,
    name: 'demo',
    root_path: '/d',
    head_commit: 'old',
    head_branch: 'main',
    indexed_at: '2026-10-26',
    index_epoch: 1,
    files: 1,
    symbols: 1,
    chunks: 1,
    edges: 0,
    concepts: 0,
    concept_instances: 0,
    status: 'stale',
    source_available: true,
    index_error: null,
    ...overrides,
  }
}

beforeEach(() => {
  getProject.mockReset()
  getProjectFiles.mockReset()
  projectStore.setState({
    currentProjectId: 1,
    currentDetail: detail(),
    files: [{ path: 'old.py', language: 'python', role: 'source', content_sha256: '', size_bytes: 0, line_count: 0, symbol_count: 0 }],
    projects: [{ id: 1, name: 'demo', root_path: '/d', head_commit: 'old', head_branch: 'main', indexed_at: '2026-10-26', index_epoch: 1, files: 1, symbols: 1, chunks: 1 }],
    indexActivities: {},
    importing: false,
  })
  workbenchStore.getState().setIndexVersion('old')
})

describe('projectStore.refreshIndexState', () => {
  it('后台索引推进后刷新当前详情、文件与工作区版本', async () => {
    getProject.mockResolvedValue(detail({ status: 'ready', head_commit: 'new', index_epoch: 2, files: 2, symbols: 3 }))
    getProjectFiles.mockResolvedValue([
      { path: 'new.py', language: 'python', role: 'source', content_sha256: '', size_bytes: 0, line_count: 0, symbol_count: 3 },
    ])

    await projectStore.getState().refreshIndexState()

    expect(projectStore.getState().currentDetail).toMatchObject({ status: 'ready', head_commit: 'new', index_epoch: 2 })
    expect(projectStore.getState().files.map(file => file.path)).toEqual(['new.py'])
    expect(projectStore.getState().projects[0]).toMatchObject({ head_commit: 'new', index_epoch: 2, files: 2 })
    expect(workbenchStore.getState().indexVersion).toBe('new')
  })

  it('状态和版本都没变时不做额外刷新', async () => {
    getProject.mockResolvedValue(detail())
    await projectStore.getState().refreshIndexState()
    expect(getProjectFiles).not.toHaveBeenCalled()
    expect(projectStore.getState().files.map(file => file.path)).toEqual(['old.py'])
  })
})
