/* 관계형 DB 뷰 */
"use strict";

const LIMIT = 50;
let table = "videos";
let offset = 0;
let total = 0;

const esc = (s) => { const d = document.createElement("div"); d.textContent = s ?? ""; return d.innerHTML; };

async function load() {
  let data;
  try {
    data = await (await fetch(`/api/db/${table}?limit=${LIMIT}&offset=${offset}`)).json();
  } catch { return; }
  total = data.total;
  document.getElementById("db-range").textContent =
    total ? `${data.offset + 1}–${Math.min(data.offset + LIMIT, total)} / ${total}행` : "0행";

  const head = "<tr>" + data.columns.map((c) => `<th>${esc(c)}</th>`).join("") + "</tr>";
  const body = data.rows.map((row) =>
    "<tr>" + row.map((v) => {
      const s = v === null ? "" : String(v);
      const cls = v === null ? ' class="db-null"' : "";
      return `<td${cls} title="${esc(s)}">${v === null ? "NULL" : esc(s)}</td>`;
    }).join("") + "</tr>"
  ).join("");
  document.getElementById("db-table").innerHTML =
    head + (body || `<tr><td colspan="${data.columns.length}" class="db-null">데이터 없음</td></tr>`);
}

document.getElementById("db-tabs").addEventListener("click", (e) => {
  const btn = e.target.closest(".db-tab");
  if (!btn) return;
  document.querySelectorAll(".db-tab").forEach((b) => b.classList.toggle("active", b === btn));
  table = btn.dataset.table;
  offset = 0;
  load();
});
document.getElementById("db-prev").addEventListener("click", () => { offset = Math.max(0, offset - LIMIT); load(); });
document.getElementById("db-next").addEventListener("click", () => { if (offset + LIMIT < total) { offset += LIMIT; load(); } });
document.getElementById("db-reload").addEventListener("click", load);

load();
