import { useCallback, useMemo, useState } from 'react'
import { useNavigate } from '@tanstack/react-router'

import { useContainer, useContainerStore } from '@/app/bootstrap/container-context'
import { useConversationRoute } from '@/app/chat/useConversationRoute'
import { PromptCatalogArea } from '@/app/chat/PromptCatalogArea'
import { useSkillCommands, useSkillDeepLink, type SkillDeepLinkView } from '@/app/chat/slash-commands'
import type { ConversationId, MessageId } from '@/shared/kernel/branded'
import { PendingTurnNotice } from '@/domains/conversation/presentation/PendingTurnNotice'
import { UnknownConversation } from '@/domains/conversation/presentation/UnknownConversation'
import type { ComposerCommands } from '@/domains/messaging/presentation/useSlashCommandMenu'
import { ChatPanel } from '@/domains/messaging/presentation/ChatPanel'
import type { AnswerPresentation } from '@/domains/messaging/presentation/MessageBubble'
import { FeedbackControls } from '@/domains/feedback/presentation/FeedbackControls'
import { isLocalInference, providerOf } from '@/domains/model-config/domain/public'
import { AnswerModelLabel } from '@/domains/model-config/presentation/AnswerModelLabel'
import { ComposerModelPicker } from '@/domains/model-config/presentation/ComposerModelPicker'

// A preset button chooses its skill in the composer: the draft becomes `/<name> `, whose fields take the ids.
const usePresetSkillDraft = (commands: ComposerCommands | undefined, deepLink: SkillDeepLinkView) => {
  const [presetDraft, setPresetDraft] = useState<{ readonly text: string } | null>(null)
  const names = useMemo(() => new Set((commands?.options ?? []).map((option) => option.name)), [commands])
  const onPick = useCallback((name: string) => setPresetDraft({ text: `/${name} ` }), [])
  const skill = useMemo(() => ({ names, onPick }), [names, onPick])
  const acknowledgeDeepLinkDraft = deepLink.acknowledgeDraft
  const acknowledgeDraft = useCallback(() => {
    setPresetDraft(null)
    acknowledgeDeepLinkDraft()
  }, [acknowledgeDeepLinkDraft])

  return { skill, acknowledgeDraft, draftRequest: deepLink.draftRequest ?? presetDraft }
}

// The catalog never changes after bootstrap, so neither does this object (`MessageBubble` is memoised on it).
const useAnswerPresentation = (): AnswerPresentation => {
  const { catalog } = useContainerStore('modelConfig').profile

  return useMemo(
    () => ({
      renderSource: (source) => (
        <AnswerModelLabel modelId={source.id} modelName={source.name} providerId={source.providerId} unpriced={source.unpriced} />
      ),
      hidesCost: (model) => isLocalInference(catalog, model.providerId ?? providerOf(catalog, model.id)),
    }),
    [catalog],
  )
}

export type ConversationViewProps = {
  /** Null at `/chat/ui`, which is a new, unsaved conversation (FR-CONV-011). */
  readonly conversationId: ConversationId | null
}

// Both chat routes render this. The composition root is where `conv`, `messaging` and
// `prompt-catalog` meet: no context imports another, so the pending-turn notice, the transcript
// and the preset bar are all joined here instead (DESIGN-002 §3 / `PromptCatalogArea`).
export function ConversationView({ conversationId }: ConversationViewProps) {
  const { bootstrap, conversations, promptCatalog, replyNotifications } = useContainer()
  const { inputEnabled } = useContainerStore('identity')
  const { pendingTurn, unknownId } = useContainerStore('conversations')
  const { configuredModel } = useContainerStore('chatSession')
  const commands = useSkillCommands()
  const answers = useAnswerPresentation()
  const navigate = useNavigate()

  useConversationRoute(conversationId)
  const deepLink = useSkillDeepLink(commands, conversationId)
  const preset = usePresetSkillDraft(commands, deepLink)

  const startNew = useCallback(() => {
    conversations.dismissUnknownId()
    void navigate({ to: '/ui', replace: true })
  }, [conversations, navigate])

  const retry = useCallback(() => {
    conversations.retryPendingTurn()
  }, [conversations])

  const onMessageSent = useCallback(
    (text: string) => {
      promptCatalog.detectFromMessage(text)
      replyNotifications.userSent()
    },
    [promptCatalog, replyNotifications],
  )

  // Identity-stable on purpose: `MessageBubble` is memoised on this prop, so a fresh closure per
  // render would re-parse every message's Markdown on every snapshot.
  const feedbackControls = useCallback(
    (messageId: MessageId) => <FeedbackControls messageId={messageId} />,
    [],
  )
  const renderFeedback = bootstrap.feedbackEnabled ? feedbackControls : undefined

  // FR-MSG-008: only the id this route actually asked for gets the recovery state.
  if (unknownId !== null && unknownId === conversationId) {
    return <UnknownConversation onStartNew={startNew} />
  }

  return (
    <div className="flex h-full min-h-0 flex-col">
      <PendingTurnNotice watch={pendingTurn} onRetry={retry} />
      <ChatPanel
        inputEnabled={inputEnabled}
        onMessageSent={onMessageSent}
        presetArea={deepLink.showPresets ? <PromptCatalogArea /> : <PromptCatalogArea skill={preset.skill} />}
        commands={commands}
        draftRequest={preset.draftRequest}
        onDraftRequestApplied={preset.acknowledgeDraft}
        composerToolbar={bootstrap.enableConfigSidebar ? <ComposerModelPicker configuredModel={configuredModel} /> : undefined}
        {...(renderFeedback === undefined ? {} : { renderFeedback })}
        answers={answers}
      />
    </div>
  )
}
