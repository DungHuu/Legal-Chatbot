<script setup lang="ts">
import { ref, onMounted, onUnmounted } from 'vue'
import { X } from 'lucide-vue-next'

const props = defineProps<{
  src: string
  alt?: string
}>()

const emit = defineEmits<{ close: [] }>()

const scale = ref(1)
const translateX = ref(0)
const translateY = ref(0)

const isDragging = ref(false)
const dragStart = ref({ x: 0, y: 0 })

const MIN_SCALE = 0.5
const MAX_SCALE = 5

function onWheel(e: WheelEvent) {
  e.preventDefault()
  const delta = e.deltaY > 0 ? -0.15 : 0.15
  const next = Math.min(MAX_SCALE, Math.max(MIN_SCALE, scale.value + delta))
  // Reset pan khi thu về nhỏ hơn 1
  if (next <= 1) {
    translateX.value = 0
    translateY.value = 0
  }
  scale.value = next
}

function onMouseDown(e: MouseEvent) {
  if (scale.value <= 1) return
  isDragging.value = true
  dragStart.value = { x: e.clientX - translateX.value, y: e.clientY - translateY.value }
}

function onMouseMove(e: MouseEvent) {
  if (!isDragging.value) return
  translateX.value = e.clientX - dragStart.value.x
  translateY.value = e.clientY - dragStart.value.y
}

function onMouseUp() {
  isDragging.value = false
}

function onKeydown(e: KeyboardEvent) {
  if (e.key === 'Escape') emit('close')
}

onMounted(() => window.addEventListener('keydown', onKeydown))
onUnmounted(() => window.removeEventListener('keydown', onKeydown))
</script>

<template>
  <!-- Overlay -->
  <Teleport to="body">
    <div
      class="fixed inset-0 z-50 flex items-center justify-center bg-black/80 backdrop-blur-sm"
      @click.self="emit('close')"
    >
      <!-- Close button -->
      <button
        class="absolute top-4 right-4 text-white/80 hover:text-white bg-black/40 hover:bg-black/60 rounded-full p-1.5 transition-colors z-10"
        @click="emit('close')"
      >
        <X :size="20" />
      </button>

      <!-- Zoom hint -->
      <span class="absolute bottom-4 left-1/2 -translate-x-1/2 text-white/50 text-xs select-none">
        Lăn chuột để zoom · Kéo để di chuyển · ESC để đóng
      </span>

      <!-- Image -->
      <img
        :src="props.src"
        :alt="props.alt"
        draggable="false"
        :style="{
          transform: `scale(${scale}) translate(${translateX / scale}px, ${translateY / scale}px)`,
          cursor: scale > 1 ? (isDragging ? 'grabbing' : 'grab') : 'default',
          transition: isDragging ? 'none' : 'transform 0.15s ease',
          maxWidth: '90vw',
          maxHeight: '90vh',
          objectFit: 'contain',
          userSelect: 'none',
        }"
        @wheel="onWheel"
        @mousedown="onMouseDown"
        @mousemove="onMouseMove"
        @mouseup="onMouseUp"
        @mouseleave="onMouseUp"
      />
    </div>
  </Teleport>
</template>
