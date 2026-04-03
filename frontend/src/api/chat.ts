import { authHeaders } from './client'
import { storage } from '@/lib/storage'
import { parseSSEStream, type SSECallbacks } from '@/lib/sse'
import type { Attachment, ChatRequest } from '@/types/chat'

export async function streamChat(
  request: ChatRequest,
  callbacks: SSECallbacks,
  signal?: AbortSignal,
): Promise<void> {
  const resp = await fetch('/api/chat', {
    method: 'POST',
    headers: authHeaders(),
    body: JSON.stringify(request),
    signal,
  })

  if (!resp.ok) {
    const err = await resp.json().catch(() => ({ error: 'Server error' }))
    throw new Error(err.error || `HTTP ${resp.status}`)
  }

  await parseSSEStream(resp, callbacks)
}

export async function uploadFile(file: File, convId: string): Promise<Attachment> {
  const formData = new FormData()
  formData.append('file', file)
  formData.append('conv_id', convId)

  const token = storage.getString('access_token')
  const headers: Record<string, string> = {}
  if (token) headers['Authorization'] = `Bearer ${token}`

  const resp = await fetch('/api/upload', {
    method: 'POST',
    headers,
    body: formData,
  })

  if (!resp.ok) {
    const err = await resp.json().catch(() => ({ detail: 'Upload thất bại' }))
    throw new Error(err.detail || `HTTP ${resp.status}`)
  }

  return resp.json()
}
