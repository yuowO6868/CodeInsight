/**
 * 用户级工作区动作编排：把「项目上下文 / 会话选择 / 新建启动界面 / 中栏模块 / 左侧展开」分开。
 * 组件只调用这里的动作，store 之间不互相反向依赖组件。
 */
import * as conversationsApi from '../api/conversations'
import { chatStore } from './chatStore'
import { conversationTreeStore } from './conversationTreeStore'
import { layoutStore } from './layoutStore'
import { projectStore } from './projectStore'
import { sidebarUiStore } from './sidebarUiStore'
import { viewStore } from './viewStore'
import { activateWorkbench } from './workbenchStore'

export async function focusProject(projectId: number): Promise<void> {
  if (projectStore.getState().currentProjectId !== projectId) {
    await projectStore.getState().focusProject(projectId)
  }
  sidebarUiStore.getState().expandProject(projectId)
}

/** 启动界面里切换项目：只更新项目上下文与选中项，不打开、也不创建会话。 */
export async function chooseComposeProject(projectId: number | null): Promise<void> {
  if (projectId === null) {
    chatStore.getState().setComposeProject(null)
    return
  }
  chatStore.getState().setComposeProject(projectId)
  sidebarUiStore.getState().expandProject(projectId)
  if (projectStore.getState().currentProjectId !== projectId) {
    await projectStore.getState().focusProject(projectId, { activateConversation: false })
  }
  if (typeof indexedDB !== 'undefined') await activateWorkbench(`project:${projectId}`)
}

export async function openConversation(projectId: number, conversationId: string, focusRequest?: string): Promise<void> {
  if (projectStore.getState().currentProjectId !== projectId) {
    await projectStore.getState().focusProject(projectId, { activateConversation: false })
  }
  sidebarUiStore.getState().expandProject(projectId)
  await chatStore.getState().openConversation(projectId, conversationId, focusRequest)
  viewStore.getState().setCenterTab('chat')
  if (layoutStore.getState().viewport < 1280) layoutStore.setState({ left: false })
}

/** 点击「新建对话」：进入独立空白启动界面，不调用任何创建会话接口。 */
export async function newConversation(projectId: number): Promise<void> {
  if (projectStore.getState().currentProjectId !== projectId) {
    await projectStore.getState().focusProject(projectId, { activateConversation: false })
  }
  sidebarUiStore.getState().expandProject(projectId)
  chatStore.getState().startCompose(projectId, { fresh: true })
  viewStore.getState().setCenterTab('chat')
  if (layoutStore.getState().viewport < 1280) layoutStore.setState({ left: false })
  if (typeof indexedDB !== 'undefined') await activateWorkbench(`project:${projectId}`)
}

export async function deleteConversation(projectId: number, conversationId: string): Promise<void> {
  const chat = chatStore.getState()
  const wasActive = chat.projectId === projectId && chat.conversationId === conversationId
  await conversationsApi.deleteConversation(projectId, conversationId)
  conversationTreeStore.getState().removeLocal(projectId, conversationId)
  await chatStore.getState().forgetConversation(projectId, conversationId)
  // 确保后台轮询/其它标签页看到的缓存也同步移除，再在必要时补刷当前列表。
  if (wasActive && projectStore.getState().currentProjectId === projectId) {
    await conversationTreeStore.getState().refresh(true)
    const next = conversationTreeStore.getState().byProject[projectId]?.[0]
    if (next) {
      await chatStore.getState().openConversation(projectId, next.id)
    } else {
      chatStore.getState().startCompose(projectId)
      if (typeof indexedDB !== 'undefined') await activateWorkbench(`project:${projectId}`)
    }
  }
}

export function revealRightPanel(): void {
  layoutStore.getState().showRight()
}
