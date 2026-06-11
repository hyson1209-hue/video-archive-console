"""분석 파이프라인: 전용 워커 스레드 1개 + 큐. 스테이지별 실패 격리(가능한 범위까지 색인)."""
import json
import logging
import queue
import shutil
import subprocess
import threading
from pathlib import Path

from app import ai, config, db, notify, report, vectorstore

log = logging.getLogger(__name__)

_queue: "queue.Queue[int]" = queue.Queue()
_worker: threading.Thread | None = None


def enqueue(video_id: int) -> None:
    _queue.put(video_id)


def start_worker() -> None:
    global _worker
    if _worker is not None and _worker.is_alive():
        return
    if shutil.which("ffmpeg") is None or shutil.which("ffprobe") is None:
        log.error("ffmpeg/ffprobe를 PATH에서 찾을 수 없습니다 — 파이프라인 비활성")
        return
    # 재시작 복구: 미완료 영상 재적재
    for vid in db.pending_video_ids():
        _queue.put(vid)
    _worker = threading.Thread(target=_worker_loop, daemon=True, name="pipeline-worker")
    _worker.start()


def _worker_loop() -> None:
    while True:
        video_id = _queue.get()
        try:
            process_video(video_id)
        except Exception:
            # 최외곽 방어선 — 워커 스레드가 죽으면 이후 업로드가 영원히 대기한다
            log.exception("영상 %s 처리 중 미처리 예외", video_id)
            try:
                db.set_video_status(video_id, "failed", finished=True)
            except Exception:
                log.exception("상태 기록 실패")


def _run_stage(video_id: int, key: str, fn, *args):
    """스테이지 러너: 상태 기록 + 예외 격리. 실패 시 None 반환."""
    db.set_stage(video_id, key, "running")
    try:
        result = fn(*args)
        db.set_stage(video_id, key, "done")
        return result
    except Exception as e:
        log.exception("영상 %s 스테이지 %s 실패", video_id, key)
        db.set_stage(video_id, key, "failed", error=str(e))
        return None


def process_video(video_id: int) -> None:
    video = db.get_video(video_id)
    if video is None:
        return
    db.set_video_status(video_id, "processing")
    src = Path(video["stored_path"])

    duration = _run_stage(video_id, "probe", _probe, src)
    if duration is None:
        db.set_video_status(video_id, "failed", finished=True)
        return
    db.set_video_duration(video_id, duration)

    # ---- 음성 분기 (2–5): 실패해도 영상 분기는 계속 ----
    transcript_ok = False
    audio_chunks = _run_stage(video_id, "audio", _extract_audio, video_id, src, duration)
    if audio_chunks:
        raw_segs = _run_stage(video_id, "whisper", _transcribe_chunks, audio_chunks)
        if raw_segs:
            corrected = _run_stage(video_id, "correct", _correct_transcript, raw_segs)
            segs = corrected if corrected else [
                {"start": s["start"], "end": s["end"], "text": s["text"], "extra": {}}
                for s in raw_segs
            ]
            if _run_stage(video_id, "index_transcript", _index_segments, video_id, "transcript", segs) is not None:
                transcript_ok = True

    # ---- 영상 분기 (6–8) ----
    scenes_ok = False
    frames = _run_stage(video_id, "frames", _extract_frames, video_id, src)
    if frames:
        scene_segs = _run_stage(video_id, "vision", _analyze_frames, video_id, frames, video["filename"])
        if scene_segs:
            if _run_stage(video_id, "index_scenes", _index_segments, video_id, "scene", scene_segs) is not None:
                scenes_ok = True

    # ---- 보고서 + 완료 알림 (비치명) ----
    _run_stage(video_id, "report", report.generate, video_id)
    _run_stage(video_id, "notify", _notify_done, video_id)

    stages = db.get_stages(video_id)
    failed = [k for k, v in stages.items() if v["status"] == "failed"]
    if transcript_ok or scenes_ok:
        db.set_video_status(video_id, "partial" if failed else "done", finished=True)
    else:
        db.set_video_status(video_id, "failed", finished=True)


# ---------- 스테이지 구현 ----------

def _ff(args: list[str]) -> subprocess.CompletedProcess:
    proc = subprocess.run(args, capture_output=True, text=True, encoding="utf-8", errors="replace")
    if proc.returncode != 0:
        raise RuntimeError(f"{args[0]} 실패 (code {proc.returncode}): {proc.stderr[-400:]}")
    return proc


def _probe(src: Path) -> float:
    proc = _ff(["ffprobe", "-v", "error", "-print_format", "json",
                "-show_format", "-show_streams", str(src)])
    info = json.loads(proc.stdout)
    if not any(s.get("codec_type") == "video" for s in info.get("streams", [])):
        raise ValueError("비디오 스트림이 없는 파일입니다")
    return float(info["format"]["duration"])


def _extract_audio(video_id: int, src: Path, duration: float) -> list[Path]:
    """mono 16kHz 48kbps mp3. 길면 audio_chunk_sec 단위 분할. → 청크 경로 목록(순서대로)"""
    if not _has_audio_stream(src):
        raise ValueError("오디오 스트림이 없습니다")
    chunk_sec = config.PIPELINE["audio_chunk_sec"]
    out_dir = config.AUDIO_DIR / str(video_id)
    out_dir.mkdir(parents=True, exist_ok=True)
    common = ["-vn", "-ac", "1", "-ar", "16000", "-b:a", "48k"]
    if duration <= chunk_sec:
        out = out_dir / "audio.mp3"
        _ff(["ffmpeg", "-y", "-i", str(src), *common, str(out)])
        return [out]
    pattern = out_dir / "chunk_%03d.mp3"
    _ff(["ffmpeg", "-y", "-i", str(src), *common,
         "-f", "segment", "-segment_time", str(chunk_sec), "-reset_timestamps", "1",
         str(pattern)])
    return sorted(out_dir.glob("chunk_*.mp3"))


def _has_audio_stream(src: Path) -> bool:
    proc = _ff(["ffprobe", "-v", "error", "-select_streams", "a",
                "-show_entries", "stream=codec_type", "-print_format", "json", str(src)])
    return bool(json.loads(proc.stdout).get("streams"))


def _transcribe_chunks(chunks: list[Path]) -> list[dict]:
    chunk_sec = config.PIPELINE["audio_chunk_sec"]
    segs: list[dict] = []
    for idx, chunk in enumerate(chunks):
        offset = idx * chunk_sec if len(chunks) > 1 else 0
        for s in ai.transcribe(chunk):
            segs.append({"start": s["start"] + offset, "end": s["end"] + offset, "text": s["text"]})
    if not segs:
        raise ValueError("전사 결과가 비어 있습니다")
    return segs


def _correct_transcript(raw_segs: list[dict]) -> list[dict]:
    """GPT-5.5 교정. 경계·타임스탬프 유지, 원문은 extra.raw_text 보존."""
    system = (
        "당신은 음성 인식 자막 교정 전문가입니다. 주어진 자막 세그먼트의 오탈자, 잘못 인식된 단어, "
        "띄어쓰기를 교정하세요. 세그먼트 개수와 순서, 타임스탬프는 절대 변경하지 마세요. "
        '반드시 {"segments": [{"start": ..., "end": ..., "text": "..."}]} JSON으로만 응답하세요.'
    )
    out: list[dict] = []
    BATCH = 50
    for i in range(0, len(raw_segs), BATCH):
        batch = raw_segs[i:i + BATCH]
        resp = ai.chat_json(system, json.dumps({"segments": batch}, ensure_ascii=False))
        fixed = resp.get("segments", [])
        if len(fixed) != len(batch):
            raise ValueError(f"교정 결과 세그먼트 수 불일치 ({len(fixed)} != {len(batch)})")
        for raw, fx in zip(batch, fixed):
            out.append({
                "start": raw["start"], "end": raw["end"],
                "text": str(fx.get("text", raw["text"])).strip() or raw["text"],
                "extra": {"raw_text": raw["text"]},
            })
    return out


def _index_segments(video_id: int, seg_type: str, segs: list[dict]) -> int:
    """SQLite 삽입(트리거가 FTS 반영) → 임베딩 → Chroma. 임베딩 실패는 비치명(embedded=0 유지)."""
    ids = db.insert_segments(video_id, seg_type, segs)
    texts = [s["text"] for s in segs]
    try:
        embeddings = ai.embed_texts(texts)
        vectorstore.add_segments(
            ids, texts, embeddings,
            [{"video_id": video_id, "type": seg_type, "start_time": float(s["start"])} for s in segs],
        )
        db.mark_embedded(ids)
    except Exception:
        log.exception("영상 %s %s 임베딩 실패 — FTS 색인은 완료됨 (embedded=0)", video_id, seg_type)
    return len(ids)


def _extract_frames(video_id: int, src: Path) -> list[tuple[Path, float]]:
    """고정 간격 프레임 추출 → [(경로, 영상 내 시각)]"""
    interval = config.PIPELINE["frame_interval_sec"]
    max_frames = config.PIPELINE["max_frames"]
    out_dir = config.FRAMES_DIR / str(video_id)
    out_dir.mkdir(parents=True, exist_ok=True)
    _ff(["ffmpeg", "-y", "-i", str(src),
         "-vf", f"fps=1/{interval},scale=768:-2", "-q:v", "4",
         "-frames:v", str(max_frames),
         str(out_dir / "%05d.jpg")])
    frames = sorted(out_dir.glob("*.jpg"))
    if not frames:
        raise ValueError("추출된 프레임이 없습니다")
    # ffmpeg fps 필터: n번째 출력(1-base)은 대략 (n-1)*interval 시점
    return [(p, (i) * interval) for i, p in enumerate(frames)]


def _analyze_frames(video_id: int, frames: list[tuple[Path, float]], filename: str) -> list[dict]:
    """Vision 배치 분석: 장면 설명 + 금칙 검수. 배치마다 flagged 기록 + 즉시 텔레그램 경고."""
    interval = config.PIPELINE["frame_interval_sec"]
    per_call = config.PIPELINE["frames_per_vision_call"]
    categories = "\n".join(
        f"- {c['name']}: {c['description']}"
        + (f" [근거: 방송심의에 관한 규정 {c['legal_basis']}]" if c.get("legal_basis") else "")
        for c in config.PROHIBITED_CATEGORIES
    )
    system = (
        "당신은 영상 아카이브용 장면 분석가이자 '방송심의에 관한 규정'(방송통신심의위원회규칙) "
        "기준의 콘텐츠 심의 검수자입니다. "
        "주어진 프레임들을 순서대로 분석해 각 프레임의 장면을 한국어 한두 문장으로 묘사하고, "
        "아래 금칙 카테고리에 해당하는 내용이 있으면 flags에 기록하세요.\n\n"
        f"금칙 카테고리:\n{categories}\n\n"
        '반드시 다음 JSON으로만 응답하세요: {"frames": [{"description": "...", '
        '"flags": [{"category": "카테고리명", "confidence": 0.0~1.0, "reason": "한 줄 근거"}]}]}'
    )
    scene_segs: list[dict] = []
    failed_batches = 0
    for i in range(0, len(frames), per_call):
        batch = frames[i:i + per_call]
        try:
            resp = ai.vision_json(
                system,
                f"프레임 {len(batch)}장입니다. 순서대로 분석하세요.",
                [p for p, _ in batch],
            )
            results = resp.get("frames", [])
        except Exception:
            log.exception("영상 %s Vision 배치 %s 실패 — 건너뜀", video_id, i // per_call)
            failed_batches += 1
            continue
        new_flags: list[dict] = []
        for (path, ts), r in zip(batch, results):
            desc = str(r.get("description", "")).strip()
            if desc:
                scene_segs.append({
                    "start": ts, "end": ts + interval, "text": desc,
                    "extra": {"frame_path": str(path)},
                })
            for fl in r.get("flags", []) or []:
                db.insert_flagged(
                    video_id, str(fl.get("category", "기타")),
                    fl.get("confidence"), fl.get("reason"), ts, str(path),
                )
                new_flags.append({"category": fl.get("category"), "ts": ts,
                                  "reason": fl.get("reason")})
        if new_flags:
            lines = "\n".join(
                f"• [{_fmt_ts(f['ts'])}] {f['category']} — {f['reason']}"
                + (f"\n  근거: 방송심의에 관한 규정 {config.legal_basis(f['category'])}"
                   if config.legal_basis(f["category"]) else "")
                for f in new_flags
            )
            notify.send(f"🚨 금칙 콘텐츠 감지\n영상: {filename}\n{lines}")
    if not scene_segs and failed_batches:
        raise ValueError(f"모든 Vision 배치 실패 ({failed_batches}건)")
    return scene_segs


def _notify_done(video_id: int) -> None:
    d = db.video_detail(video_id)
    stages = d["stages"]
    failed = [k for k, v in stages.items() if v["status"] == "failed"]
    n_tr = len(db.segments_for_video(video_id, "transcript"))
    n_sc = len(db.segments_for_video(video_id, "scene"))
    dur = d.get("duration_sec") or 0
    msg = (
        f"✅ 색인 완료: {d['filename']}\n"
        f"길이: {_fmt_ts(dur)} · 자막 {n_tr}건 · 장면 {n_sc}건 · 금칙 {d['flag_count']}건"
    )
    if failed:
        msg += f"\n⚠️ 실패 스테이지: {', '.join(failed)}"
    notify.send(msg)


def _fmt_ts(sec: float) -> str:
    sec = int(sec)
    return f"{sec // 60:02d}:{sec % 60:02d}"
