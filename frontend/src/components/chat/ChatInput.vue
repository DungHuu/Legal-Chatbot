<script setup lang="ts">
import { ref } from 'vue'
import { useChatStore } from '@/stores/chat'
import { useAutoResize } from '@/composables/useAutoResize'
import { Send, Square, Mic, MicOff, Paperclip, X, FileText, Loader2 } from 'lucide-vue-next'
import { uploadFile } from '@/api/chat'
import type { VoiceState } from '@/composables/useVoiceChat'

const props = defineProps<{
  voiceState?: VoiceState
}>()

const emit = defineEmits<{
  send: [question: string]
  'voice-start': []
  'voice-stop': []
}>()

const chatStore = useChatStore()

const input = ref('')
const textareaRef = ref<HTMLTextAreaElement | null>(null)
const fileInputRef = ref<HTMLInputElement | null>(null)
const isUploading = ref(false)
const uploadError = ref('')
const { resize } = useAutoResize(textareaRef)

const ACCEPTED = '.pdf,.docx,.txt,.csv,.md,.png,.jpg,.jpeg,.webp'

function handleSend() {
  const q = input.value.trim()
  if (!q || chatStore.isStreaming) return
  emit('send', q)
  input.value = ''
  if (textareaRef.value) {
    textareaRef.value.style.height = 'auto'
  }
}

function handleKeydown(e: KeyboardEvent) {
  if (e.key === 'Enter' && !e.shiftKey) {
    e.preventDefault()
    handleSend()
  }
}

function toggleVoice() {
  if (props.voiceState && props.voiceState !== 'idle') {
    emit('voice-stop')
  } else {
    emit('voice-start')
  }
}

function openFilePicker() {
  uploadError.value = ''
  fileInputRef.value?.click()
}

async function handleFileChange(e: Event) {
  const file = (e.target as HTMLInputElement).files?.[0]
  if (!file) return
  // Reset input so same file can be re-selected
  ;(e.target as HTMLInputElement).value = ''

  isUploading.value = true
  uploadError.value = ''
  try {
    const attachment = await uploadFile(file, chatStore.convId)
    chatStore.addPendingFile(attachment)
  } catch (err: unknown) {
    uploadError.value = (err as Error).message || 'Upload thất bại'
  } finally {
    isUploading.value = false
  }
}
</script>

<template>
  <div class="px-4 pb-4 pt-2">
    <div class="max-w-3xl mx-auto">

      <!-- Pending file chips -->
      <div v-if="chatStore.pendingFiles.length" class="flex flex-wrap gap-2 mb-2">
        <div
          v-for="f in chatStore.pendingFiles"
          :key="f.file_id"
          class="flex items-center gap-1.5 bg-blue-50 dark:bg-blue-900/30 border border-blue-200 dark:border-blue-700
            text-blue-700 dark:text-blue-300 rounded-lg px-2.5 py-1 text-xs font-medium"
        >
          <FileText :size="12" />
          <span class="max-w-[160px] truncate">{{ f.filename }}</span>
          <button
            class="hover:text-red-500 transition-colors ml-0.5"
            :title="`Bỏ ${f.filename}`"
            @click="chatStore.removePendingFile(f.file_id)"
          >
            <X :size="12" />
          </button>
        </div>
      </div>

      <!-- Error message -->
      <p v-if="uploadError" class="text-xs text-red-500 mb-1.5">{{ uploadError }}</p>

      <div class="flex items-end gap-2 bg-white dark:bg-gray-800 border border-border-light dark:border-gray-700 rounded-2xl px-4 py-3
        shadow-lg focus-within:ring-2 focus-within:ring-brand-blue/20 focus-within:border-brand-blue transition-all">

        <!-- Hidden file input -->
        <input
          ref="fileInputRef"
          type="file"
          :accept="ACCEPTED"
          class="hidden"
          @change="handleFileChange"
        />

        <!-- Upload button -->
        <button
          :disabled="isUploading || chatStore.isStreaming"
          class="w-9 h-9 flex items-center justify-center rounded-xl transition-colors flex-shrink-0
            bg-gray-100 dark:bg-gray-700 text-gray-500 dark:text-gray-400
            hover:bg-gray-200 dark:hover:bg-gray-600 hover:text-brand-blue
            disabled:opacity-30 disabled:cursor-not-allowed"
          title="Đính kèm file"
          @click="openFilePicker"
        >
          <Loader2 v-if="isUploading" :size="16" class="animate-spin" />
          <Paperclip v-else :size="16" />
        </button>

        <textarea
          ref="textareaRef"
          v-model="input"
          rows="1"
          placeholder="Nhập câu hỏi..."
          class="flex-1 resize-none bg-transparent text-sm text-text-body dark:text-gray-200 placeholder:text-text-light dark:placeholder:text-gray-500
            outline-none font-medium leading-relaxed max-h-[150px]"
          @keydown="handleKeydown"
          @input="resize"
        />

        <!-- Voice button -->
        <button
          class="w-9 h-9 flex items-center justify-center rounded-xl transition-colors flex-shrink-0"
          :class="voiceState && voiceState !== 'idle'
            ? 'bg-accent-red text-white hover:bg-red-700 voice-active'
            : 'bg-gray-100 dark:bg-gray-700 text-gray-500 dark:text-gray-400 hover:bg-gray-200 dark:hover:bg-gray-600 hover:text-brand-blue'"
          :title="voiceState && voiceState !== 'idle' ? 'Dừng voice' : 'Nói chuyện'"
          @click="toggleVoice"
        >
          <MicOff v-if="voiceState && voiceState !== 'idle'" :size="16" />
          <Mic v-else :size="16" />
        </button>

        <!-- Stop streaming button -->
        <button
          v-if="chatStore.isStreaming"
          class="w-9 h-9 flex items-center justify-center rounded-xl bg-accent-red text-white hover:bg-red-700 transition-colors flex-shrink-0"
          title="Dừng"
          @click="$emit('send', '__stop__')"
        >
          <Square :size="16" fill="currentColor" />
        </button>
        <!-- Send button -->
        <button
          v-else
          :disabled="!input.trim()"
          class="w-9 h-9 flex items-center justify-center rounded-xl bg-brand-blue text-white
            hover:bg-brand-blue-light disabled:opacity-30 disabled:cursor-not-allowed transition-colors flex-shrink-0"
          @click="handleSend"
        >
          <Send :size="16" />
        </button>
      </div>
      <p class="text-center text-[0.68rem] text-text-light dark:text-gray-500 mt-2">
        Enter để gửi, Shift+Enter để xuống dòng
      </p>
    </div>
  </div>
</template>

<style scoped>
.voice-active {
  animation: pulse-voice 1.5s ease-in-out infinite;
}

@keyframes pulse-voice {
  0%, 100% { box-shadow: 0 0 0 0 rgba(239, 68, 68, 0.4); }
  50% { box-shadow: 0 0 0 8px rgba(239, 68, 68, 0); }
}
</style>
