"""OpenAI 클라이언트 지연 초기화 + whisper/chat/vision/embed 래퍼"""
import base64
import json
from pathlib import Path

from app import config

_client = None


def client():
    global _client
    if _client is None:
        from openai import OpenAI  # 지연 import — 키 없으면 첫 사용 시점에 에러
        _client = OpenAI()
    return _client


def transcribe(audio_path: Path) -> list[dict]:
    """whisper-1 → [{start, end, text}] (단일 파일, 오프셋 가산은 호출자 책임)"""
    with open(audio_path, "rb") as f:
        resp = client().audio.transcriptions.create(
            model=config.MODELS["transcribe"],
            file=f,
            response_format="verbose_json",
            timestamp_granularities=["segment"],
        )
    return [
        {"start": s.start, "end": s.end, "text": s.text.strip()}
        for s in (resp.segments or [])
        if s.text.strip()
    ]


def chat_json(system: str, user: str, max_retries: int = 1) -> dict:
    """GPT-5.5 JSON 모드 호출. 파싱 실패 시 1회 재시도 후 예외."""
    last_err: Exception | None = None
    for _ in range(max_retries + 1):
        resp = client().chat.completions.create(
            model=config.MODELS["chat"],
            response_format={"type": "json_object"},
            messages=[
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
        )
        try:
            return json.loads(resp.choices[0].message.content)
        except (json.JSONDecodeError, TypeError) as e:
            last_err = e
    raise ValueError(f"GPT JSON 응답 파싱 실패: {last_err}")


def chat_text(system: str, user: str) -> str:
    resp = client().chat.completions.create(
        model=config.MODELS["chat"],
        messages=[
            {"role": "system", "content": system},
            {"role": "user", "content": user},
        ],
    )
    return resp.choices[0].message.content or ""


def vision_json(system: str, user_text: str, image_paths: list[Path], max_retries: int = 1) -> dict:
    """이미지 배치 + 텍스트 → GPT-5.5 Vision JSON 응답"""
    content: list[dict] = [{"type": "text", "text": user_text}]
    for p in image_paths:
        b64 = base64.b64encode(p.read_bytes()).decode()
        content.append({
            "type": "image_url",
            "image_url": {"url": f"data:image/jpeg;base64,{b64}"},
        })
    last_err: Exception | None = None
    for _ in range(max_retries + 1):
        resp = client().chat.completions.create(
            model=config.MODELS["chat"],
            response_format={"type": "json_object"},
            messages=[
                {"role": "system", "content": system},
                {"role": "user", "content": content},
            ],
        )
        try:
            return json.loads(resp.choices[0].message.content)
        except (json.JSONDecodeError, TypeError) as e:
            last_err = e
    raise ValueError(f"Vision JSON 응답 파싱 실패: {last_err}")


def embed_texts(texts: list[str]) -> list[list[float]]:
    """text-embedding-3-small, 100건 배치"""
    out: list[list[float]] = []
    for i in range(0, len(texts), 100):
        batch = texts[i:i + 100]
        resp = client().embeddings.create(model=config.MODELS["embedding"], input=batch)
        out.extend(d.embedding for d in resp.data)
    return out
