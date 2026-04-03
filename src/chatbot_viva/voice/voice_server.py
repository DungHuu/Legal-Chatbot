"""
Vietnamese Voice AI — Full-Duplex WebSocket Handler

Voice chỉ làm 2 việc:
  1. STT: giọng nói → chữ viết (Whisper)
  2. TTS: chữ viết → giọng nói (Edge-TTS)

Mọi logic xử lý (greeting, RAG, web search, LLM, legal basis, citations)
đều delegate cho run_chat_pipeline — cùng pipeline với REST /api/chat.

Module này KHÔNG có FastAPI app riêng. Được mount bởi main.py.
"""
import asyncio
import base64
import json
import os
import re
import logging
import threading
from typing import Optional

import numpy as np
from fastapi import WebSocket, WebSocketDisconnect

from chatbot_viva.voice.vad_service import VADService
from chatbot_viva.voice.stt_service import STTService
from chatbot_viva.voice.tts_service import TTSService
from chatbot_viva.voice.session import (
    ConversationSession, start_conversation, stop_conversation,
    handle_barge_in, resume_listening,
)
from chatbot_viva.services.chat_orchestrator import run_chat_pipeline

logger = logging.getLogger(__name__)

# ── Singletons (set by main.py lifespan) ──
vad_service: Optional[VADService] = None
stt_service: Optional[STTService] = None
tts_service: Optional[TTSService] = None
_rag_ready = threading.Event()

# ── Config ──
_BARGE_IN_ENERGY = float(os.getenv("BARGE_IN_ENERGY", "0.08"))
_BARGE_IN_SILENCE_FRAMES = int(os.getenv("BARGE_IN_SILENCE_FRAMES", "5"))
_BARGE_IN_MIN_SPEECH_FRAMES = int(os.getenv("BARGE_IN_MIN_SPEECH_FRAMES", "3"))
_BARGE_IN_MAX_BUFFER_S = float(os.getenv("BARGE_IN_MAX_BUFFER_S", "5.0"))
_BARGE_IN_MAX_BUFFER_BYTES = int(_BARGE_IN_MAX_BUFFER_S * 16000 * 2)  # PCM 16-bit mono
_SENTENCE_SPLIT_RE = re.compile(r'(\.{2,3}|[.!?;])\s+')

# ── Stop/cancel intent keywords (Vietnamese + English) ──
_STOP_INTENT_KEYWORDS = [
    "dừng lại", "dừng", "hủy", "hủy bỏ", "ngừng", "ngừng lại",
    "thôi", "thôi đi", "stop", "cancel", "tắt", "im", "im đi",
    "được rồi", "ok rồi", "đủ rồi", "biết rồi", "hiểu rồi",
    "bỏ qua", "bỏ đi", "không cần", "không cần nữa",
    "câu khác", "hỏi câu khác", "chuyển câu", "qua câu khác",
]


def _is_stop_intent(text: str) -> bool:
    """Kiểm tra xem text có ý định dừng/hủy AI không."""
    if not text:
        return False
    text_lower = text.lower().strip()
    return any(kw in text_lower for kw in _STOP_INTENT_KEYWORDS)


# ══════════════════════════════════════════════════════════════════════════════
# WebSocket Handler (mounted by main.py, NO standalone app)
# ══════════════════════════════════════════════════════════════════════════════

async def voice_websocket(websocket: WebSocket):
    await websocket.accept()
    session = ConversationSession()
    logger.info("Client connected")

    try:
        while True:
            data = await websocket.receive_text()
            msg = json.loads(data)
            msg_type = msg.get("type")

            if msg_type == "config":
                session.voice = msg.get("voice", session.voice)
                await websocket.send_json({
                    "type": "config_ok",
                    "voice": session.voice,
                    "mode": "full_duplex",
                })

            elif msg_type == "start_conversation":
                await start_conversation(websocket, session, vad_service)

            elif msg_type == "stop_conversation":
                await stop_conversation(websocket, session)

            elif msg_type == "audio_chunk":
                if session.is_conversation_active and session.turn_detector:
                    chunk = base64.b64decode(msg["data"])
                    await _handle_audio_chunk(websocket, session, chunk)

            elif msg_type == "chat_message":
                text = msg.get("text", "")
                if text:
                    session.cancelled = False
                    await websocket.send_json({"type": "transcript_user", "text": text})
                    session.add_message("user", text)
                    await _run_text_pipeline(websocket, session, text)

            elif msg_type == "interrupt":
                await handle_barge_in(websocket, session)

            elif msg_type == "start_recording":
                session.cancelled = False
                await websocket.send_json({"type": "recording_started"})

            elif msg_type == "stop_recording":
                audio_bytes = base64.b64decode(msg["audio"]) if "audio" in msg else None
                if audio_bytes and len(audio_bytes) > 1600:
                    await _run_voice_pipeline(websocket, session, audio_bytes)

    except WebSocketDisconnect:
        logger.info("Client disconnected")
    except Exception as e:
        logger.error("WebSocket error: %s", e)
        try:
            await websocket.send_json({"type": "error", "message": str(e)})
        except Exception:
            pass
    finally:
        if session.pipeline_task and not session.pipeline_task.done():
            session.pipeline_task.cancel()
        session.is_conversation_active = False


# ══════════════════════════════════════════════════════════════════════════════
# Audio Processing (VAD + Barge-in)
# ══════════════════════════════════════════════════════════════════════════════

async def _handle_audio_chunk(
    websocket: WebSocket, session: ConversationSession, chunk: bytes,
):
    if not session.turn_detector:
        return

    # Smart barge-in khi AI đang nói:
    #   Buffer audio → đợi hết câu → STT → kiểm tra ý định dừng
    #   Chỉ dừng AI khi user nói "dừng lại", "hủy bỏ", v.v.
    if session.is_ai_speaking:
        audio_np = np.frombuffer(chunk, dtype=np.int16).astype(np.float32) / 32768.0
        energy = float(np.sqrt(np.mean(audio_np ** 2)))
        is_speech = (
            energy > _BARGE_IN_ENERGY
            and session.barge_in_vad is not None
            and session.barge_in_vad.is_speech(audio_np)
        )

        if is_speech:
            # Đang nói → buffer audio
            session.barge_in_buffer.extend(chunk)
            session.barge_in_speech_frames += 1
            session.barge_in_silence_frames = 0
            session.barge_in_active = True

            # Nếu buffer quá dài → coi như câu hỏi mới, interrupt ngay
            if len(session.barge_in_buffer) > _BARGE_IN_MAX_BUFFER_BYTES:
                logger.info("Barge-in: buffer quá dài (>%.1fs), interrupt ngay", _BARGE_IN_MAX_BUFFER_S)
                barge_audio = bytes(session.barge_in_buffer)
                session.reset_barge_in()
                await handle_barge_in(websocket, session)
                # Xử lý audio đã buffer như câu hỏi mới
                session.cancelled = False
                session.pipeline_task = asyncio.create_task(
                    _run_voice_pipeline(websocket, session, barge_audio)
                )

        elif session.barge_in_active:
            # Im lặng sau khi đã phát hiện speech
            session.barge_in_silence_frames += 1
            session.barge_in_buffer.extend(chunk)

            if session.barge_in_silence_frames >= _BARGE_IN_SILENCE_FRAMES:
                # Hết câu nói → kiểm tra ý định
                if session.barge_in_speech_frames >= _BARGE_IN_MIN_SPEECH_FRAMES:
                    barge_audio = bytes(session.barge_in_buffer)
                    session.reset_barge_in()
                    await _process_barge_in_audio(websocket, session, barge_audio)
                else:
                    # Quá ngắn (tiếng ồn) → bỏ qua
                    logger.debug("Barge-in quá ngắn (%d frames), bỏ qua", session.barge_in_speech_frames)
                    session.reset_barge_in()
        return

    # Turn detection
    result = session.turn_detector.process_audio(chunk)
    await websocket.send_json({
        "type": "vad_status",
        "speaking": result["is_speech"],
        "state": session.turn_detector.state.value,
    })

    if result["event"] == "speech_start":
        await websocket.send_json({"type": "turn_start"})

    elif result["event"] == "speech_end":
        await websocket.send_json({"type": "turn_end"})
        audio_bytes = result["audio"]
        if audio_bytes and len(audio_bytes) > 1600:
            if session.pipeline_task and not session.pipeline_task.done():
                session.pipeline_task.cancel()
                try:
                    await session.pipeline_task
                except (asyncio.CancelledError, Exception):
                    pass
            session.cancelled = False
            session.pipeline_task = asyncio.create_task(
                _run_voice_pipeline(websocket, session, audio_bytes)
            )


# ══════════════════════════════════════════════════════════════════════════════
# Smart Barge-in Processing
# ══════════════════════════════════════════════════════════════════════════════

async def _process_barge_in_audio(
    websocket: WebSocket, session: ConversationSession, audio_bytes: bytes,
):
    """STT barge-in audio → kiểm tra ý định dừng → quyết định interrupt hay bỏ qua."""
    try:
        text = await stt_service.transcribe(audio_bytes)
        if not text or not text.strip():
            logger.debug("Barge-in STT trống, bỏ qua")
            return

        text = text.strip()

        if _is_stop_intent(text):
            # User muốn dừng → cancel AI
            logger.info("Barge-in STOP intent: '%s'", text)
            await handle_barge_in(websocket, session)
            return

        # Không phải stop intent → bỏ qua, AI tiếp tục nói
        logger.info("Barge-in ignored (no stop intent): '%s'", text)

    except Exception as e:
        logger.warning("Barge-in STT error: %s → bỏ qua", e)


# ══════════════════════════════════════════════════════════════════════════════
# Voice Pipeline — reuses run_chat_pipeline (same as REST /api/chat)
# ══════════════════════════════════════════════════════════════════════════════

async def _run_voice_pipeline(
    websocket: WebSocket, session: ConversationSession, audio_bytes: bytes,
):
    """Full voice pipeline: Audio → STT → shared chat pipeline → TTS."""
    async with session.pipeline_lock:
        try:
            session.is_ai_speaking = True

            # STT
            await websocket.send_json({
                "type": "status", "stage": "stt",
                "message": "Đang nhận dạng giọng nói...",
            })
            try:
                user_text = await stt_service.transcribe(audio_bytes)
            except Exception as e:
                logger.error("STT error: %s", e)
                user_text = ""

            if not user_text or not user_text.strip():
                session.is_ai_speaking = False
                await websocket.send_json({
                    "type": "error", "message": "Không nghe rõ, vui lòng nói lại",
                })
                await websocket.send_json({"type": "audio_done"})
                resume_listening(session)
                return

            await websocket.send_json({"type": "transcript_user", "text": user_text})
            session.add_message("user", user_text)
            logger.info("User: %s", user_text)

            await _run_pipeline(websocket, session, user_text)

        except asyncio.CancelledError:
            logger.info("Voice pipeline cancelled (barge-in)")
            session.is_ai_speaking = False
        except Exception as e:
            logger.error("Voice pipeline error: %s", e)
            await websocket.send_json({"type": "error", "message": str(e)})
            session.is_ai_speaking = False
            resume_listening(session)


async def _run_text_pipeline(
    websocket: WebSocket, session: ConversationSession, text: str,
):
    """Text pipeline (skip STT)."""
    async with session.pipeline_lock:
        try:
            session.is_ai_speaking = True
            await _run_pipeline(websocket, session, text)
        except Exception as e:
            logger.error("Text pipeline error: %s", e)
            session.is_ai_speaking = False
            resume_listening(session)


async def _run_pipeline(
    websocket: WebSocket, session: ConversationSession, user_text: str,
):
    """
    Core pipeline — delegates to run_chat_pipeline (same as REST /api/chat).

    Text và TTS chạy song song:
      - Chunks vừa hiện text lên màn hình vừa đẩy vào TTS
      - Text có thể hiện xong trước khi TTS đọc hết
      - done event (legal_basis, sources) gửi ngay khi pipeline xong, không đợi TTS
    Conversation được lưu lại (có conv_id) giống hệt chat text.
    """
    # ── Wait for RAG pipeline readiness ──
    if not _rag_ready.is_set():
        await websocket.send_json({
            "type": "status", "stage": "init",
            "message": "Đang khởi tạo hệ thống...",
        })
        await asyncio.to_thread(_rag_ready.wait, 60)

    # ── Build conversation messages (same format as REST API) ──
    conv_messages = []
    for msg in session.conversation_history:
        conv_messages.append({"role": msg["role"], "content": msg["content"]})
    if not conv_messages or conv_messages[-1].get("content") != user_text:
        conv_messages.append({"role": "user", "content": user_text})

    await websocket.send_json({
        "type": "status", "stage": "search",
        "message": "Đang tìm kiếm thông tin...",
    })

    session.is_ai_speaking = True
    session.cancelled = False

    # ── Run chat pipeline in thread ──
    sse_queue: asyncio.Queue[Optional[str]] = asyncio.Queue()

    def _pipeline_worker():
        try:
            for sse_line in run_chat_pipeline(
                question=user_text,
                messages=conv_messages,
                conv_id=session.conv_id,
                user_id=None,
            ):
                sse_queue.put_nowait(sse_line)
        except Exception as e:
            logger.error("Chat pipeline error in voice: %s", e)
            error_payload = json.dumps({"type": "error", "content": str(e)}, ensure_ascii=False)
            sse_queue.put_nowait(f"data: {error_payload}\n\n")
        finally:
            sse_queue.put_nowait(None)

    threading.Thread(target=_pipeline_worker, daemon=True).start()

    # ── TTS worker — chạy song song, nhận câu từ queue ──
    tts_queue: asyncio.Queue[Optional[str]] = asyncio.Queue()

    async def _tts_worker():
        while True:
            text = await tts_queue.get()
            if text is None:
                break
            if session.cancelled:
                continue
            await _stream_tts_audio(websocket, session, text)

    tts_task = asyncio.create_task(_tts_worker())

    # ── Consume SSE: vừa hiện text vừa đẩy TTS song song ──
    full_response = ""
    sentence_buffer = ""
    done_event_data = None

    while True:
        try:
            sse_line = await asyncio.wait_for(sse_queue.get(), timeout=120)
        except asyncio.TimeoutError:
            logger.error("Chat pipeline timeout in voice")
            break
        if sse_line is None or session.cancelled:
            break

        event = _parse_sse_event(sse_line)
        if event is None:
            continue

        event_type = event.get("type")

        if event_type == "chunk":
            chunk_text = event.get("content", "")
            if chunk_text:
                full_response += chunk_text
                sentence_buffer += chunk_text

                # Hiện text lên màn hình ngay
                await websocket.send_json({
                    "type": "transcript_ai_partial",
                    "text": chunk_text,
                    "full_text": full_response,
                })

                # Tách câu → đẩy vào TTS song song
                sentences = _split_sentences(sentence_buffer)
                if len(sentences) > 1:
                    for sent in sentences[:-1]:
                        if sent.strip() and not session.cancelled:
                            await tts_queue.put(sent.strip())
                    sentence_buffer = sentences[-1]

        elif event_type == "sources_preview":
            await websocket.send_json({
                "type": "sources_preview",
                "sources": event.get("sources", []),
                "web_results": event.get("web_results", []),
            })

        elif event_type == "done":
            done_event_data = event

        elif event_type == "suggestions_update":
            await websocket.send_json({
                "type": "suggestions_update",
                "suggestions": event.get("suggestions", []),
            })

        elif event_type == "legal_basis_update":
            await websocket.send_json({
                "type": "legal_basis_update",
                "legal_basis": event.get("legal_basis", []),
            })

        elif event_type == "error":
            await websocket.send_json({
                "type": "error",
                "message": event.get("content", "Lỗi xử lý"),
            })

    # ── Flush câu cuối vào TTS ──
    if sentence_buffer.strip() and not session.cancelled:
        await tts_queue.put(sentence_buffer.strip())

    # ── Gửi done event NGAY (không đợi TTS) → legal_basis hiện ra ──
    if not session.cancelled:
        if done_event_data and done_event_data.get("final_response"):
            full_response = done_event_data["final_response"]

        if done_event_data and done_event_data.get("conv_id"):
            session.conv_id = done_event_data["conv_id"]

        session.add_message("assistant", full_response)

        voice_done = {
            "type": "transcript_ai",
            "text": full_response,
            "done": True,
        }
        if done_event_data:
            voice_done["legal_basis"] = done_event_data.get("legal_basis", [])
            voice_done["sources"] = done_event_data.get("sources", [])
            voice_done["web_results"] = done_event_data.get("web_results", [])
            voice_done["suggestions"] = done_event_data.get("suggestions", [])
            voice_done["conv_id"] = done_event_data.get("conv_id")

        await websocket.send_json(voice_done)
        logger.info("AI (voice pipeline): %s...", full_response[:80])

    # ── Đợi TTS đọc hết ──
    await tts_queue.put(None)
    await tts_task

    await websocket.send_json({"type": "audio_done"})
    session.is_ai_speaking = False
    session.reset_barge_in()
    resume_listening(session)


def _parse_sse_event(sse_line: str) -> Optional[dict]:
    """Parse an SSE 'data: {...}\\n\\n' line into a dict."""
    if not sse_line:
        return None
    line = sse_line.strip()
    if line.startswith("data: "):
        line = line[6:]
    try:
        return json.loads(line)
    except (json.JSONDecodeError, ValueError):
        return None


# ══════════════════════════════════════════════════════════════════════════════
# TTS Streaming
# ══════════════════════════════════════════════════════════════════════════════

async def _stream_tts_audio(
    websocket: WebSocket, session: ConversationSession, text: str,
):
    """Stream TTS audio chunks qua WebSocket."""
    try:
        is_first = True
        total_bytes = 0
        async for chunk in tts_service.synthesize_stream(text, voice=session.voice):
            if session.cancelled:
                break
            total_bytes += len(chunk)
            await websocket.send_json({
                "type": "audio_chunk",
                "data": base64.b64encode(chunk).decode("utf-8"),
                "format": "mp3",
                "text": text if is_first else None,
            })
            is_first = False
            await asyncio.sleep(0)
        logger.debug("TTS: %d bytes for '%s...'", total_bytes, text[:30])
    except Exception as e:
        logger.error("TTS error: %s", e)


# ══════════════════════════════════════════════════════════════════════════════
# Text Utilities
# ══════════════════════════════════════════════════════════════════════════════

def _split_sentences(text: str) -> list[str]:
    """Cắt text thành câu cho streaming TTS (tiếng Việt)."""
    parts = _SENTENCE_SPLIT_RE.split(text)
    sentences = []
    current = ""
    for part in parts:
        current += part
        if _SENTENCE_SPLIT_RE.match(part + " ") or part.rstrip() in (".", "!", "?", ";", "...", "..."):
            sentences.append(current)
            current = ""
    if current:
        sentences.append(current)

    # Fallback: câu quá dài → cắt tại dấu phẩy/hai chấm
    result = []
    for sent in sentences:
        if len(sent) > 200:
            sub_parts = re.split(r'([,:]\s+)', sent)
            sub_current = ""
            for sp in sub_parts:
                sub_current += sp
                if len(sub_current) > 120 and sp.strip() in (",", ":"):
                    result.append(sub_current)
                    sub_current = ""
            if sub_current:
                result.append(sub_current)
        else:
            result.append(sent)

    return result if result else [text]
