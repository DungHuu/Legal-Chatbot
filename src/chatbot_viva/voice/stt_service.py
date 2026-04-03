"""
Speech-to-Text Service — Nhận dạng giọng nói tiếng Việt

Pipeline: Validate audio → Noise gate → PCM→WAV → Gọi API Whisper → Trả text
Backend: OpenAI Whisper (whisper-1) hoặc Groq Whisper (whisper-large-v3)
Fallback: Groq lỗi → tự động chuyển sang OpenAI
"""
import io
import os
import logging
import struct
import numpy as np

logger = logging.getLogger(__name__)

SAMPLE_RATE = 16000
MIN_AUDIO_DURATION_S = 0.3
MAX_AUDIO_DURATION_S = 30.0
SILENCE_RMS_THRESHOLD = 0.005
MIN_SPEECH_RATIO = 0.05

VIETNAMESE_PROMPT = (
    "Xin chào, đây là đoạn hội thoại tiếng Việt về tư vấn bất động sản, "
    "pháp luật đất đai và các câu hỏi thông tin chung. "
    "Hà Nội, Hồ Chí Minh, Đà Nẵng, Hội An, Huế, Sapa, Phú Quốc, Nha Trang, "
    "Ninh Bình, Quảng Ninh, Hạ Long, Đà Lạt, Cần Thơ, Vũng Tàu."
)

# Whisper hallucination patterns — text Whisper "bịa" khi audio ngắn/silence
_HALLUCINATION_PATTERNS = [
    "đăng ký kênh", "subscribe", "like video", "ủng hộ kênh",
    "video tiếp theo", "video này", "bấm like", "nhấn chuông",
    "kênh của mình", "kênh của tôi", "chia sẻ video",
    "theo dõi kênh", "comment bên dưới", "link ở dưới",
    "cảm ơn các bạn đã xem", "hẹn gặp lại các bạn trong",
    "nếu thấy hay", "đừng quên", "xin cảm ơn",
    "thank you for watching", "see you next",
    "nhớ đăng ký", "bật thông báo",
]


class STTService:
    """Speech-to-Text: PCM audio → Vietnamese text via Whisper API."""

    def __init__(self):
        self.provider = os.getenv("STT_PROVIDER", "openai").lower()
        self.model = os.getenv("STT_MODEL", "whisper-1")
        self._openai_client = None
        self._groq_client = None
        logger.info("STT Service: provider=%s model=%s", self.provider, self.model)

    async def _get_openai_client(self):
        if self._openai_client is None:
            from openai import AsyncOpenAI
            self._openai_client = AsyncOpenAI(api_key=os.getenv("OPENAI_API_KEY"))
        return self._openai_client

    async def _get_groq_client(self):
        if self._groq_client is None:
            from groq import AsyncGroq
            self._groq_client = AsyncGroq(api_key=os.getenv("GROQ_API_KEY"))
        return self._groq_client

    async def transcribe(self, audio_bytes: bytes, language: str = "vi") -> str:
        if not audio_bytes or len(audio_bytes) < 100:
            logger.warning("STT: audio rỗng hoặc quá ngắn, bỏ qua")
            return ""

        pcm_int16 = np.frombuffer(audio_bytes, dtype=np.int16)
        audio_float = pcm_int16.astype(np.float32) / 32768.0

        duration_s = len(audio_float) / SAMPLE_RATE
        if duration_s < MIN_AUDIO_DURATION_S:
            logger.warning("STT: audio quá ngắn (%.2fs), bỏ qua", duration_s)
            return ""

        if duration_s > MAX_AUDIO_DURATION_S:
            logger.info("STT: cắt audio từ %.1fs xuống %.1fs", duration_s, MAX_AUDIO_DURATION_S)
            max_samples = int(MAX_AUDIO_DURATION_S * SAMPLE_RATE)
            pcm_int16 = pcm_int16[:max_samples]
            audio_float = audio_float[:max_samples]
            audio_bytes = pcm_int16.tobytes()

        rms = float(np.sqrt(np.mean(audio_float ** 2)))
        if rms < SILENCE_RMS_THRESHOLD:
            logger.debug("STT: audio toàn silence (RMS=%.5f), bỏ qua", rms)
            return ""

        speech_frames = np.sum(np.abs(audio_float) > 0.01)
        speech_ratio = speech_frames / len(audio_float)
        if speech_ratio < MIN_SPEECH_RATIO:
            logger.debug("STT: speech ratio quá thấp (%.3f), bỏ qua", speech_ratio)
            return ""

        logger.info("STT: processing %.2fs audio (RMS=%.4f, speech=%.2f%%)", duration_s, rms, speech_ratio * 100)

        # Noise reduction: DC removal + adaptive noise gate
        cleaned_float = self._preprocess_audio(audio_float)
        cleaned_int16 = np.clip(cleaned_float * 32768.0, -32768, 32767).astype(np.int16)
        audio_bytes = cleaned_int16.tobytes()

        wav_bytes = self._pcm_to_wav(audio_bytes)

        if self.provider == "groq":
            text = await self._transcribe_groq(wav_bytes, language)
        else:
            text = await self._transcribe_openai(wav_bytes, language)

        if self._is_hallucination(text):
            logger.warning("STT: hallucination detected, discarding: '%s'", text[:80])
            return ""

        return text

    async def _transcribe_openai(self, wav_bytes: bytes, language: str) -> str:
        try:
            client = await self._get_openai_client()
            wav_file = io.BytesIO(wav_bytes)
            wav_file.name = "audio.wav"
            response = await client.audio.transcriptions.create(
                model=self.model,
                file=wav_file,
                language=language,
                response_format="text",
                prompt=VIETNAMESE_PROMPT,
                temperature=0,
            )
            text = response.strip() if isinstance(response, str) else str(response).strip()
            logger.info("STT OpenAI result: '%s'", text[:80])
            return text
        except Exception as e:
            logger.error("OpenAI STT error: %s", e)
            raise

    async def _transcribe_groq(self, wav_bytes: bytes, language: str) -> str:
        try:
            client = await self._get_groq_client()
            wav_file = io.BytesIO(wav_bytes)
            wav_file.name = "audio.wav"
            response = await client.audio.transcriptions.create(
                model=self.model if "whisper" in self.model else "whisper-large-v3",
                file=wav_file,
                language=language,
                response_format="text",
                prompt=VIETNAMESE_PROMPT,
                temperature=0,
            )
            text = response.strip() if isinstance(response, str) else str(response).strip()
            logger.info("STT Groq result: '%s'", text[:80])
            return text
        except Exception as e:
            logger.error("Groq STT error: %s → fallback OpenAI", e)
            return await self._transcribe_openai(wav_bytes, language)

    @staticmethod
    def _preprocess_audio(audio_float: np.ndarray) -> np.ndarray:
        """Lọc nhiễu cơ bản: DC removal + adaptive noise gate.

        - Loại bỏ DC offset
        - Ước lượng noise floor từ các frame yên tĩnh nhất
        - Soft-gate: giảm biên độ frame dưới noise floor (không cắt cứng)
        """
        # DC removal
        audio_float = audio_float - np.mean(audio_float)

        frame_size = 512
        n_samples = len(audio_float)
        n_frames = n_samples // frame_size
        if n_frames < 3:
            return audio_float

        # Per-frame RMS
        frames = audio_float[: n_frames * frame_size].reshape(n_frames, frame_size)
        frame_rms = np.sqrt(np.mean(frames ** 2, axis=1))

        # Noise floor = 15th percentile × 2.5 (conservative gate)
        noise_floor = float(np.percentile(frame_rms, 15)) * 2.5
        if noise_floor < 1e-6:
            return audio_float

        # Soft gate: frames below noise floor get scaled down quadratically
        gains = np.where(
            frame_rms < noise_floor,
            (frame_rms / noise_floor) ** 2,
            1.0,
        )
        gains_expanded = np.repeat(gains, frame_size)

        result = audio_float.copy()
        result[: n_frames * frame_size] *= gains_expanded
        return result

    @staticmethod
    def _is_hallucination(text: str) -> bool:
        """Detect Whisper hallucination (fake YouTube-style text)."""
        if not text:
            return False
        text_lower = text.lower()
        return any(p in text_lower for p in _HALLUCINATION_PATTERNS)

    @staticmethod
    def _pcm_to_wav(pcm_bytes: bytes, sample_rate: int = SAMPLE_RATE,
                     channels: int = 1, sample_width: int = 2) -> bytes:
        data_size = len(pcm_bytes)
        byte_rate = sample_rate * channels * sample_width
        block_align = channels * sample_width
        bits_per_sample = sample_width * 8
        header = struct.pack(
            '<4sI4s4sIHHIIHH4sI',
            b'RIFF', 36 + data_size, b'WAVE',
            b'fmt ', 16, 1, channels,
            sample_rate, byte_rate, block_align, bits_per_sample,
            b'data', data_size,
        )
        return header + pcm_bytes
