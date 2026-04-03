"""
Voice Session — Quản lý phiên hội thoại voice full-duplex.

Mỗi WebSocket connection tạo 1 ConversationSession với:
  - Conversation history (giới hạn max_history)
  - VAD turn detection state
  - Barge-in detection state
  - Pipeline task tracking
"""
import asyncio
import os
import logging
from typing import Optional

from fastapi import WebSocket

from chatbot_viva.voice.vad_service import TurnDetector, VADService, VADSession

logger = logging.getLogger(__name__)


class ConversationSession:
    """Quản lý 1 phiên hội thoại full-duplex giữa client và AI."""

    def __init__(self):
        self.conversation_history: list[dict] = []
        self.voice = os.getenv("DEFAULT_VOICE", "female")
        self.is_ai_speaking = False
        self.cancelled = False
        self.is_conversation_active = False
        self.max_history = int(os.getenv("MAX_CONVERSATION_HISTORY", "20"))
        self.turn_detector: Optional[TurnDetector] = None
        self.barge_in_vad: Optional[VADSession] = None
        self.pipeline_task: Optional[asyncio.Task] = None
        self.pipeline_lock = asyncio.Lock()
        self.conv_id: Optional[str] = None  # persist across voice messages

        # Smart barge-in: buffer audio → STT → intent check
        self.barge_in_buffer = bytearray()
        self.barge_in_active = False
        self.barge_in_speech_frames = 0
        self.barge_in_silence_frames = 0

    def reset_barge_in(self):
        """Reset barge-in buffering state."""
        self.barge_in_buffer = bytearray()
        self.barge_in_active = False
        self.barge_in_speech_frames = 0
        self.barge_in_silence_frames = 0

    def add_message(self, role: str, content: str):
        self.conversation_history.append({"role": role, "content": content})
        if len(self.conversation_history) > self.max_history:
            self.conversation_history = self.conversation_history[-self.max_history:]


async def start_conversation(
    websocket: WebSocket,
    session: ConversationSession,
    vad_service: VADService,
):
    """Bắt đầu phiên hội thoại full-duplex."""
    session.is_conversation_active = True
    session.cancelled = False
    session.turn_detector = TurnDetector(vad_service)
    session.barge_in_vad = vad_service.create_session()
    session.turn_detector.start_listening()
    await websocket.send_json({
        "type": "conversation_started",
        "message": "Full-duplex mode active",
    })
    logger.info("Full-duplex conversation started")


async def stop_conversation(websocket: WebSocket, session: ConversationSession):
    """Dừng phiên hội thoại."""
    session.is_conversation_active = False
    session.cancelled = True
    if session.pipeline_task and not session.pipeline_task.done():
        session.pipeline_task.cancel()
    if session.turn_detector:
        session.turn_detector.reset()
        session.turn_detector = None
    session.barge_in_vad = None
    session.is_ai_speaking = False
    await websocket.send_json({
        "type": "conversation_stopped",
        "message": "Conversation ended",
    })
    logger.info("Full-duplex conversation stopped")


async def handle_barge_in(websocket: WebSocket, session: ConversationSession):
    """Xử lý khi user ngắt lời AI (barge-in)."""
    if session.is_ai_speaking:
        logger.info("Barge-in: user interrupted AI")
        session.cancelled = True
        session.is_ai_speaking = False
        session.reset_barge_in()
        if session.pipeline_task and not session.pipeline_task.done():
            session.pipeline_task.cancel()
            try:
                await session.pipeline_task
            except (asyncio.CancelledError, Exception):
                pass
        await websocket.send_json({"type": "interrupted"})
        if session.turn_detector and session.is_conversation_active:
            session.turn_detector.start_listening()


def resume_listening(session: ConversationSession):
    """Chuyển turn detector về trạng thái lắng nghe."""
    if session.turn_detector and session.is_conversation_active:
        session.turn_detector.start_listening()
