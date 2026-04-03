import { defineStore } from 'pinia'
import { ref } from 'vue'
import type { Attachment, Message, LegalArticle, WebResult, Source } from '@/types/chat'
import { useUiStore } from '@/stores/ui'

function generateConvId(): string {
  const now = new Date()
  const date = now.toISOString().slice(0, 10).replace(/-/g, '')
  const time = now.toTimeString().slice(0, 8).replace(/:/g, '')
  const hex = Math.floor(Math.random() * 0xffffff).toString(16).padStart(6, '0')
  return `${date}_${time}_${hex}`
}

export const useChatStore = defineStore('chat', () => {
  const convId = ref<string>(generateConvId())
  const messages = ref<Message[]>([])
  const isStreaming = ref(false)
  const streamingText = ref('')
  const sources = ref<Source[]>([])
  const legalBasis = ref<LegalArticle[]>([])
  const webResults = ref<WebResult[]>([])
  const suggestions = ref<string[]>([])
  const warnings = ref<string[]>([])
  const defaultSuggestions = ref<string[]>([])
  const pendingFiles = ref<Attachment[]>([])

  function addMessage(msg: Message) {
    messages.value.push(msg)
  }

  function appendStreamingText(text: string) {
    streamingText.value += text
  }

  function finalizeAssistantMessage(finalResponse: string, msgSources: Source[]) {
    streamingText.value = ''
    messages.value.push({
      role: 'assistant',
      content: finalResponse,
      sources: msgSources,
      timestamp: new Date().toISOString(),
    })
  }

  function setDoneData(data: {
    conv_id: string
    legal_basis: LegalArticle[]
    web_results: WebResult[]
    sources: Source[]
    suggestions: string[]
    warnings: string[]
  }) {
    convId.value = data.conv_id
    legalBasis.value = data.legal_basis
    webResults.value = data.web_results
    sources.value = data.sources
    suggestions.value = data.suggestions
    warnings.value = data.warnings

    // Persist metadata into the last assistant message
    const lastMsg = messages.value[messages.value.length - 1]
    if (lastMsg && lastMsg.role === 'assistant') {
      lastMsg.legal_basis = data.legal_basis
      lastMsg.web_results = data.web_results
      lastMsg.suggestions = data.suggestions
    }
  }

  function updateLegalBasis(newBasis: LegalArticle[]) {
    legalBasis.value = newBasis

    // Update the last assistant message with enriched legal basis
    const lastMsg = messages.value[messages.value.length - 1]
    if (lastMsg && lastMsg.role === 'assistant') {
      lastMsg.legal_basis = newBasis
    }
  }

  function updateSuggestions(newSuggestions: string[]) {
    suggestions.value = newSuggestions

    const lastMsg = messages.value[messages.value.length - 1]
    if (lastMsg && lastMsg.role === 'assistant') {
      lastMsg.suggestions = newSuggestions
    }
  }

  function addPendingFile(file: Attachment) {
    pendingFiles.value.push(file)
  }

  function removePendingFile(fileId: string) {
    pendingFiles.value = pendingFiles.value.filter(f => f.file_id !== fileId)
  }

  function clearPendingFiles() {
    pendingFiles.value = []
  }

  function startNewChat() {
    convId.value = generateConvId()
    messages.value = []
    streamingText.value = ''
    isStreaming.value = false
    sources.value = []
    legalBasis.value = []
    webResults.value = []
    suggestions.value = []
    warnings.value = []
    pendingFiles.value = []

    // Reset web sidebar
    const uiStore = useUiStore()
    uiStore.hasWebResults = false
    uiStore.webSidebarOpen = false
  }

  function loadConversation(id: string, msgs: Message[]) {
    convId.value = id
    messages.value = msgs
    streamingText.value = ''
    isStreaming.value = false
    pendingFiles.value = []

    // Restore metadata from the last assistant message (if saved)
    const lastAssistant = [...msgs].reverse().find((m) => m.role === 'assistant')
    legalBasis.value = lastAssistant?.legal_basis ?? []
    webResults.value = lastAssistant?.web_results ?? []
    suggestions.value = lastAssistant?.suggestions ?? []
    sources.value = lastAssistant?.sources ?? []
    warnings.value = []

    // Restore web sidebar visibility
    const uiStore = useUiStore()
    if (webResults.value.length > 0) {
      uiStore.hasWebResults = true
      uiStore.webSidebarOpen = true
    } else {
      uiStore.hasWebResults = false
      uiStore.webSidebarOpen = false
    }
  }

  return {
    convId,
    messages,
    isStreaming,
    streamingText,
    sources,
    legalBasis,
    webResults,
    suggestions,
    warnings,
    defaultSuggestions,
    pendingFiles,
    addMessage,
    appendStreamingText,
    finalizeAssistantMessage,
    setDoneData,
    updateLegalBasis,
    updateSuggestions,
    startNewChat,
    loadConversation,
    addPendingFile,
    removePendingFile,
    clearPendingFiles,
  }
})
