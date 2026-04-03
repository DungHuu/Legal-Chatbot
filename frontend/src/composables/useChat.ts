import { ref } from 'vue'
import { streamChat } from '@/api/chat'
import { useChatStore } from '@/stores/chat'
import { useConversationsStore } from '@/stores/conversations'
import { useUiStore } from '@/stores/ui'
import type { SSEEvent } from '@/types/chat'

// Typewriter: characters rendered per animation frame (~60fps).
// 2 chars/frame ≈ 120 chars/s — smooth and readable.
const CHARS_PER_FRAME = 2

export function useChat() {
  const chatStore = useChatStore()
  const convStore = useConversationsStore()
  const uiStore = useUiStore()
  const abortController = ref<AbortController | null>(null)

  async function sendMessage(question: string) {
    if (!question.trim()) return

    // If already streaming, detach the old stream (let it finish in background)
    // so the backend can complete processing and save the conversation.
    // The stale detection (isStale) will prevent it from writing to the store.
    if (chatStore.isStreaming) {
      chatStore.isStreaming = false
      chatStore.streamingText = ''
      // Don't abort — let backend finish and save. Just detach.
      abortController.value = null
    }

    chatStore.isStreaming = true
    chatStore.streamingText = ''
    chatStore.legalBasis = []
    chatStore.webResults = []
    chatStore.suggestions = []

    // Snapshot pending files then clear — server will mark them attached
    const attachments = [...chatStore.pendingFiles]
    chatStore.clearPendingFiles()

    const userMsg = {
      role: 'user' as const,
      content: question,
      timestamp: new Date().toISOString(),
      ...(attachments.length ? { attachments } : {}),
    }
    chatStore.addMessage(userMsg)

    abortController.value = new AbortController()
    // Capture the convId at the time of sending — if user switches conversation
    // mid-stream, we can detect staleness and ignore late-arriving events.
    const streamConvId = chatStore.convId

    // Character buffer: SSE chunks arrive in bursts, we render char-by-char
    let charBuffer = ''
    let typewriterRunning = false
    let typewriterDone = false

    // Queued events: done + updates arrive while typewriter is still going
    let pendingDone: SSEEvent | null = null
    let pendingLegalUpdate: SSEEvent | null = null
    let pendingSuggestions: string[] | null = null
    let doneFlushed = false

    /** Check if user has navigated away from this conversation */
    function isStale() {
      return chatStore.convId !== streamConvId
    }

    function flushPendingEvents() {
      if (pendingDone) {
        // If user already switched to a different conversation, don't touch the store
        if (isStale()) {
          pendingDone = null
          return
        }

        const event = pendingDone
        pendingDone = null
        doneFlushed = true
        const finalResponse = event.final_response || chatStore.streamingText
        chatStore.finalizeAssistantMessage(finalResponse, event.sources || [])
        chatStore.setDoneData({
          conv_id: event.conv_id!,
          legal_basis: event.legal_basis || [],
          web_results: event.web_results || [],
          sources: event.sources || [],
          suggestions: pendingSuggestions || event.suggestions || [],
          warnings: event.warnings || [],
        })

        if ((event.web_results || []).length > 0) {
          uiStore.hasWebResults = true
          uiStore.webSidebarOpen = true
        }

        // Apply updates that arrived during typewriter
        if (pendingLegalUpdate?.legal_basis?.length) {
          chatStore.updateLegalBasis(pendingLegalUpdate.legal_basis)
          pendingLegalUpdate = null
        }
        pendingSuggestions = null

        convStore.fetchConversations()
      }
    }

    function runTypewriter() {
      if (typewriterRunning) return
      typewriterRunning = true

      function tick() {
        // If user switched away, drain buffer silently without updating store
        if (isStale()) {
          charBuffer = ''
          typewriterRunning = false
          return
        }

        if (charBuffer.length === 0) {
          typewriterRunning = false
          // Buffer drained — if SSE is done, flush pending events
          if (typewriterDone) {
            flushPendingEvents()
          }
          return
        }

        // Emit a few characters per frame for smooth typing
        const chars = charBuffer.slice(0, CHARS_PER_FRAME)
        charBuffer = charBuffer.slice(CHARS_PER_FRAME)
        chatStore.appendStreamingText(chars)

        requestAnimationFrame(tick)
      }

      requestAnimationFrame(tick)
    }

    try {
      await streamChat(
        {
          question,
          messages: chatStore.messages.slice(0, -1),
          conv_id: chatStore.convId,
        },
        {
          onChunk(text: string) {
            if (isStale()) return
            charBuffer += text
            runTypewriter()
          },
          onDone(event: SSEEvent) {
            pendingDone = event
            typewriterDone = true
            // If typewriter already finished (buffer empty), flush now
            if (!typewriterRunning && charBuffer.length === 0) {
              flushPendingEvents()
            }
          },
          onLegalBasisUpdate(event: SSEEvent) {
            if (isStale()) return
            if (doneFlushed) {
              if (event.legal_basis?.length) {
                chatStore.updateLegalBasis(event.legal_basis)
              }
            } else {
              pendingLegalUpdate = event
            }
          },
          onSuggestionsUpdate(event: SSEEvent) {
            if (isStale()) return
            if (doneFlushed) {
              if (event.suggestions?.length) {
                chatStore.updateSuggestions(event.suggestions)
              }
            } else {
              pendingSuggestions = event.suggestions || null
            }
          },
          onError(error: string) {
            if (isStale()) return
            chatStore.streamingText = ''
            chatStore.addMessage({
              role: 'assistant',
              content: `Error: ${error}`,
              timestamp: new Date().toISOString(),
            })
          },
        },
        abortController.value.signal,
      )

      // SSE stream closed: wait for typewriter to drain remaining chars
      typewriterDone = true
      if (typewriterRunning || charBuffer.length > 0) {
        // Typewriter is still rendering — it will call flushPendingEvents when done
        await new Promise<void>((resolve) => {
          const check = setInterval(() => {
            if (isStale() || (!typewriterRunning && charBuffer.length === 0)) {
              clearInterval(check)
              if (!isStale()) flushPendingEvents()
              resolve()
            }
          }, 50)
        })
      } else {
        flushPendingEvents()
      }
    } catch (e: unknown) {
      if ((e as Error).name !== 'AbortError') {
        if (!isStale()) {
          chatStore.streamingText = ''
          chatStore.addMessage({
            role: 'assistant',
            content: `Error: ${(e as Error).message}`,
            timestamp: new Date().toISOString(),
          })
        }
      }
    } finally {
      if (!isStale()) {
        chatStore.isStreaming = false
      } else {
        // Stream finished but user already switched conversation.
        // Refresh sidebar after a short delay so the backend has time to
        // save the old conversation and it appears in history.
        setTimeout(() => convStore.fetchConversations(), 2000)
      }
      abortController.value = null
    }
  }

  function stopStreaming() {
    abortController.value?.abort()
  }

  async function retryLastMessage() {
    const msgs = chatStore.messages
    if (msgs.length < 2) return
    // Remove last assistant message
    const lastAssistant = msgs[msgs.length - 1]
    if (lastAssistant.role === 'assistant') {
      msgs.pop()
    }
    // Get last user message
    const lastUser = msgs[msgs.length - 1]
    if (lastUser?.role === 'user') {
      msgs.pop()
      await sendMessage(lastUser.content)
    }
  }

  return {
    sendMessage,
    stopStreaming,
    retryLastMessage,
  }
}
