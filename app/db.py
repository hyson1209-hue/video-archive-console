"""SQLite 저장소: 스레드당 연결(WAL), 스키마 초기화, CRUD 헬퍼"""
import json
import sqlite3
import threading
from datetime import datetime
from pathlib import PurePath

from app import config

_local = threading.local()

SCHEMA = """
CREATE TABLE IF NOT EXISTS videos (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    filename      TEXT NOT NULL,
    stored_path   TEXT NOT NULL,
    size_bytes    INTEGER,
    duration_sec  REAL,
    status        TEXT NOT NULL DEFAULT 'queued',
    stages        TEXT NOT NULL DEFAULT '{}',
    created_at    TEXT NOT NULL DEFAULT (datetime('now','localtime')),
    finished_at   TEXT
);

CREATE TABLE IF NOT EXISTS segments (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    video_id    INTEGER NOT NULL REFERENCES videos(id) ON DELETE CASCADE,
    type        TEXT NOT NULL CHECK(type IN ('transcript','scene')),
    start_time  REAL NOT NULL,
    end_time    REAL,
    text        TEXT NOT NULL,
    extra       TEXT DEFAULT '{}',
    embedded    INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_segments_video ON segments(video_id, type);

CREATE VIRTUAL TABLE IF NOT EXISTS segments_fts USING fts5(
    text,
    content='segments',
    content_rowid='id',
    tokenize='trigram case_sensitive 0'
);
CREATE TRIGGER IF NOT EXISTS seg_ai AFTER INSERT ON segments BEGIN
    INSERT INTO segments_fts(rowid, text) VALUES (new.id, new.text);
END;
CREATE TRIGGER IF NOT EXISTS seg_ad AFTER DELETE ON segments BEGIN
    INSERT INTO segments_fts(segments_fts, rowid, text) VALUES ('delete', old.id, old.text);
END;
CREATE TRIGGER IF NOT EXISTS seg_au AFTER UPDATE OF text ON segments BEGIN
    INSERT INTO segments_fts(segments_fts, rowid, text) VALUES ('delete', old.id, old.text);
    INSERT INTO segments_fts(rowid, text) VALUES (new.id, new.text);
END;

CREATE TABLE IF NOT EXISTS flagged (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    video_id      INTEGER NOT NULL REFERENCES videos(id) ON DELETE CASCADE,
    segment_id    INTEGER REFERENCES segments(id),
    category      TEXT NOT NULL,
    confidence    REAL,
    reason        TEXT,
    timestamp_sec REAL,
    frame_path    TEXT,
    created_at    TEXT NOT NULL DEFAULT (datetime('now','localtime'))
);
"""


def get_conn() -> sqlite3.Connection:
    conn = getattr(_local, "conn", None)
    if conn is None:
        config.ensure_dirs()
        conn = sqlite3.connect(config.DB_PATH)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA foreign_keys=ON")
        conn.execute("PRAGMA busy_timeout=5000")
        _local.conn = conn
    return conn


def init_db() -> None:
    get_conn().executescript(SCHEMA)
    get_conn().commit()


# ---------- videos ----------

def insert_video(filename: str, stored_path: str, size_bytes: int) -> int:
    conn = get_conn()
    cur = conn.execute(
        "INSERT INTO videos (filename, stored_path, size_bytes) VALUES (?,?,?)",
        (filename, stored_path, size_bytes),
    )
    conn.commit()
    return cur.lastrowid


def get_video(video_id: int) -> sqlite3.Row | None:
    return get_conn().execute("SELECT * FROM videos WHERE id=?", (video_id,)).fetchone()


def list_videos() -> list[dict]:
    rows = get_conn().execute(
        """SELECT v.*,
                  (SELECT COUNT(*) FROM flagged f WHERE f.video_id=v.id) AS flag_count
           FROM videos v ORDER BY v.id DESC"""
    ).fetchall()
    out = []
    for r in rows:
        d = dict(r)
        d["stages"] = json.loads(d["stages"])
        d["has_report"] = (config.REPORTS_DIR / f"{d['id']}.md").exists()
        d["media_url"] = "/media/" + PurePath(d["stored_path"]).name
        out.append(d)
    return out


def video_detail(video_id: int) -> dict | None:
    r = get_video(video_id)
    if r is None:
        return None
    d = dict(r)
    d["stages"] = json.loads(d["stages"])
    d["has_report"] = (config.REPORTS_DIR / f"{video_id}.md").exists()
    d["media_url"] = "/media/" + PurePath(d["stored_path"]).name
    d["flag_count"] = get_conn().execute(
        "SELECT COUNT(*) FROM flagged WHERE video_id=?", (video_id,)
    ).fetchone()[0]
    return d


def set_video_status(video_id: int, status: str, finished: bool = False) -> None:
    conn = get_conn()
    if finished:
        conn.execute(
            "UPDATE videos SET status=?, finished_at=datetime('now','localtime') WHERE id=?",
            (status, video_id),
        )
    else:
        conn.execute("UPDATE videos SET status=? WHERE id=?", (status, video_id))
    conn.commit()


def set_video_duration(video_id: int, duration: float) -> None:
    conn = get_conn()
    conn.execute("UPDATE videos SET duration_sec=? WHERE id=?", (duration, video_id))
    conn.commit()


def set_stage(video_id: int, key: str, status: str, error: str | None = None) -> None:
    conn = get_conn()
    row = conn.execute("SELECT stages FROM videos WHERE id=?", (video_id,)).fetchone()
    stages = json.loads(row["stages"]) if row else {}
    stages[key] = {
        "status": status,
        "error": (error[:500] if error else None),
        "at": datetime.now().isoformat(timespec="seconds"),
    }
    conn.execute("UPDATE videos SET stages=? WHERE id=?", (json.dumps(stages, ensure_ascii=False), video_id))
    conn.commit()


def get_stages(video_id: int) -> dict:
    row = get_conn().execute("SELECT stages FROM videos WHERE id=?", (video_id,)).fetchone()
    return json.loads(row["stages"]) if row else {}


def pending_video_ids() -> list[int]:
    rows = get_conn().execute(
        "SELECT id FROM videos WHERE status IN ('queued','processing') ORDER BY id"
    ).fetchall()
    return [r["id"] for r in rows]


def reset_video(video_id: int) -> None:
    """재처리 준비: 기존 색인/플래그 제거, 상태 초기화 (FTS는 삭제 트리거가 처리)"""
    conn = get_conn()
    conn.execute("DELETE FROM segments WHERE video_id=?", (video_id,))
    conn.execute("DELETE FROM flagged WHERE video_id=?", (video_id,))
    conn.execute(
        "UPDATE videos SET status='queued', stages='{}', finished_at=NULL WHERE id=?",
        (video_id,),
    )
    conn.commit()


def delete_video(video_id: int) -> None:
    conn = get_conn()
    conn.execute("DELETE FROM videos WHERE id=?", (video_id,))  # segments/flagged는 CASCADE
    conn.commit()


# ---------- segments ----------

def insert_segments(video_id: int, seg_type: str, segs: list[dict]) -> list[int]:
    """segs: [{start, end, text, extra?}] → 삽입된 segment id 목록 (FTS는 트리거가 처리)"""
    conn = get_conn()
    ids = []
    for s in segs:
        cur = conn.execute(
            "INSERT INTO segments (video_id, type, start_time, end_time, text, extra) VALUES (?,?,?,?,?,?)",
            (video_id, seg_type, s["start"], s.get("end"), s["text"],
             json.dumps(s.get("extra", {}), ensure_ascii=False)),
        )
        ids.append(cur.lastrowid)
    conn.commit()
    return ids


def mark_embedded(segment_ids: list[int]) -> None:
    conn = get_conn()
    conn.executemany("UPDATE segments SET embedded=1 WHERE id=?", [(i,) for i in segment_ids])
    conn.commit()


def get_segments(segment_ids: list[int]) -> dict[int, dict]:
    if not segment_ids:
        return {}
    qs = ",".join("?" * len(segment_ids))
    rows = get_conn().execute(
        f"""SELECT s.*, v.filename AS video_filename, v.duration_sec AS video_duration
            FROM segments s JOIN videos v ON v.id = s.video_id
            WHERE s.id IN ({qs})""",
        segment_ids,
    ).fetchall()
    return {r["id"]: dict(r) for r in rows}


def segments_for_video(video_id: int, seg_type: str | None = None) -> list[dict]:
    q = """SELECT * FROM segments WHERE video_id=?"""
    args: list = [video_id]
    if seg_type:
        q += " AND type=?"
        args.append(seg_type)
    q += " ORDER BY start_time"
    return [dict(r) for r in get_conn().execute(q, args).fetchall()]


def unembedded_segments() -> list[dict]:
    return [dict(r) for r in get_conn().execute(
        "SELECT * FROM segments WHERE embedded=0 ORDER BY id"
    ).fetchall()]


# ---------- metrics ----------

def metrics() -> dict:
    """평가지표 집계: 아카이브 규모 · 파이프라인 성공률 · 색인 품질 · 금칙 검수"""
    conn = get_conn()

    videos = conn.execute("SELECT * FROM videos").fetchall()
    by_status: dict[str, int] = {}
    stage_stats: dict[str, dict[str, int]] = {}   # stage → {done, failed, total}
    proc_seconds = 0.0
    proc_video_seconds = 0.0
    for v in videos:
        by_status[v["status"]] = by_status.get(v["status"], 0) + 1
        for k, s in json.loads(v["stages"]).items():
            st = stage_stats.setdefault(k, {"done": 0, "failed": 0})
            if s["status"] in st:
                st[s["status"]] += 1
        if v["finished_at"] and v["created_at"]:
            try:
                t0 = datetime.strptime(v["created_at"], "%Y-%m-%d %H:%M:%S")
                t1 = datetime.strptime(v["finished_at"], "%Y-%m-%d %H:%M:%S")
                dt = (t1 - t0).total_seconds()
                if dt > 0 and v["duration_sec"]:
                    proc_seconds += dt
                    proc_video_seconds += v["duration_sec"]
            except ValueError:
                pass

    seg = conn.execute(
        """SELECT COUNT(*) AS total,
                  SUM(CASE WHEN type='transcript' THEN 1 ELSE 0 END) AS transcript,
                  SUM(CASE WHEN type='scene' THEN 1 ELSE 0 END) AS scene,
                  SUM(embedded) AS embedded
           FROM segments"""
    ).fetchone()

    flags = conn.execute(
        """SELECT category, COUNT(*) AS cnt, AVG(confidence) AS avg_conf
           FROM flagged GROUP BY category ORDER BY cnt DESC"""
    ).fetchall()

    total_dur = conn.execute("SELECT COALESCE(SUM(duration_sec),0) FROM videos").fetchone()[0]
    total_size = conn.execute("SELECT COALESCE(SUM(size_bytes),0) FROM videos").fetchone()[0]

    stages = {
        k: {
            "done": s["done"], "failed": s["failed"],
            "rate": round(s["done"] / (s["done"] + s["failed"]) * 100, 1)
                    if (s["done"] + s["failed"]) else None,
        }
        for k, s in stage_stats.items()
    }
    seg_total = seg["total"] or 0
    return {
        "videos": {
            "total": len(videos),
            "by_status": by_status,
            "total_duration_sec": total_dur,
            "total_size_bytes": total_size,
        },
        "segments": {
            "total": seg_total,
            "transcript": seg["transcript"] or 0,
            "scene": seg["scene"] or 0,
            "embedded": seg["embedded"] or 0,
            "embedded_rate": round((seg["embedded"] or 0) / seg_total * 100, 1) if seg_total else None,
        },
        "pipeline": {
            "stages": stages,
            # 처리 배속: 영상 1초를 처리하는 데 걸린 실제 시간의 역수 (1.0 = 실시간)
            "speed_ratio": round(proc_video_seconds / proc_seconds, 2) if proc_seconds else None,
            "avg_process_sec_per_video_min": round(proc_seconds / (proc_video_seconds / 60), 1)
                                             if proc_video_seconds else None,
        },
        "flagged": {
            "total": sum(f["cnt"] for f in flags),
            "by_category": [
                {"category": f["category"], "count": f["cnt"],
                 "avg_confidence": round(f["avg_conf"], 2) if f["avg_conf"] is not None else None}
                for f in flags
            ],
        },
    }


# ---------- flagged ----------

def insert_flagged(video_id: int, category: str, confidence: float | None, reason: str | None,
                   timestamp_sec: float | None, frame_path: str | None,
                   segment_id: int | None = None) -> int:
    conn = get_conn()
    cur = conn.execute(
        "INSERT INTO flagged (video_id, segment_id, category, confidence, reason, timestamp_sec, frame_path) "
        "VALUES (?,?,?,?,?,?,?)",
        (video_id, segment_id, category, confidence, reason, timestamp_sec, frame_path),
    )
    conn.commit()
    return cur.lastrowid


def list_flagged(video_id: int | None = None) -> list[dict]:
    base = "SELECT f.*, v.filename AS video_filename FROM flagged f JOIN videos v ON v.id=f.video_id"
    if video_id is not None:
        rows = get_conn().execute(
            base + " WHERE f.video_id=? ORDER BY f.timestamp_sec", (video_id,)
        ).fetchall()
    else:
        rows = get_conn().execute(base + " ORDER BY f.id DESC").fetchall()
    return [dict(r) for r in rows]
