"""FastAPI 앱: 라우트 + lifespan(워커 스레드 기동). 비즈니스 로직은 각 모듈에."""
import logging
import shutil
import uuid
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException, Query, UploadFile
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from app import config, db, pipeline, search, vectorstore

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")


@asynccontextmanager
async def lifespan(app: FastAPI):
    config.ensure_dirs()
    db.init_db()
    pipeline.start_worker()
    yield


app = FastAPI(title="영상 아카이브", lifespan=lifespan)


@app.middleware("http")
async def no_cache_static(request, call_next):
    """UI 파일은 항상 재검증 — 새 기능이 새로고침만으로 반영되도록"""
    resp = await call_next(request)
    p = request.url.path
    if p == "/" or p.endswith((".html", ".js", ".css")):
        resp.headers["Cache-Control"] = "no-cache"
    return resp


@app.post("/api/videos", status_code=202)
async def upload_videos(file: list[UploadFile]):
    created = []
    for f in file:
        ext = Path(f.filename or "video").suffix or ".mp4"
        stored = config.UPLOAD_DIR / f"{uuid.uuid4().hex}{ext}"
        size = 0
        with open(stored, "wb") as out:
            while chunk := await f.read(1024 * 1024):
                out.write(chunk)
                size += len(chunk)
        video_id = db.insert_video(f.filename or stored.name, str(stored), size)
        pipeline.enqueue(video_id)
        created.append({"id": video_id, "filename": f.filename})
    return created


@app.get("/api/videos")
def get_videos():
    return db.list_videos()


@app.get("/api/videos/{video_id}")
def get_video(video_id: int):
    d = db.video_detail(video_id)
    if d is None:
        raise HTTPException(404)
    return d


@app.post("/api/videos/{video_id}/retry", status_code=202)
def retry_video(video_id: int):
    if db.get_video(video_id) is None:
        raise HTTPException(404)
    try:
        vectorstore.delete_video(video_id)
    except Exception:
        logging.getLogger(__name__).exception("Chroma 벡터 삭제 실패 — 계속 진행")
    db.reset_video(video_id)
    report_path = config.REPORTS_DIR / f"{video_id}.md"
    report_path.unlink(missing_ok=True)
    pipeline.enqueue(video_id)
    return {"id": video_id, "status": "queued"}


@app.delete("/api/videos/{video_id}", status_code=204)
def remove_video(video_id: int):
    video = db.get_video(video_id)
    if video is None:
        raise HTTPException(404)
    try:
        vectorstore.delete_video(video_id)
    except Exception:
        logging.getLogger(__name__).exception("Chroma 벡터 삭제 실패 — 계속 진행")
    db.delete_video(video_id)
    # 디스크 산출물 정리
    Path(video["stored_path"]).unlink(missing_ok=True)
    (config.REPORTS_DIR / f"{video_id}.md").unlink(missing_ok=True)
    shutil.rmtree(config.AUDIO_DIR / str(video_id), ignore_errors=True)
    shutil.rmtree(config.FRAMES_DIR / str(video_id), ignore_errors=True)


@app.get("/api/videos/{video_id}/report")
def get_report(video_id: int):
    path = config.REPORTS_DIR / f"{video_id}.md"
    if not path.exists():
        raise HTTPException(404, "보고서가 아직 없습니다")
    return FileResponse(path, media_type="text/markdown; charset=utf-8",
                        filename=f"report_{video_id}.md")


@app.get("/api/search")
def api_search(
    q: str = "",
    mode: str = Query("hybrid", pattern="^(hybrid|keyword|vector|filter)$"),
    video_id: int | None = None,
    type: str | None = Query(None, pattern="^(transcript|scene)$"),
    limit: int = Query(20, ge=1, le=100),
):
    return search.run_search(q, mode, video_id, type, limit)


@app.get("/api/metrics")
def get_metrics():
    return db.metrics()


DB_VIEW_TABLES = {"videos", "segments", "flagged", "segments_fts"}


@app.get("/api/db/{table}")
def db_view(table: str, limit: int = Query(50, ge=1, le=200), offset: int = Query(0, ge=0)):
    if table not in DB_VIEW_TABLES:
        raise HTTPException(404, f"조회 가능한 테이블: {sorted(DB_VIEW_TABLES)}")
    conn = db.get_conn()
    total = conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
    if table == "segments_fts":
        cur = conn.execute("SELECT rowid, text FROM segments_fts LIMIT ? OFFSET ?", (limit, offset))
    else:
        cur = conn.execute(f"SELECT * FROM {table} ORDER BY 1 DESC LIMIT ? OFFSET ?", (limit, offset))
    columns = [d[0] for d in cur.description]
    return {"table": table, "total": total, "limit": limit, "offset": offset,
            "columns": columns, "rows": [list(r) for r in cur.fetchall()]}


@app.get("/api/flagged")
def get_flagged(video_id: int | None = None):
    rows = db.list_flagged(video_id)
    for r in rows:
        fp = r.get("frame_path")
        r["frame_url"] = (
            f"/frames/{r['video_id']}/{Path(fp).name}"
            if fp and Path(fp).exists() else None
        )
        r["legal_basis"] = config.legal_basis(r["category"])
    return rows


config.ensure_dirs()  # mount 시점에 디렉터리가 있어야 함
app.mount("/frames", StaticFiles(directory=config.FRAMES_DIR), name="frames")
app.mount("/media", StaticFiles(directory=config.UPLOAD_DIR), name="media")
app.mount("/", StaticFiles(directory=config.STATIC_DIR, html=True))
