"""영상별 분석 보고서 .md 생성 (요약 / 장면 타임라인 / 금칙 발견 / 권장 조치)"""
import json

from app import ai, config, db


def _fmt_ts(sec: float | None) -> str:
    sec = int(sec or 0)
    return f"{sec // 60:02d}:{sec % 60:02d}"


def generate(video_id: int) -> str:
    """GPT-5.5로 보고서 작성 후 data/reports/{id}.md 저장. → 파일 경로"""
    d = db.video_detail(video_id)
    transcripts = db.segments_for_video(video_id, "transcript")
    scenes = db.segments_for_video(video_id, "scene")
    flags = db.list_flagged(video_id)

    if not transcripts and not scenes:
        raise ValueError("색인된 세그먼트가 없어 보고서를 생성할 수 없습니다")

    # 입력 자료 (토큰 절약: 자막은 앞부분 위주 발췌)
    payload = {
        "영상명": d["filename"],
        "길이": _fmt_ts(d.get("duration_sec")),
        "자막_발췌": [
            {"t": _fmt_ts(s["start_time"]), "text": s["text"]} for s in transcripts[:80]
        ],
        "장면_타임라인": [
            {"t": _fmt_ts(s["start_time"]), "desc": s["text"]} for s in scenes
        ],
        "금칙_발견": [
            {"t": _fmt_ts(f["timestamp_sec"]), "category": f["category"],
             "confidence": f["confidence"], "reason": f["reason"],
             "근거_조항": config.legal_basis(f["category"])} for f in flags
        ],
    }
    system = (
        "당신은 영상 아카이브 운영 담당자를 위한 분석 보고서 작성자입니다. "
        "주어진 자료로 한국어 마크다운 보고서를 작성하세요. 구성은 정확히 다음 4개 섹션입니다:\n"
        "## 요약 — 영상 내용 3~5문장 요약\n"
        "## 장면 타임라인 — 시각별 주요 장면 표 또는 목록\n"
        "## 금지 콘텐츠 발견사항 — 발견 내역과 심각도, '방송심의에 관한 규정' 근거 조항 명시. "
        "없으면 '발견된 항목 없음'\n"
        "## 권장 조치 — 운영자가 취해야 할 구체적 조치 (편집/블러/모자이크/검토 등). "
        "금칙이 없으면 '추가 조치 불필요'\n"
        "마크다운 본문만 출력하세요. 코드펜스로 감싸지 마세요."
    )
    body = ai.chat_text(system, json.dumps(payload, ensure_ascii=False))

    path = config.REPORTS_DIR / f"{video_id}.md"
    header = f"# 분석 보고서: {d['filename']}\n\n- 영상 ID: {video_id}\n- 길이: {_fmt_ts(d.get('duration_sec'))}\n- 생성일: {d.get('finished_at') or d['created_at']}\n\n"
    path.write_text(header + body.strip() + "\n", encoding="utf-8")
    return str(path)
