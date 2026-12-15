"""Voice Studio's incremental TTS protocol. A session leases one inference worker."""

import re
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager, suppress

import anyio
import httpx

from app.config import SpeechReferenceCfg

WAV_BATCHES = "application/vnd.voice-studio.wav-batches"


class VoiceStudioError(Exception):
    """An upstream failure that can be reported without disclosing server details."""


class VoiceStudio:
    def __init__(self, base_url: str, api_key: str, *, transport: httpx.AsyncBaseTransport | None = None) -> None:
        self.base_url = base_url
        self._api_key = api_key
        self._transport = transport

    @asynccontextmanager
    async def session(
        self, voice_id: int, text_lang: str, reference: SpeechReferenceCfg | None = None,
        *, wav_batches: bool = False,
    ) -> AsyncIterator[tuple[int, Callable[[str, bool], AsyncIterator[bytes]]]]:
        async with httpx.AsyncClient(
            base_url=self.base_url,
            headers={"X-API-Key": self._api_key},
            transport=self._transport,
            trust_env=False,
            # Voice Studio extracts the reference features before returning its first chunk.
            timeout=httpx.Timeout(120, connect=3),
        ) as client:
            try:
                with anyio.fail_after(8):
                    opened = await client.post(
                        "api/v1/tts/session",
                        json={
                            "voice_id": voice_id, "text_lang": text_lang, "wait_seconds": 25,
                            "synthesis_mode": "quality",
                            **(reference.model_dump(exclude_defaults=True) if reference else {}),
                        },
                    )
                if opened.status_code != 200:
                    raise VoiceStudioError("语音服务暂不可用")
                info = opened.json()
            except (httpx.HTTPError, ValueError, TimeoutError):
                raise VoiceStudioError("语音服务暂不可用") from None

            sid = info.get("session_id") if isinstance(info, dict) else None
            if not isinstance(sid, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", sid):
                raise VoiceStudioError("语音服务返回了无效的会话")
            path = f"api/v1/tts/session/{sid}"
            active_audio = None
            try:
                rate = info.get("sample_rate")
                if type(rate) is not int or not 8000 <= rate <= 192000:
                    raise VoiceStudioError("语音服务返回了无效的采样率")

                async def feed(text: str, flush: bool = False) -> AsyncIterator[bytes]:
                    nonlocal active_audio
                    try:
                        async with client.stream(
                            "POST", f"{path}/feed", json={"text": text, "flush": flush},
                            headers={"Accept": WAV_BATCHES} if wav_batches else {},
                        ) as audio:
                            active_audio = audio
                            if audio.status_code == 204:
                                return
                            if audio.status_code != 200:
                                raise VoiceStudioError("语音合成中断")
                            headers = audio.headers
                            content_type = headers.get("content-type", "").split(";")[0].strip().lower()
                            if wav_batches:
                                if content_type != WAV_BATCHES:
                                    raise VoiceStudioError("语音服务没有返回整批 WAV 音频")
                                async for chunk in audio.aiter_bytes():
                                    yield chunk
                                return
                            if (
                                content_type != "audio/l16"
                                or headers.get("x-sample-rate") != str(rate)
                                or headers.get("x-channels") != "1"
                                or headers.get("x-sample-format", "").lower() != "s16le"
                            ):
                                raise VoiceStudioError("语音服务返回了不兼容的音频格式")

                            # HTTP chunks may end halfway through a 16-bit sample.
                            remainder = b""
                            async for chunk in audio.aiter_bytes():
                                data = remainder + chunk
                                end = len(data) - len(data) % 2
                                remainder = data[end:]
                                if end:
                                    yield data[:end]
                            if remainder:
                                raise VoiceStudioError("语音数据不完整")
                    except (httpx.HTTPError, TimeoutError):
                        raise VoiceStudioError("语音合成中断") from None
                    finally:
                        active_audio = None

                yield rate, feed
            finally:
                # The consumer may disconnect while sending a yielded audio chunk.
                with anyio.move_on_after(3, shield=True):
                    with suppress(httpx.HTTPError):
                        if active_audio is not None:
                            await active_audio.aclose()
                    with suppress(httpx.HTTPError):
                        await client.post(f"{path}/close", timeout=2)
