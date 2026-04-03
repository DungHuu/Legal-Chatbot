<script setup lang="ts">
import { computed, onMounted, ref, watch, nextTick } from 'vue'
import { renderMarkdown } from '@/lib/markdown'
import type { LegalArticle } from '@/types/chat'

const props = defineProps<{
  content: string
  legalBasis?: LegalArticle[]
}>()

const emit = defineEmits<{
  'legal-ref-click': [index: number]
}>()

const containerRef = ref<HTMLElement | null>(null)
const html = computed(() => renderMarkdown(props.content))

function addCopyButtons() {
  if (!containerRef.value) return
  containerRef.value.querySelectorAll('pre').forEach((pre) => {
    if (pre.querySelector('.copy-btn')) return
    const btn = document.createElement('button')
    btn.className = 'copy-btn absolute top-2 right-2 px-2 py-1 text-xs text-gray-400 hover:text-white bg-gray-800 rounded-md transition-colors'
    btn.textContent = 'Copy'
    btn.onclick = () => {
      const code = pre.querySelector('code')?.textContent || ''
      navigator.clipboard.writeText(code).then(() => {
        btn.textContent = 'Copied!'
        setTimeout(() => { btn.textContent = 'Copy' }, 2000)
      })
    }
    pre.style.position = 'relative'
    pre.appendChild(btn)
  })
}

/**
 * Scan rendered text for legal reference patterns like:
 *   "Điều 31, Khoản 7, Luật số 31/2024/QH15"
 *   "Điều 25, Bộ luật Dân sự 2015"
 * and wrap them as clickable <span> elements matched to legal_basis entries.
 */
function linkifyLegalRefs() {
  if (!containerRef.value || !props.legalBasis?.length) return

  const walker = document.createTreeWalker(
    containerRef.value,
    NodeFilter.SHOW_TEXT,
    null,
  )

  // Match parenthesized legal citations — supports:
  //   (Điều 31, Khoản 7, Luật số 31/2024/QH15)
  //   (Điều 14, Khoản 1, Luật số 04/2007/QH12; Điều 19, Khoản 2, Nghị định số 65/2013/NĐ-CP)
  //   (Điều 17, Khoản 2, Điểm a, Nghị định số 320/2025/NĐ-CP)
  const refPattern = /\(([^)]*?Điều\s+\d+[a-zđ]?[^)]*?(?:Luật|Nghị\s*định|Thông\s*tư|Bộ\s*luật|NĐ-CP|TT-)[^)]*?)\)/gi

  const nodesToProcess: { node: Text; matches: RegExpMatchArray[] }[] = []

  let textNode: Text | null
  while ((textNode = walker.nextNode() as Text | null)) {
    // Skip nodes inside <pre>, <code>, or already-processed spans
    const parent = textNode.parentElement
    if (!parent) continue
    if (parent.closest('pre, code, .legal-ref-link')) continue

    const matches = [...textNode.textContent!.matchAll(refPattern)]
    if (matches.length > 0) {
      nodesToProcess.push({ node: textNode, matches })
    }
  }

  for (const { node, matches } of nodesToProcess) {
    const text = node.textContent!
    const fragment = document.createDocumentFragment()
    let lastIndex = 0

    for (const match of matches) {
      const fullMatch = match[0]        // "(Điều 31, Khoản 7, Luật số 31/2024/QH15)"
      const innerText = match[1]        // "Điều 31, Khoản 7, Luật số 31/2024/QH15"
      const matchStart = match.index!

      // Add text before this match
      if (matchStart > lastIndex) {
        fragment.appendChild(document.createTextNode(text.slice(lastIndex, matchStart)))
      }

      // Split by ";" for multi-ref citations like "Điều 14, Luật X; Điều 19, NĐ Y"
      const subRefs = innerText.split(/\s*;\s*/).filter(s => /Điều\s+\d+/i.test(s))

      if (subRefs.length > 1) {
        // Multi-ref: wrap each sub-reference separately
        fragment.appendChild(document.createTextNode('('))
        subRefs.forEach((sub, si) => {
          if (si > 0) fragment.appendChild(document.createTextNode('; '))
          const subIndex = findMatchingBasis(sub, props.legalBasis!)
          if (subIndex >= 0) {
            const span = document.createElement('span')
            span.className = 'legal-ref-link'
            span.textContent = sub
            span.dataset.index = String(subIndex)
            span.addEventListener('click', () => emit('legal-ref-click', subIndex))
            fragment.appendChild(span)
          } else {
            fragment.appendChild(document.createTextNode(sub))
          }
        })
        fragment.appendChild(document.createTextNode(')'))
      } else {
        // Single ref: try to find matching legal_basis entry
        const basisIndex = findMatchingBasis(innerText, props.legalBasis!)

        if (basisIndex >= 0) {
          const span = document.createElement('span')
          span.className = 'legal-ref-link'
          span.textContent = fullMatch
          span.dataset.index = String(basisIndex)
          span.addEventListener('click', () => emit('legal-ref-click', basisIndex))
          fragment.appendChild(span)
        } else {
          // No match found, keep as plain text
          fragment.appendChild(document.createTextNode(fullMatch))
        }
      }

      lastIndex = matchStart + fullMatch.length
    }

    // Add remaining text
    if (lastIndex < text.length) {
      fragment.appendChild(document.createTextNode(text.slice(lastIndex)))
    }

    node.parentNode!.replaceChild(fragment, node)
  }
}

function findMatchingBasis(refText: string, bases: LegalArticle[]): number {
  const lower = refText.toLowerCase()

  // Extract article number (e.g., "14" from "Điều 14")
  const dieuMatch = lower.match(/điều\s+(\d+[a-zđ]?)/)
  const dieuNum = dieuMatch ? dieuMatch[1] : null

  // Extract so_hieu pattern (e.g., "65/2013/nđ-cp", "04/2007/qh12", "320/2025/nđ-cp")
  const soHieuMatch = lower.match(/(\d+\/\d{4}\/[a-zđ0-9\-]+)/)
  const soHieu = soHieuMatch ? soHieuMatch[1] : null

  let bestIndex = -1
  let bestScore = 0

  for (let i = 0; i < bases.length; i++) {
    const b = bases[i]
    let score = 0

    const bArticle = (b.article || '').toLowerCase()
    const bSoHieu = (b.so_hieu || '').toLowerCase()
    const bDocName = (b.document_name || '').toLowerCase()

    // Match article number (e.g., "Điều 14" ↔ article contains "14")
    if (dieuNum) {
      // Exact match: "điều 14" matches article "Điều 14" but not "Điều 140"
      const artNum = bArticle.match(/(\d+[a-zđ]?)/)
      if (artNum && artNum[1] === dieuNum) {
        score += 3
      }
    }

    // Match so_hieu (e.g., "65/2013/nđ-cp")
    if (soHieu) {
      if (bSoHieu && bSoHieu.includes(soHieu)) {
        score += 4
      } else if (bDocName.includes(soHieu)) {
        score += 4
      }
    }

    // Match document type keywords (luật, nghị định, etc.)
    if (!soHieu) {
      const nameWords = lower.match(/(?:luật|nghị\s*định|thông\s*tư|bộ\s*luật)\s+(?:số\s+)?[^\s,);]+/i)
      if (nameWords && bDocName.includes(nameWords[0])) {
        score += 3
      }
    }

    if (score > bestScore) {
      bestScore = score
      bestIndex = i
    }
  }

  // Require at least article number match (score >= 3)
  return bestScore >= 3 ? bestIndex : -1
}

function processContent() {
  addCopyButtons()
  nextTick(() => linkifyLegalRefs())
}

onMounted(processContent)
watch(html, () => nextTick(processContent))
watch(() => props.legalBasis, () => nextTick(() => linkifyLegalRefs()), { deep: true })
</script>

<template>
  <div ref="containerRef" class="prose-chat" v-html="html" />
</template>

<style scoped>
.prose-chat :deep(.legal-ref-link) {
  color: rgb(22 101 52);
  text-decoration: underline;
  text-decoration-style: dotted;
  text-underline-offset: 2px;
  cursor: pointer;
  border-radius: 2px;
  transition: background-color 0.15s, color 0.15s;
}

.prose-chat :deep(.legal-ref-link:hover) {
  background-color: rgb(220 252 231);
  color: rgb(21 128 61);
  text-decoration-style: solid;
}

:root.dark .prose-chat :deep(.legal-ref-link) {
  color: rgb(134 239 172);
}

:root.dark .prose-chat :deep(.legal-ref-link:hover) {
  background-color: rgb(20 83 45 / 0.4);
  color: rgb(187 247 208);
}
</style>
