/* 평가지표 대시보드 */
"use strict";

const STAGE_LABELS = {
  probe: "검증", audio: "음성추출", whisper: "전사", correct: "교정",
  index_transcript: "자막색인", frames: "프레임", vision: "장면분석",
  index_scenes: "장면색인", report: "보고서", notify: "알림",
};
const STATUS_LABELS = { queued: "대기", processing: "처리중", done: "완료", partial: "부분완료", failed: "실패" };
const STATUS_COLORS = { queued: "#8a93a0", processing: "#6cb2ff", done: "#5dd39e", partial: "#ffb454", failed: "#ff6b6b" };

const esc = (s) => { const d = document.createElement("div"); d.textContent = s ?? ""; return d.innerHTML; };
const fmtDur = (sec) => {
  sec = Math.floor(sec || 0);
  const h = Math.floor(sec / 3600), m = Math.floor((sec % 3600) / 60), s = sec % 60;
  return h ? `${h}시간 ${m}분` : m ? `${m}분 ${s}초` : `${s}초`;
};
const fmtBytes = (b) => {
  if (!b) return "0 B";
  const u = ["B", "KB", "MB", "GB"]; let i = 0;
  while (b >= 1024 && i < u.length - 1) { b /= 1024; i++; }
  return b.toFixed(i ? 1 : 0) + " " + u[i];
};

function donut(pct, color, label, sub) {
  const p = pct == null ? 0 : pct;
  return `
  <div class="kpi-card">
    <div class="donut" style="background:conic-gradient(${color} ${p * 3.6}deg, var(--line) 0deg)">
      <div class="donut-hole"><span>${pct == null ? "—" : pct + "%"}</span></div>
    </div>
    <div class="kpi-label">${label}</div>
    <div class="kpi-sub">${sub}</div>
  </div>`;
}

function kpi(value, label, sub) {
  return `
  <div class="kpi-card">
    <div class="kpi-value">${value}</div>
    <div class="kpi-label">${label}</div>
    <div class="kpi-sub">${sub || ""}</div>
  </div>`;
}

function bar(label, pct, color, detail) {
  const p = pct == null ? 0 : pct;
  return `
  <div class="mt-bar-row">
    <span class="mt-bar-label">${label}</span>
    <div class="mt-bar"><div class="mt-bar-fill" style="width:${p}%;background:${color}"></div></div>
    <span class="mt-bar-val">${pct == null ? "—" : pct + "%"}</span>
    <span class="mt-bar-detail">${detail || ""}</span>
  </div>`;
}

async function tick() {
  document.getElementById("mt-clock").textContent = new Date().toLocaleTimeString("ko-KR");
  let m;
  try { m = await (await fetch("/api/metrics")).json(); } catch { return; }

  // ---- KPI 카드 ----
  const v = m.videos, sg = m.segments, pl = m.pipeline, fl = m.flagged;
  const doneCnt = (v.by_status.done || 0) + (v.by_status.partial || 0);
  const successRate = v.total ? Math.round(doneCnt / v.total * 1000) / 10 : null;
  document.getElementById("kpi-grid").innerHTML =
    kpi(v.total, "아카이브 영상", `${fmtDur(v.total_duration_sec)} · ${fmtBytes(v.total_size_bytes)}`) +
    kpi(sg.total, "색인 세그먼트", `자막 ${sg.transcript} · 장면 ${sg.scene}`) +
    donut(successRate, "var(--green)", "색인 성공률", `완료+부분 ${doneCnt}/${v.total}편`) +
    donut(sg.embedded_rate, "var(--blue)", "임베딩 완료율", `${sg.embedded}/${sg.total} 벡터화`) +
    kpi(fl.total, "금칙 감지", fl.by_category.length ? `${fl.by_category.length}개 카테고리` : "없음") +
    kpi(pl.speed_ratio != null ? "×" + pl.speed_ratio : "—", "처리 배속",
        pl.avg_process_sec_per_video_min != null ? `영상 1분당 ${pl.avg_process_sec_per_video_min}초 소요` : "측정 전");

  // ---- 스테이지 성공률 ----
  const stages = Object.entries(STAGE_LABELS)
    .filter(([k]) => m.pipeline.stages[k])
    .map(([k, label]) => {
      const s = m.pipeline.stages[k];
      const color = s.rate == null ? "var(--line)" : s.rate >= 100 ? "var(--green)" : s.rate >= 50 ? "var(--amber)" : "var(--red)";
      return bar(label, s.rate, color, `${s.done}성공 / ${s.failed}실패`);
    }).join("");
  document.getElementById("mt-stages").innerHTML = stages || '<p class="empty">아직 처리 이력이 없습니다.</p>';

  // ---- 상태 분포 (스택 바) ----
  const total = v.total || 1;
  const stack = Object.entries(v.by_status)
    .map(([st, n]) => `<div class="mt-stack-seg" style="width:${n / total * 100}%;background:${STATUS_COLORS[st]}" title="${STATUS_LABELS[st]} ${n}편"></div>`)
    .join("");
  const legend = Object.entries(v.by_status)
    .map(([st, n]) => `<span class="mt-legend"><i style="background:${STATUS_COLORS[st]}"></i>${STATUS_LABELS[st]} ${n}</span>`)
    .join("");
  document.getElementById("mt-status").innerHTML =
    `<div class="mt-stack">${stack}</div><div class="mt-legends">${legend}</div>`;

  // ---- 색인 구성 ----
  const segTotal = sg.total || 1;
  document.getElementById("mt-segments").innerHTML =
    bar("자막", Math.round(sg.transcript / segTotal * 1000) / 10, "var(--blue)", `${sg.transcript}건`) +
    bar("장면", Math.round(sg.scene / segTotal * 1000) / 10, "var(--amber)", `${sg.scene}건`);

  // ---- 금칙 카테고리 ----
  const maxCnt = Math.max(1, ...fl.by_category.map((c) => c.count));
  document.getElementById("mt-flags").innerHTML = fl.by_category.length
    ? fl.by_category.map((c) =>
        bar(esc(c.category), Math.round(c.count / maxCnt * 100), "var(--red)",
            `${c.count}건${c.avg_confidence != null ? ` · 평균 신뢰도 ${Math.round(c.avg_confidence * 100)}%` : ""}`)
      ).join("")
    : '<p class="empty">감지된 금칙 콘텐츠가 없습니다.</p>';
}

tick();
setInterval(tick, 5000);
