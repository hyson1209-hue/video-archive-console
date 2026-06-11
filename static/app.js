/* 영상 아카이브 콘솔 프런트엔드 */
"use strict";

const $ = (sel) => document.querySelector(sel);

const STAGE_LABELS = {
  probe: "검증", audio: "음성추출", whisper: "전사", correct: "교정",
  index_transcript: "자막색인", frames: "프레임", vision: "장면분석",
  index_scenes: "장면색인", report: "보고서", notify: "알림",
};
const STAGE_ORDER = Object.keys(STAGE_LABELS);
const STATUS_LABELS = { queued: "대기", processing: "처리중", done: "완료", partial: "부분완료", failed: "실패" };
const SRC_LABELS = { keyword: "키워드", vector: "벡터", both: "둘 다", filter: "필터" };

function esc(s) {
  const d = document.createElement("div");
  d.textContent = s ?? "";
  return d.innerHTML;
}
function fmtTs(sec) {
  sec = Math.floor(sec || 0);
  return String(Math.floor(sec / 60)).padStart(2, "0") + ":" + String(sec % 60).padStart(2, "0");
}

/* ---------- ① 업로드 (XHR: 진행 이벤트 필요) ---------- */
const dropZone = $("#drop-zone");
const fileInput = $("#file-input");
$("#browse-btn").addEventListener("click", () => fileInput.click());
fileInput.addEventListener("change", () => { uploadFiles([...fileInput.files]); fileInput.value = ""; });

["dragover", "dragenter"].forEach((ev) =>
  dropZone.addEventListener(ev, (e) => { e.preventDefault(); dropZone.classList.add("dragover"); }));
["dragleave", "drop"].forEach((ev) =>
  dropZone.addEventListener(ev, (e) => { e.preventDefault(); dropZone.classList.remove("dragover"); }));
dropZone.addEventListener("drop", (e) => {
  const files = [...e.dataTransfer.files].filter((f) => f.type.startsWith("video/") || /\.(mp4|mov|mkv|avi|webm)$/i.test(f.name));
  if (files.length) uploadFiles(files);
});

function uploadFiles(files) {
  for (const file of files) {
    const li = document.createElement("li");
    li.innerHTML = `<span>${esc(file.name)}</span><span class="pct">0%</span><progress max="100" value="0"></progress>`;
    $("#upload-list").appendChild(li);
    const pctEl = li.querySelector(".pct");
    const bar = li.querySelector("progress");

    const form = new FormData();
    form.append("file", file);
    const xhr = new XMLHttpRequest();
    xhr.open("POST", "/api/videos");
    xhr.upload.onprogress = (e) => {
      if (!e.lengthComputable) return;
      const pct = Math.round((e.loaded / e.total) * 100);
      bar.value = pct;
      pctEl.textContent = pct + "%";
    };
    xhr.onload = () => {
      if (xhr.status === 202) {
        pctEl.textContent = "대기열 등록됨";
        setTimeout(() => li.remove(), 2500);
        refreshVideos();
      } else {
        pctEl.textContent = "실패 (" + xhr.status + ")";
        pctEl.style.color = "var(--red)";
      }
    };
    xhr.onerror = () => { pctEl.textContent = "네트워크 오류"; pctEl.style.color = "var(--red)"; };
    xhr.send(form);
  }
}

/* ---------- 영상 모니터 창 (썸네일 더블클릭 → 해당 마커로 이동) ---------- */
const videoMap = {}; // id → {media_url, filename}

function openViewer(videoId, startTime) {
  window.open(
    `/viewer.html?video=${videoId}&t=${startTime || 0}`,
    "archiveViewer",
    "width=980,height=860,menubar=no,toolbar=no",
  );
}

// 결과/금칙 썸네일 더블클릭 위임
document.addEventListener("dblclick", (e) => {
  const el = e.target.closest("[data-play-video]");
  if (!el) return;
  openViewer(Number(el.dataset.playVideo), Number(el.dataset.playTime || 0));
});

/* ---------- ② 영상 목록 + 폴링 ---------- */
let pollTimer = null;

async function refreshVideos() {
  let videos, flags;
  try {
    [videos, flags] = await Promise.all([
      fetch("/api/videos").then((r) => r.json()),
      fetch("/api/flagged").then((r) => r.json()),
    ]);
  } catch { return; }
  for (const v of videos) videoMap[v.id] = { media_url: v.media_url, filename: v.filename };
  const flagsByVideo = {};
  for (const f of flags) (flagsByVideo[f.video_id] ??= []).push(f);

  $("#video-count").textContent = videos.length ? `${videos.length}개` : "";
  const list = $("#video-list");
  if (!videos.length) {
    list.innerHTML = '<p class="empty">아직 등록된 영상이 없습니다.</p>';
  } else {
    list.innerHTML = videos.map((v) => renderVideoCard(v, flagsByVideo[v.id] || [])).join("");
  }

  // 검색 필터의 영상 드롭다운 동기화
  const sel = $("#filter-video");
  const cur = sel.value;
  sel.innerHTML = '<option value="">전체 영상</option>' +
    videos.map((v) => `<option value="${v.id}">${esc(v.filename)}</option>`).join("");
  sel.value = cur;

  const active = videos.some((v) => v.status === "queued" || v.status === "processing");
  if (active && !pollTimer) pollTimer = setInterval(refreshVideos, 2000);
  if (!active && pollTimer) { clearInterval(pollTimer); pollTimer = null; }
}

function renderVideoCard(v, vflags) {
  const stages = STAGE_ORDER.filter((k) => v.stages[k] || v.status !== "queued")
    .map((k) => {
      const st = v.stages[k];
      const cls = st ? "s-" + st.status : "";
      const err = st && st.error ? ` title="${esc(st.error)}"` : "";
      return `<span class="stage ${cls}"${err}>${STAGE_LABELS[k]}</span>`;
    }).join("");
  const foot = [];
  if (v.flag_count > 0) foot.push(`<span class="flag-badge">⚑ 금칙 ${v.flag_count}건</span>`);
  if (v.has_report) foot.push(`<a class="report-link" href="/api/videos/${v.id}/report">분석 보고서 ↓</a>`);
  if (v.duration_sec) foot.push(`<button class="card-btn" onclick="openViewer(${v.id}, 0)">▶ 모니터</button>`);
  if (v.status === "failed" || v.status === "partial")
    foot.push(`<button class="card-btn" onclick="retryVideo(${v.id})">↻ 재처리</button>`);
  if (v.status !== "processing")
    foot.push(`<button class="card-btn danger" onclick="deleteVideo(${v.id})">✕ 삭제</button>`);
  return `
  <article class="video-card">
    <div class="video-head">
      <span class="video-name">${esc(v.filename)}</span>
      <span class="video-meta">#${v.id}${v.duration_sec ? " · " + fmtTs(v.duration_sec) : ""}</span>
      <span class="status-pill status-${v.status}">${STATUS_LABELS[v.status] || v.status}</span>
    </div>
    <div class="stage-strip">${stages}</div>
    ${renderVideoFlags(vflags)}
    ${foot.length ? `<div class="video-foot">${foot.join("")}</div>` : ""}
  </article>`;
}

function renderVideoFlags(vflags) {
  if (!vflags.length) return "";
  const items = vflags.map((f) => {
    const tip = esc(
      `${f.category} (신뢰도 ${f.confidence != null ? Math.round(f.confidence * 100) + "%" : "?"})\n` +
      `${f.reason || ""}\n근거: 방송심의에 관한 규정 ${f.legal_basis || "-"}\n더블클릭하면 모니터 창에서 이 장면으로 이동합니다`
    );
    const img = f.frame_url
      ? `<img src="${f.frame_url}" alt="" loading="lazy">`
      : '<div class="vflag-noimg">no frame</div>';
    return `
    <figure class="vflag" data-play-video="${f.video_id}" data-play-time="${f.timestamp_sec || 0}" title="${tip}">
      ${img}
      <figcaption>
        <span class="vflag-cat">⚑ ${esc(f.category)} · ${fmtTs(f.timestamp_sec)}</span>
        <span class="vflag-basis">${esc(f.legal_basis || "")}</span>
      </figcaption>
    </figure>`;
  }).join("");
  return `<div class="vflag-strip">${items}</div>`;
}

async function retryVideo(id) {
  await fetch(`/api/videos/${id}/retry`, { method: "POST" });
  refreshVideos();
}

async function deleteVideo(id) {
  if (!confirm(`영상 #${id}을(를) 색인·보고서와 함께 삭제할까요?`)) return;
  await fetch(`/api/videos/${id}`, { method: "DELETE" });
  refreshVideos();
}

/* ---------- ③ 검색 ---------- */
$("#search-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const q = $("#search-q").value.trim();
  const mode = $("#search-mode").value;
  if (mode !== "filter" && !q) return;

  const params = new URLSearchParams({ q, mode });
  if ($("#filter-video").value) params.set("video_id", $("#filter-video").value);
  if ($("#filter-type").value) params.set("type", $("#filter-type").value);

  $("#search-meta").textContent = "검색 중…";
  $("#search-results").innerHTML = "";
  let data;
  try {
    const resp = await fetch("/api/search?" + params);
    if (!resp.ok) throw new Error(resp.status);
    data = await resp.json();
  } catch (err) {
    $("#search-meta").textContent = "검색 실패: " + err.message;
    return;
  }

  lastKeywords = data.decomposed?.keywords || [];
  // 모니터 창 마커용으로 검색 결과 저장
  try {
    localStorage.setItem("va_search", JSON.stringify({
      query: q,
      results: data.results.map((r) => ({
        video_id: r.video_id, start_time: r.start_time, end_time: r.end_time,
        source: r.source, type: r.type, text: r.text,
      })),
    }));
  } catch {}
  let meta = `결과 ${data.results.length}건 · 모드: ${SRC_LABELS[mode] || mode}`;
  if (data.stats) {
    const s = data.stats;
    const parts = [];
    if (mode !== "vector") parts.push(`키워드 후보 ${s.keyword_candidates}건`);
    if (mode !== "keyword") parts.push(`벡터 후보 ${s.vector_candidates}건`);
    meta += " · " + parts.join(" · ");
    const src = s.sources;
    meta += `<br>출처 분포: <span class="src-badge b-both">둘 다 ${src.both}</span> ` +
            `<span class="src-badge b-keyword">키워드 ${src.keyword}</span> ` +
            `<span class="src-badge b-vector">벡터 ${src.vector}</span>`;
    const kws = Object.entries(s.keyword_hits || {});
    if (kws.length) {
      meta += "<br>키워드별 일치: " + kws.map(([k, n]) =>
        `<code class="${n ? "" : "kw-miss"}">${esc(k)} ${n}건</code>`).join(" ");
    }
  } else if (data.decomposed) {
    meta += ` · 키워드 <code>${esc(data.decomposed.keywords.join(", "))}</code>`;
  }
  if (data.decomposed?.degraded) meta += " <em>(쿼리 분해 강등됨)</em>";
  $("#search-meta").innerHTML = meta;

  $("#search-results").innerHTML = data.results.length
    ? data.results.map(renderResult).join("")
    : '<p class="empty">결과가 없습니다.</p>';
});

let lastKeywords = [];

function renderResult(r) {
  const text = highlight(esc(r.text), lastKeywords);
  const playAttrs = `data-play-video="${r.video_id}" data-play-time="${r.start_time}" title="더블클릭하면 모니터 창의 해당 마커로 이동합니다"`;
  const thumb = r.thumbnail
    ? `<img class="result-thumb" src="${r.thumbnail}" alt="" loading="lazy" ${playAttrs}>`
    : `<div class="result-thumb result-thumb-empty" ${playAttrs}>${r.type === "transcript" ? "자막" : "장면"}</div>`;
  return `
  <article class="result-card src-${r.source}">
    ${thumb}
    <div class="result-body">
      <div class="result-head">
        <span class="result-video">${esc(r.video_filename)}</span>
        <span class="ts">${fmtTs(r.start_time)}${r.end_time ? "–" + fmtTs(r.end_time) : ""}</span>
        <span class="type-chip">${r.type === "transcript" ? "자막" : "장면"}</span>
        <span class="src-badge b-${r.source}">${SRC_LABELS[r.source] || r.source}</span>
      </div>
      <p class="result-text">${text}</p>
      ${renderTimeline(r)}
      <p class="result-why">${esc(r.explanation)}</p>
    </div>
  </article>`;
}

function renderTimeline(r) {
  const dur = r.video_duration;
  if (!dur || dur <= 0) return "";
  const startPct = Math.min(100, (r.start_time / dur) * 100);
  const endPct = r.end_time ? Math.min(100, (r.end_time / dur) * 100) : startPct;
  const width = Math.max(endPct - startPct, 1.2);
  return `
  <div class="tl" title="${fmtTs(r.start_time)} / 전체 ${fmtTs(dur)}">
    <div class="tl-range" style="left:${startPct.toFixed(1)}%;width:${width.toFixed(1)}%"></div>
    <span class="tl-label tl-l0">00:00</span>
    <span class="tl-label tl-l1">${fmtTs(dur)}</span>
  </div>`;
}

function highlight(escapedText, keywords) {
  let out = escapedText;
  for (const kw of keywords) {
    if (!kw) continue;
    const re = new RegExp(kw.replace(/[.*+?^${}()|[\]\\]/g, "\\$&"), "gi");
    out = out.replace(re, (m) => `<b>${m}</b>`);
  }
  return out;
}

/* ---------- 보조 창 ---------- */
document.getElementById("db-btn").addEventListener("click", () => {
  window.open("/db.html", "archiveDb", "width=1100,height=800,menubar=no,toolbar=no");
});
document.getElementById("metrics-btn").addEventListener("click", () => {
  window.open("/metrics.html", "archiveMetrics", "width=960,height=900,menubar=no,toolbar=no");
});

/* ---------- 초기화 ---------- */
refreshVideos();
