/* 영상 모니터: 플레이어 + 검색 히트/금칙 마커 타임라인 */
"use strict";

const params = new URLSearchParams(location.search);
const videoId = Number(params.get("video"));
const targetT = parseFloat(params.get("t") || "0");

const SRC_LABELS = { keyword: "키워드", vector: "벡터", both: "둘 다", filter: "필터", flag: "금칙" };
const SRC_COLORS = {
  keyword: "var(--blue)", vector: "var(--green)", both: "var(--amber)",
  filter: "var(--txt-dim)", flag: "var(--red)",
};

const esc = (s) => { const d = document.createElement("div"); d.textContent = s ?? ""; return d.innerHTML; };
const fmtTs = (sec) => {
  sec = Math.floor(sec || 0);
  return String(Math.floor(sec / 60)).padStart(2, "0") + ":" + String(sec % 60).padStart(2, "0");
};

const video = document.getElementById("vw-video");
let duration = 0;
let markers = [];

async function init() {
  if (!videoId) {
    document.getElementById("vw-query").textContent = "영상이 지정되지 않았습니다. 메인 화면에서 섬네일을 더블클릭해 여세요.";
    return;
  }
  let info;
  try {
    info = await (await fetch(`/api/videos/${videoId}`)).json();
  } catch {
    document.getElementById("vw-query").textContent = "영상 정보를 불러오지 못했습니다.";
    return;
  }
  duration = info.duration_sec || 0;
  document.getElementById("vw-name").textContent = `#${videoId} ${info.filename}`;
  document.title = `영상 모니터 — ${info.filename}`;
  document.getElementById("vt-end").textContent = fmtTs(duration);
  video.src = info.media_url;

  // 마커 수집: ① 최근 검색 결과(localStorage) ② 금칙(flagged)
  let search = null;
  try { search = JSON.parse(localStorage.getItem("va_search") || "null"); } catch {}
  const searchMarkers = (search?.results || [])
    .filter((r) => r.video_id === videoId)
    .map((r) => ({
      time: r.start_time, end: r.end_time, kind: r.source,
      label: r.text, sub: `${r.type === "transcript" ? "자막" : "장면"} · ${SRC_LABELS[r.source]}`,
    }));
  let flags = [];
  try { flags = await (await fetch(`/api/flagged?video_id=${videoId}`)).json(); } catch {}
  const flagMarkers = flags.map((f) => ({
    time: f.timestamp_sec || 0, end: null, kind: "flag",
    label: `⚑ ${f.category} — ${f.reason || ""}`,
    sub: f.legal_basis ? `방송심의에 관한 규정 ${f.legal_basis}` : "금칙",
  }));
  markers = [...searchMarkers, ...flagMarkers].sort((a, b) => a.time - b.time);

  document.getElementById("vw-query").innerHTML = search?.query
    ? `검색어 <code>${esc(search.query)}</code> — 이 영상에서 ${searchMarkers.length}건 일치 · 금칙 ${flagMarkers.length}건`
    : `최근 검색 없음 · 금칙 ${flagMarkers.length}건`;

  renderTimeline();
  renderList();

  video.addEventListener("loadedmetadata", () => {
    if (!duration) { duration = video.duration; document.getElementById("vt-end").textContent = fmtTs(duration); renderTimeline(); }
    seekTo(targetT);
    video.play().catch(() => {});
  }, { once: true });
  video.addEventListener("timeupdate", updatePlayhead);
}

function seekTo(t) {
  video.currentTime = t || 0;
  // 가장 가까운 마커 활성화
  let best = -1, bestDiff = 3; // 3초 이내만 매칭
  markers.forEach((m, i) => {
    const d = Math.abs(m.time - t);
    if (d < bestDiff) { bestDiff = d; best = i; }
  });
  setActive(best);
}

function setActive(idx) {
  document.querySelectorAll(".vt-marker").forEach((el, i) => el.classList.toggle("active", i === idx));
  document.querySelectorAll(".vw-row").forEach((el, i) => el.classList.toggle("active", i === idx));
  const row = document.querySelectorAll(".vw-row")[idx];
  if (row) row.scrollIntoView({ block: "nearest", behavior: "smooth" });
}

function renderTimeline() {
  const track = document.getElementById("vt-track");
  track.querySelectorAll(".vt-marker, .vt-range").forEach((el) => el.remove());
  if (!duration) return;
  markers.forEach((m, i) => {
    if (m.end && m.end > m.time) {
      const rg = document.createElement("div");
      rg.className = "vt-range";
      rg.style.left = (m.time / duration * 100) + "%";
      rg.style.width = Math.max((m.end - m.time) / duration * 100, 0.5) + "%";
      rg.style.background = SRC_COLORS[m.kind];
      track.appendChild(rg);
    }
    const el = document.createElement("div");
    el.className = "vt-marker";
    el.style.left = (m.time / duration * 100) + "%";
    el.style.background = SRC_COLORS[m.kind];
    el.title = `[${fmtTs(m.time)}] ${m.label}`;
    el.addEventListener("click", () => { seekTo(m.time); video.play().catch(() => {}); });
    track.appendChild(el);
  });
  // 트랙 빈 곳 클릭 → 해당 비율로 시킹
  track.onclick = (e) => {
    if (e.target !== track) return;
    const rect = track.getBoundingClientRect();
    video.currentTime = (e.clientX - rect.left) / rect.width * duration;
  };
}

function updatePlayhead() {
  if (!duration) return;
  document.getElementById("vt-playhead").style.left = (video.currentTime / duration * 100) + "%";
}

function renderList() {
  document.getElementById("vw-list").innerHTML = markers.length
    ? markers.map((m, i) => `
      <div class="vw-row" data-i="${i}">
        <span class="ts">${fmtTs(m.time)}</span>
        <span class="src-badge b-${m.kind === "flag" ? "filter" : m.kind}" style="color:${SRC_COLORS[m.kind]};border-color:${SRC_COLORS[m.kind]}">${SRC_LABELS[m.kind]}</span>
        <span class="vw-row-text">${esc(m.label)}</span>
        <span class="vw-row-sub">${esc(m.sub || "")}</span>
      </div>`).join("")
    : '<p class="empty">표시할 마커가 없습니다. 메인 화면에서 검색하면 이 영상의 히트 지점이 마커로 나타납니다.</p>';
  document.querySelectorAll(".vw-row").forEach((el) => {
    el.addEventListener("click", () => {
      const m = markers[Number(el.dataset.i)];
      seekTo(m.time);
      video.play().catch(() => {});
    });
  });
}

init();
