<script setup lang="ts">
import { AlertTriangle } from 'lucide-vue-next'

defineProps<{
  title?: string
  message: string
  confirmText?: string
  cancelText?: string
  variant?: 'danger' | 'warning' | 'info'
}>()

defineEmits<{
  confirm: []
  cancel: []
}>()
</script>

<template>
  <Teleport to="body">
    <Transition name="dialog">
      <div class="fixed inset-0 z-50 flex items-center justify-center p-4">
        <!-- Backdrop -->
        <div
          class="absolute inset-0 bg-black/40 backdrop-blur-sm transition-opacity"
          @click="$emit('cancel')"
        />

        <!-- Panel -->
        <div class="relative bg-white dark:bg-gray-800 rounded-2xl shadow-2xl w-full max-w-sm animate-fade-up overflow-hidden">
          <div class="px-6 pt-6 pb-2 flex flex-col items-center text-center">
            <!-- Icon -->
            <div
              :class="[
                'w-12 h-12 rounded-full flex items-center justify-center mb-4',
                variant === 'danger' ? 'bg-red-100 dark:bg-red-900/30' :
                variant === 'warning' ? 'bg-amber-100 dark:bg-amber-900/30' :
                'bg-blue-100 dark:bg-blue-900/30'
              ]"
            >
              <AlertTriangle
                :size="24"
                :class="[
                  variant === 'danger' ? 'text-red-600 dark:text-red-400' :
                  variant === 'warning' ? 'text-amber-600 dark:text-amber-400' :
                  'text-blue-600 dark:text-blue-400'
                ]"
              />
            </div>

            <!-- Title -->
            <h3 class="text-lg font-heading font-bold text-text-primary dark:text-gray-100 mb-2">
              {{ title || 'Xác nhận' }}
            </h3>

            <!-- Message -->
            <p class="text-sm text-text-secondary dark:text-gray-400 leading-relaxed">
              {{ message }}
            </p>
          </div>

          <!-- Actions -->
          <div class="flex gap-3 px-6 py-5">
            <button
              class="flex-1 px-4 py-2.5 text-sm font-medium rounded-xl border border-border-light dark:border-gray-600 text-text-secondary dark:text-gray-300 hover:bg-gray-50 dark:hover:bg-gray-700 transition-colors"
              @click="$emit('cancel')"
            >
              {{ cancelText || 'Hủy' }}
            </button>
            <button
              :class="[
                'flex-1 px-4 py-2.5 text-sm font-medium rounded-xl text-white transition-colors',
                variant === 'danger'
                  ? 'bg-red-600 hover:bg-red-700'
                  : 'bg-brand-blue hover:bg-brand-blue/90'
              ]"
              @click="$emit('confirm')"
            >
              {{ confirmText || 'Xác nhận' }}
            </button>
          </div>
        </div>
      </div>
    </Transition>
  </Teleport>
</template>
