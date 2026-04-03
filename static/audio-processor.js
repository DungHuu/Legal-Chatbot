/**
 * AudioWorkletProcessor — thay thế ScriptProcessorNode (deprecated).
 * Chuyển đổi float32 → int16 PCM, resample về 16kHz nếu cần, rồi gửi qua port message.
 *
 * Ưu điểm so với ScriptProcessor:
 *   - Chạy trên audio thread riêng (không block main thread)
 *   - Latency thấp hơn (128 samples/frame thay vì 4096)
 *   - Không bị deprecation warning
 */
class PCMProcessor extends AudioWorkletProcessor {
  constructor() {
    super()
    this._buffer = new Float32Array(0)
    // Target: 4096 samples ở 16kHz mỗi message
    this._targetRate = 16000
    this._chunkSize = 4096
  }

  process(inputs) {
    const input = inputs[0]
    if (!input || !input[0]) return true

    const float32 = input[0]

    // Append vào buffer
    const newBuf = new Float32Array(this._buffer.length + float32.length)
    newBuf.set(this._buffer, 0)
    newBuf.set(float32, this._buffer.length)
    this._buffer = newBuf

    // Tính ratio resample: sampleRate là actual rate của AudioContext
    const ratio = sampleRate / this._targetRate
    // Số samples cần gom ở source rate để ra _chunkSize samples ở target rate
    const sourceChunkSize = Math.round(this._chunkSize * ratio)

    // Gửi khi đủ chunk size
    while (this._buffer.length >= sourceChunkSize) {
      const chunk = this._buffer.slice(0, sourceChunkSize)
      this._buffer = this._buffer.slice(sourceChunkSize)

      // Resample nếu cần (linear interpolation)
      let resampled
      if (Math.abs(ratio - 1.0) < 0.01) {
        // Không cần resample
        resampled = chunk
      } else {
        resampled = new Float32Array(this._chunkSize)
        for (let i = 0; i < this._chunkSize; i++) {
          const srcIdx = i * ratio
          const idx0 = Math.floor(srcIdx)
          const idx1 = Math.min(idx0 + 1, chunk.length - 1)
          const frac = srcIdx - idx0
          resampled[i] = chunk[idx0] * (1 - frac) + chunk[idx1] * frac
        }
      }

      // Float32 → Int16
      const int16 = new Int16Array(resampled.length)
      for (let i = 0; i < resampled.length; i++) {
        const s = Math.max(-1, Math.min(1, resampled[i]))
        int16[i] = s < 0 ? s * 0x8000 : s * 0x7fff
      }

      this.port.postMessage(int16.buffer, [int16.buffer])
    }

    return true
  }
}

registerProcessor('pcm-processor', PCMProcessor)
