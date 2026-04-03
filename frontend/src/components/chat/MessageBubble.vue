<script setup lang="ts">
import { useAuthStore } from '@/stores/auth'
import BaseAvatar from '@/components/ui/BaseAvatar.vue'
import MarkdownContent from './MarkdownContent.vue'
import MessageActions from './MessageActions.vue'
import LegalBasisSection from '@/components/legal/LegalBasisSection.vue'
import LegalArticlePanel from '@/components/legal/LegalArticlePanel.vue'
import { ref } from 'vue'
import { FileText } from 'lucide-vue-next'
import ImageLightbox from './ImageLightbox.vue'
import type { Message, LegalArticle } from '@/types/chat'

defineProps<{
  message: Message
  legalBasis?: LegalArticle[]
  isLast?: boolean
}>()

defineEmits<{ retry: [] }>()

const authStore = useAuthStore()

const lightboxSrc = ref<string | null>(null)
const lightboxAlt = ref<string>('')

function openLightbox(src: string, alt: string) {
  lightboxSrc.value = src
  lightboxAlt.value = alt
}

function isImage(mimeType: string) {
  return mimeType.startsWith('image/')
}

function rawUrl(fileId: string, filename?: string) {
  if (filename) return `/api/files/${fileId}/${encodeURIComponent(filename)}`
  return `/api/files/${fileId}/raw`
}

// Panel opened via inline citation click
const inlineSelectedIndex = ref<number | null>(null)
</script>

<template>
  <div
    :class="[
      'flex items-end gap-2.5 px-4 py-1.5 animate-fade-up',
      message.role === 'user' ? 'justify-end' : 'justify-start'
    ]"
  >
    <!-- Bot avatar -->
    <BaseAvatar
      v-if="message.role === 'assistant'"
      initials="BS"
      variant="white"
      size="sm"
    />

    <!-- Bubble -->
    <div
      :class="[
        'max-w-[68%] rounded-2xl px-4 py-3 shadow-sm',
        message.role === 'user'
          ? 'bg-brand-blue text-white rounded-br-md'
          : 'bg-white dark:bg-gray-800 border border-border-light dark:border-gray-700 rounded-bl-md'
      ]"
    >
      <!-- User message -->
      <template v-if="message.role === 'user'">
        <!-- Attachments -->
        <div v-if="message.attachments?.length" class="flex flex-wrap gap-2 mb-2">
          <template v-for="att in message.attachments" :key="att.file_id">
            <!-- Image: click to open lightbox -->
            <img
              v-if="isImage(att.mime_type)"
              :src="rawUrl(att.file_id, att.filename)"
              :alt="att.filename"
              class="max-w-[220px] max-h-[160px] rounded-lg object-cover border border-white/20 hover:opacity-90 transition-opacity cursor-pointer"
              @click="openLightbox(rawUrl(att.file_id, att.filename), att.filename)"
            />
            <!-- Document chip: click to view parsed text -->
            <a
              v-else
              :href="rawUrl(att.file_id, att.filename)"
              target="_blank"
              rel="noopener"
              class="flex items-center gap-1.5 bg-white/20 hover:bg-white/30 transition-colors rounded-lg px-2.5 py-1 text-xs font-medium cursor-pointer no-underline text-inherit"
            >
              <FileText :size="12" />
              <span class="max-w-[160px] truncate">{{ att.filename }}</span>
            </a>
          </template>
        </div>

        <!-- Text -->
        <p class="text-sm leading-relaxed whitespace-pre-wrap">{{ message.content }}</p>
      </template>

      <!-- Assistant message: markdown -->
      <template v-else>
        <MarkdownContent
          :content="message.content"
          :legal-basis="legalBasis"
          @legal-ref-click="(idx: number) => inlineSelectedIndex = idx"
        />

        <!-- Legal basis -->
        <LegalBasisSection v-if="legalBasis?.length" :articles="legalBasis" class="mt-3" />

        <!-- Actions -->
        <MessageActions class="mt-2" @retry="$emit('retry')" :content="message.content" />
      </template>
    </div>

    <!-- User avatar -->
    <BaseAvatar
      v-if="message.role === 'user'"
      :initials="authStore.initials"
      variant="blue"
      size="sm"
    />
  </div>

  <!-- Image lightbox -->
  <ImageLightbox
    v-if="lightboxSrc"
    :src="lightboxSrc"
    :alt="lightboxAlt"
    @close="lightboxSrc = null"
  />

  <!-- Panel opened from inline citation click -->
  <LegalArticlePanel
    v-if="inlineSelectedIndex !== null && legalBasis?.[inlineSelectedIndex]"
    :article="legalBasis[inlineSelectedIndex]"
    @close="inlineSelectedIndex = null"
  />
</template>
