"""Optional, single-listener speech for an authenticated Xiaoqiu answer."""
from __future__ import annotations

import asyncio
import logging
import os
import re
import uuid
from contextlib import aclosing
from pathlib import Path

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field
from starlette.responses import Response
from starlette.types import Receive, Scope, Send

from app.api import deps
from app.api.voice_studio import WAV_BATCHES, VoiceStudio
from app.config import SpeechReferenceCfg, get_config

router = APIRouter(prefix="/api/v1/agent/speech")
log = logging.getLogger(__name__)
_MAX_TURNS = 8
_MAX_CHARS = 8000
_SUBSCRIBE_SECONDS = 30
_LIFETIME_SECONDS = 180
_PCM_PREFETCH_BYTES = 3 * 1024 * 1024  # ~49 seconds of mono s16le at 32 kHz per listener.
_PCM_SEND_BYTES = 64 * 1024
_turns: dict[str, SpeechTurn] = {}


def _final_suffix(prefix: str, final: str) -> str | None:
    if final.startswith(prefix):
        return final[len(prefix):]
    # Per-delta emoji cleanup and checkpoint cleanup can collapse spaces differently.
    consumed = re.finditer(r"\S+", prefix)
    words = iter(re.finditer(r"\S+", final))
    end = 0
    for part in consumed:
        word = next(words, None)
        if word is None or not word.group().startswith(part.group()):
            return None
        end = word.start() + len(part.group())
        if part.end() < len(prefix) and end != word.end():
            return None
    suffix = final[end:]
    return suffix.lstrip() if prefix and prefix[-1].isspace() else suffix


def _api_key(cfg) -> str:
    key = os.environ.get(cfg.api_key_env, "").strip()
    if key:
        return key
    path = os.environ.get(f"{cfg.api_key_env}_FILE")
    if not path:
        return ""
    try:
        return Path(path).read_text(encoding="utf-8").strip()
    except (OSError, UnicodeError):
        return ""


def _available(cfg, user_id: str) -> bool:
    authorized = cfg.allow_all_authenticated or user_id in cfg.user_allowlist
    return bool(cfg.enabled and authorized and cfg.voices and cfg.languages
                and cfg.base_url)


class SpeechTurn:
    """All operations run on the chat event loop. Text production never awaits audio."""

    def __init__(self, user_id: str, run_id: str, studio: VoiceStudio, voice_id: int, lang: str,
                 reference: SpeechReferenceCfg | None):
        self.user_id = user_id
        self.run_id = run_id
        self.studio = studio
        self.voice_id = voice_id
        self.lang = lang
        self.reference = reference
        self.text = ""
        self.sent = 0
        self.finished = False
        self.closed = False
        self.claimed = False
        self.wake = asyncio.Event()
        self.player: asyncio.Task | None = None
        loop = asyncio.get_running_loop()
        self.subscribe_timeout = loop.call_later(_SUBSCRIBE_SECONDS, self.abort)
        self.lifetime = loop.call_later(_LIFETIME_SECONDS, self.abort)

    def touch(self) -> None:
        if self.closed:
            return
        self.lifetime.cancel()
        self.lifetime = asyncio.get_running_loop().call_later(_LIFETIME_SECONDS, self.abort)

    def append(self, text: str) -> None:
        if self.closed or self.finished or not text:
            return
        if len(text) > _MAX_CHARS - len(self.text):
            self.abort()
            return
        self.touch()
        self.text += text
        if len(self.text) - self.sent >= 48 or any(mark in text for mark in "。！？.!?\n"):
            self.wake.set()

    def finish(self, final_text: str) -> None:
        if self.closed or self.finished:
            return
        # The final snapshot replaces pending deltas. Never replay a prefix already sent.
        prefix = self.text[:self.sent]
        suffix = _final_suffix(prefix, final_text)
        if len(final_text) > _MAX_CHARS or suffix is None:
            self.abort()
            return
        self.touch()
        self.text = prefix + suffix
        self.finished = True
        self.wake.set()

    def abort(self) -> None:
        if self.closed:
            return
        self.closed = True
        if _turns.get(self.run_id) is self:
            del _turns[self.run_id]
        self.subscribe_timeout.cancel()
        self.lifetime.cancel()
        self.text = ""
        self.wake.set()
        if self.player is not None and not self.player.done():
            self.player.cancel()

    async def audio(self, feed):
        while not self.closed:
            await self.wake.wait()
            self.wake.clear()
            if self.closed:
                return
            chunk, final = self.text[self.sent:], self.finished
            self.sent = len(self.text)
            async with aclosing(feed(chunk, final)) as chunks:
                async for pcm in chunks:
                    yield pcm
            if final:
                return


def offer(user_id: str, run_id: str, preference) -> SpeechTurn | None:
    if not isinstance(preference, dict):
        return None
    cfg = get_config().speech
    voice_id, lang = preference.get("voice_id"), preference.get("text_lang")
    if (not _available(cfg, user_id) or type(voice_id) is not int or voice_id not in cfg.voices
            or not isinstance(lang, str) or lang not in cfg.languages):
        return None
    if (run_id in _turns or len(_turns) >= _MAX_TURNS
            or any(turn.user_id == user_id for turn in _turns.values())):
        return None
    key = _api_key(cfg)
    if not key:
        return None
    studio = VoiceStudio(cfg.base_url, key)
    turn = SpeechTurn(user_id, run_id, studio, voice_id, lang, cfg.voice_references.get(voice_id))
    _turns[run_id] = turn
    return turn


@router.get("/options")
async def options(request: Request, response: Response):
    user = deps.verify_request(request)
    cfg = get_config().speech
    enabled = _available(cfg, user.user_id) and bool(_api_key(cfg))
    response.headers["Cache-Control"] = "private, no-store"
    return {"code": 0, "msg": "ok", "data": {
        "enabled": enabled,
        "voices": [{"voice_id": k, "name": v} for k, v in cfg.voices.items()] if enabled else [],
        "languages": cfg.languages if enabled else [],
    }}


class _SpeechResponse(Response):
    """Listen for disconnects even during upstream handshake or between audio chunks."""

    def __init__(self, turn: SpeechTurn, *, wav_batches: bool = False):
        self.wav_batches = wav_batches
        headers = {"Cache-Control": "private, no-store", "X-Accel-Buffering": "no", "Vary": "Accept"}
        if not wav_batches:
            headers.update({"X-Channels": "1", "X-Sample-Format": "s16le"})
        super().__init__(media_type=WAV_BATCHES if wav_batches else "application/octet-stream",
                         headers=headers)
        del self.headers["content-length"]
        self.turn = turn
        self.started = False

    async def _play(self, send: Send):
        turn = self.turn
        # A tool-capable run can take many seconds before a final answer exists.
        # Voice Studio leases a worker on session creation, so wait for usable text.
        while True:
            await turn.wake.wait()
            if turn.text.strip():
                break
            if turn.finished or turn.closed:
                return
            turn.wake.clear()
        pending = bytearray()
        changed = asyncio.Condition()
        finished = False

        async def read_ahead():
            nonlocal finished
            try:
                options = {"wav_batches": True} if self.wav_batches else {}
                async with turn.studio.session(turn.voice_id, turn.lang, turn.reference, **options) as (rate, feed):
                    if not self.wav_batches:
                        self.headers["X-Sample-Rate"] = str(rate)
                    async with aclosing(turn.audio(feed)) as audio:
                        async for pcm in audio:
                            turn.touch()
                            remaining = memoryview(pcm)
                            while remaining:
                                async with changed:
                                    await changed.wait_for(lambda: len(pending) < _PCM_PREFETCH_BYTES)
                                    count = min(len(remaining), _PCM_PREFETCH_BYTES - len(pending))
                                    pending.extend(remaining[:count])
                                    remaining = remaining[count:]
                                    changed.notify()
            finally:
                async with changed:
                    finished = True
                    changed.notify()

        producer = asyncio.create_task(read_ahead())
        try:
            while True:
                async with changed:
                    await changed.wait_for(lambda: pending or finished)
                    if not pending:
                        break
                    pcm = bytes(pending[:_PCM_SEND_BYTES])
                    del pending[:len(pcm)]
                    changed.notify()
                if not self.started:
                    await send({"type": "http.response.start", "status": 200, "headers": self.raw_headers})
                    self.started = True
                await send({"type": "http.response.body", "body": pcm, "more_body": True})
                if not turn.closed:
                    turn.touch()
            await producer  # Propagate upstream failures after delivering any PCM already received.
        finally:
            if not producer.done():
                producer.cancel()
            await asyncio.gather(producer, return_exceptions=True)

    async def __call__(self, scope: Scope, receive: Receive, send: Send):
        async def disconnected():
            while (await receive())["type"] != "http.disconnect":
                pass

        if self.turn.closed:
            return await Response(status_code=410)(scope, receive, send)
        player = self.turn.player = asyncio.create_task(self._play(send))
        listener = asyncio.create_task(disconnected())
        status = 204
        try:
            done, _ = await asyncio.wait((player, listener), return_when=asyncio.FIRST_COMPLETED)
            if listener in done:
                return
            if player.cancelled():
                if self.started and self.wav_batches:
                    raise RuntimeError("语音会话在播完前结束")
                status = 410
            elif player.exception() is not None:
                log.warning("Speech session failed (%s)", type(player.exception()).__name__)
                if self.started and self.wav_batches:
                    # A clean EOF means all complete WAV batches were received.
                    raise RuntimeError("语音传输中断") from None
                status = 502
            if self.started:
                await send({"type": "http.response.body", "body": b""})
            else:
                await Response(status_code=status)(scope, receive, send)
        finally:
            self.turn.abort()
            listener.cancel()
            await asyncio.gather(player, listener, return_exceptions=True)


@router.get("/{run_id}")
async def stream(run_id: str, request: Request):
    user = deps.verify_request(request)
    turn = _turns.get(run_id)
    if turn is None or turn.user_id != user.user_id:
        raise HTTPException(404, "没有可播放的回复")
    if turn.claimed:
        raise HTTPException(409, "此回复已有播放连接")
    turn.claimed = True
    turn.subscribe_timeout.cancel()
    return _SpeechResponse(turn, wav_batches=request.headers.get("accept", "").strip().lower() == WAV_BATCHES)


class ReplayRequest(BaseModel):
    session_id: str = Field(min_length=1, max_length=64)
    text: str = Field(min_length=1, max_length=_MAX_CHARS)
    voice_id: int
    text_lang: str


@router.post("/replay")
async def replay(body: ReplayRequest, request: Request):
    from langchain_core.messages import AIMessage

    from app import runtime
    from app.api.client_api import _require_owner
    from app.graph.style import strip_emoji

    user = deps.verify_request(request)
    await _require_owner(body.session_id, user.user_id)
    graph = runtime.get_graph(user.role)
    if graph is None:
        raise HTTPException(503, "小秋正在启动")
    snapshot = await graph.aget_state({"configurable": {"thread_id": body.session_id}})
    for message in reversed((snapshot.values or {}).get("messages", [])):
        if not isinstance(message, AIMessage) or message.tool_calls:
            continue
        visible = strip_emoji(str(message.text)).strip()
        if body.text.strip() in (visible, str(message.content).strip(), strip_emoji(str(message.content)).strip()):
            break
    else:
        raise HTTPException(404, "会话中未找到这条回复")
    if not visible or len(visible) > _MAX_CHARS:
        raise HTTPException(422, "回复超出可朗读范围")
    turn = offer(user.user_id, uuid.uuid4().hex, {"voice_id": body.voice_id, "text_lang": body.text_lang})
    if turn is None:
        raise HTTPException(429, "语音暂不可用或已有播放正在结束，请稍后重试")
    turn.claimed = True
    turn.subscribe_timeout.cancel()
    turn.finish(visible)
    return _SpeechResponse(turn, wav_batches=True)
