"""Voice module — Full-duplex voice pipeline for chatbot_viva.

Modules:
  - voice_server: WebSocket handler + pipeline orchestration
  - session: Conversation session management
  - topic_filter: Off-topic detection (chỉ trả lời BĐS / pháp luật)
  - vad_service: Voice Activity Detection
  - stt_service: Speech-to-Text (Whisper)
  - tts_service: Text-to-Speech (Edge-TTS)
  - text_norm: Vietnamese text normalization
"""
