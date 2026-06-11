"""하이브리드 검색: GPT 쿼리 분해 → FTS(BM25)+벡터 후보 → RRF 융합 → 출처/설명 부착"""
import json
import logging
from pathlib import Path

from app import ai, config, db, vectorstore

log = logging.getLogger(__name__)

MIN_TRIGRAM_LEN = 3  # trigram 토크나이저는 3자 미만 MATCH 불가 → LIKE 폴백


def run_search(q: str, mode: str, video_id: int | None, seg_type: str | None, limit: int) -> dict:
    filters = {"video_id": video_id, "type": seg_type}

    if mode == "filter":
        return {"mode": mode, "query": q, "results": _filter_search(filters, limit)}

    if not q.strip():
        return {"mode": mode, "query": q, "results": []}

    decomp = _decompose_query(q)
    # 명시적 파라미터가 GPT가 추출한 필터보다 우선
    for k in ("video_id", "type"):
        if filters[k] is None and decomp["filters"].get(k) is not None:
            filters[k] = decomp["filters"][k]

    kw_list: list[tuple[int, int]] = []   # (segment_id, rank 1-base)
    kw_hits: dict[str, int] = {}          # 키워드별 일치 세그먼트 수
    vec_list: list[tuple[int, int, float]] = []  # (segment_id, rank, distance)
    pool = config.SEARCH["candidate_pool"]

    if mode in ("hybrid", "keyword"):
        kw_list, kw_hits = _keyword_candidates(decomp["keywords"], filters, pool)
    if mode in ("hybrid", "vector"):
        vec_list = _vector_candidates(decomp["semantic_query"], filters, pool)

    results = _fuse(kw_list, vec_list, decomp, limit)
    sources = {"both": 0, "keyword": 0, "vector": 0}
    for r in results:
        sources[r["source"]] += 1
    stats = {
        "keyword_hits": kw_hits,
        "keyword_candidates": len(kw_list),
        "vector_candidates": len(vec_list),
        "sources": sources,
    }
    return {"mode": mode, "query": q, "decomposed": decomp, "stats": stats, "results": results}


# ---------- 쿼리 분해 ----------

def _decompose_query(q: str) -> dict:
    """GPT-5.5로 자연어 쿼리 분해. 실패 시 단순 분리로 강등 — 검색은 항상 동작."""
    videos = [{"id": v["id"], "filename": v["filename"]} for v in db.list_videos()]
    system = (
        "당신은 영상 아카이브 검색 쿼리 분석가입니다. 사용자의 자연어 검색어를 분해하세요.\n"
        "- keywords: 전문(全文) 검색에 쓸 핵심 한국어 키워드 (동의어 1~2개 포함 가능)\n"
        "- semantic_query: 의미 검색용으로 정제한 서술형 문장\n"
        "- filters: 특정 영상을 지칭하면 해당 video_id, 자막/대사만 원하면 type=transcript, "
        "장면/화면만 원하면 type=scene, 아니면 null\n"
        f"등록된 영상 목록: {json.dumps(videos, ensure_ascii=False)}\n"
        '반드시 JSON으로만 응답: {"keywords": [...], "semantic_query": "...", '
        '"filters": {"video_id": null, "type": null}}'
    )
    try:
        resp = ai.chat_json(system, q)
        keywords = [str(k).strip() for k in resp.get("keywords", []) if str(k).strip()]
        return {
            "keywords": keywords or q.split(),
            "semantic_query": str(resp.get("semantic_query") or q),
            "filters": resp.get("filters") or {},
            "degraded": False,
        }
    except Exception:
        log.exception("쿼리 분해 실패 — 단순 분리로 강등")
        return {"keywords": q.split(), "semantic_query": q, "filters": {}, "degraded": True}


# ---------- 후보 수집 ----------

def _filter_clause(filters: dict, prefix: str = "s.") -> tuple[str, list]:
    clauses, args = [], []
    if filters.get("video_id") is not None:
        clauses.append(f"{prefix}video_id = ?")
        args.append(filters["video_id"])
    if filters.get("type") is not None:
        clauses.append(f"{prefix}type = ?")
        args.append(filters["type"])
    return (" AND " + " AND ".join(clauses) if clauses else ""), args


def _keyword_candidates(keywords: list[str], filters: dict, pool: int) -> tuple[list[tuple[int, int]], dict[str, int]]:
    """키워드별 FTS(≥3자)/LIKE(<3자) 검색 → ([(segment_id, rank)], {키워드: 일치 수})"""
    conn = db.get_conn()
    extra_sql, extra_args = _filter_clause(filters)
    scored: dict[int, float] = {}  # segment_id → 점수 (높을수록 좋음)
    hits: dict[str, int] = {}

    for kw in keywords:
        if not kw:
            continue
        if len(kw) >= MIN_TRIGRAM_LEN:
            rows = conn.execute(
                f"""SELECT f.rowid AS sid, bm25(segments_fts) AS score
                    FROM segments_fts f JOIN segments s ON s.id = f.rowid
                    WHERE segments_fts MATCH ?{extra_sql}
                    ORDER BY score LIMIT ?""",
                ['"' + kw.replace('"', '""') + '"', *extra_args, pool],
            ).fetchall()
            hits[kw] = len(rows)
            for r in rows:
                scored[r["sid"]] = max(scored.get(r["sid"], float("-inf")), -r["score"])  # bm25는 낮을수록 좋음 → 부호 반전
        else:
            rows = conn.execute(
                f"""SELECT s.id AS sid,
                           (LENGTH(s.text) - LENGTH(REPLACE(s.text, ?, ''))) / LENGTH(?) AS cnt
                    FROM segments s
                    WHERE s.text LIKE ? ESCAPE '\\'{extra_sql}
                    LIMIT ?""",
                [kw, kw, f"%{_escape_like(kw)}%", *extra_args, pool],
            ).fetchall()
            hits[kw] = len(rows)
            for r in rows:
                scored[r["sid"]] = max(scored.get(r["sid"], float("-inf")), float(r["cnt"]))

    ranked = sorted(scored.items(), key=lambda x: x[1], reverse=True)[:pool]
    return [(sid, i + 1) for i, (sid, _) in enumerate(ranked)], hits


def _escape_like(s: str) -> str:
    return s.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _vector_candidates(semantic_query: str, filters: dict, pool: int) -> list[tuple[int, int, float]]:
    where_parts = []
    if filters.get("video_id") is not None:
        where_parts.append({"video_id": {"$eq": int(filters["video_id"])}})
    if filters.get("type") is not None:
        where_parts.append({"type": {"$eq": filters["type"]}})
    where = None
    if len(where_parts) == 1:
        where = where_parts[0]
    elif where_parts:
        where = {"$and": where_parts}
    try:
        emb = ai.embed_texts([semantic_query])[0]
        hits = vectorstore.query(emb, pool, where)
    except Exception:
        log.exception("벡터 검색 실패 — 키워드 결과만 사용")
        return []
    return [(sid, i + 1, dist) for i, (sid, dist) in enumerate(hits)]


# ---------- 융합 + 출처/설명 ----------

def _fuse(kw_list: list[tuple[int, int]], vec_list: list[tuple[int, int, float]],
          decomp: dict, limit: int) -> list[dict]:
    k = config.SEARCH["rrf_k"]
    w_kw = config.SEARCH["weight_keyword"]
    w_vec = config.SEARCH["weight_vector"]

    kw_rank = {sid: r for sid, r in kw_list}
    vec_rank = {sid: (r, dist) for sid, r, dist in vec_list}

    scores: dict[int, float] = {}
    for sid, r in kw_rank.items():
        scores[sid] = scores.get(sid, 0.0) + w_kw / (k + r)
    for sid, (r, _) in vec_rank.items():
        scores[sid] = scores.get(sid, 0.0) + w_vec / (k + r)

    top = sorted(scores.items(), key=lambda x: x[1], reverse=True)[:limit]
    seg_map = db.get_segments([sid for sid, _ in top])

    results = []
    for sid, score in top:
        seg = seg_map.get(sid)
        if seg is None:  # Chroma에만 남은 고아 id 방어
            continue
        in_kw, in_vec = sid in kw_rank, sid in vec_rank
        source = "both" if (in_kw and in_vec) else ("keyword" if in_kw else "vector")
        results.append({
            "segment_id": sid,
            "video_id": seg["video_id"],
            "video_filename": seg["video_filename"],
            "video_duration": seg.get("video_duration"),
            "type": seg["type"],
            "start_time": seg["start_time"],
            "end_time": seg["end_time"],
            "text": seg["text"],
            "thumbnail": _thumbnail(seg),
            "source": source,
            "score": round(score, 5),
            "explanation": _explain(source, seg, kw_rank.get(sid), vec_rank.get(sid), decomp),
        })
    return results


def _thumbnail(seg: dict) -> str | None:
    """세그먼트 대표 프레임 URL. scene은 extra.frame_path, transcript는 시각상 가장 가까운 프레임."""
    extra = seg.get("extra")
    if isinstance(extra, str):
        try:
            extra = json.loads(extra)
        except json.JSONDecodeError:
            extra = {}
    fp = (extra or {}).get("frame_path")
    if fp and Path(fp).exists():
        return f"/frames/{seg['video_id']}/{Path(fp).name}"
    frames_dir = config.FRAMES_DIR / str(seg["video_id"])
    if not frames_dir.is_dir():
        return None
    interval = config.PIPELINE["frame_interval_sec"]
    idx = int(seg["start_time"] // interval) + 1
    candidates = sorted(frames_dir.glob("*.jpg"))
    if not candidates:
        return None
    name = f"{idx:05d}.jpg"
    p = frames_dir / name
    if not p.exists():
        p = min(candidates, key=lambda c: abs(int(c.stem) - idx))
    return f"/frames/{seg['video_id']}/{p.name}"


def _explain(source: str, seg: dict, kw_r: int | None,
             vec_rv: tuple[int, float] | None, decomp: dict) -> str:
    matched = [kw for kw in decomp["keywords"] if kw and kw.lower() in seg["text"].lower()]
    kw_label = "', '".join(matched[:3]) if matched else None
    if source == "both":
        sim = 1 - vec_rv[1]
        parts = []
        parts.append(f"키워드 '{kw_label}' 일치 (키워드 {kw_r}위)" if kw_label
                     else f"키워드 검색 {kw_r}위")
        parts.append(f"의미 유사도 {sim:.2f} (벡터 {vec_rv[0]}위)")
        return " · ".join(parts)
    if source == "keyword":
        base = f"키워드 '{kw_label}' 일치 (BM25 {kw_r}위)" if kw_label else f"키워드 검색 {kw_r}위"
        return base + " — 의미 검색에는 미포함"
    sim = 1 - vec_rv[1]
    return (f"의미 유사도 {sim:.2f} — 정확한 키워드는 없지만 "
            f"'{decomp['semantic_query']}'와 의미상 유사")


# ---------- filter 모드 (GPT/FTS/Chroma 미사용) ----------

def _filter_search(filters: dict, limit: int) -> list[dict]:
    extra_sql, extra_args = _filter_clause(filters)
    rows = db.get_conn().execute(
        f"""SELECT s.*, v.filename AS video_filename, v.duration_sec AS video_duration
            FROM segments s JOIN videos v ON v.id = s.video_id
            WHERE 1=1{extra_sql}
            ORDER BY s.video_id, s.start_time LIMIT ?""",
        [*extra_args, limit],
    ).fetchall()
    return [{
        "segment_id": r["id"], "video_id": r["video_id"],
        "video_filename": r["video_filename"], "video_duration": r["video_duration"],
        "type": r["type"],
        "start_time": r["start_time"], "end_time": r["end_time"], "text": r["text"],
        "thumbnail": _thumbnail(dict(r)),
        "source": "filter", "score": None,
        "explanation": "메타데이터 필터 조건 일치 (시간순 정렬)",
    } for r in rows]


# ---------- 시드 (Phase 2 검증용): python -m app.search --seed ----------

SEED_SEGMENTS = [
    ("transcript", 0.0, 4.0, "안녕하세요, 오늘은 제주도 여행 브이로그를 시작합니다."),
    ("transcript", 4.0, 9.0, "공항에 도착해서 렌터카를 빌렸어요."),
    ("transcript", 9.0, 15.0, "바닷가 카페에서 커피를 마시면서 일몰을 봤습니다."),
    ("scene", 10.0, 20.0, "남자가 해변에서 담배를 피우고 있다. 흡연하는 장면이 뚜렷하다."),
    ("scene", 20.0, 30.0, "두 사람이 식당에서 소주를 마시며 건배한다."),
    ("transcript", 30.0, 35.0, "저녁에는 흑돼지 구이를 먹으러 갔습니다."),
    ("scene", 40.0, 50.0, "차량이 해안도로를 달리는 드론 촬영 장면."),
    ("transcript", 50.0, 55.0, "다음 날 아침 한라산 등반을 시작했어요."),
    ("scene", 60.0, 70.0, "정상에서 구름 위로 펼쳐진 풍경을 보여준다."),
    ("transcript", 70.0, 75.0, "구독과 좋아요 부탁드립니다. 다음 영상에서 만나요."),
]

if __name__ == "__main__":
    import sys
    if "--seed" in sys.argv:
        db.init_db()
        vid = db.insert_video("seed_제주도_브이로그.mp4", "data/uploads/seed.mp4", 0)
        db.set_video_status(vid, "done", finished=True)
        for t, s, e, text in SEED_SEGMENTS:
            db.insert_segments(vid, t, [{"start": s, "end": e, "text": text}])
        print(f"시드 영상 #{vid} + 세그먼트 {len(SEED_SEGMENTS)}건 삽입 완료")
        if "--embed" in sys.argv:
            segs = db.unembedded_segments()
            from app import vectorstore as vs
            embs = ai.embed_texts([x["text"] for x in segs])
            vs.add_segments(
                [x["id"] for x in segs], [x["text"] for x in segs], embs,
                [{"video_id": x["video_id"], "type": x["type"], "start_time": x["start_time"]} for x in segs],
            )
            db.mark_embedded([x["id"] for x in segs])
            print(f"임베딩 {len(segs)}건 완료")
