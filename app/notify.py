"""텔레그램 알림 (httpx 직접 호출). 실패해도 절대 예외를 전파하지 않는다."""
import logging

import httpx

from app import config

log = logging.getLogger(__name__)


def send(text: str) -> bool:
    token = config.env("TELEGRAM_BOT_TOKEN")
    chat_id = config.env("TELEGRAM_CHAT_ID")
    if not token or not chat_id:
        log.warning("텔레그램 토큰/챗ID 미설정 — 알림 생략")
        return False
    try:
        resp = httpx.post(
            f"https://api.telegram.org/bot{token}/sendMessage",
            json={"chat_id": chat_id, "text": text[:4096]},
            timeout=15,
        )
        resp.raise_for_status()
        return True
    except Exception:
        log.exception("텔레그램 전송 실패")
        return False
