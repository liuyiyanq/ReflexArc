// Last week's visits bar chart: rendered on native Canvas so values are drawn visually and unreadable by DOM-only runners.
// Each bar is registered in window.__hits (page coordinates) for golden scripts; clicking a bar opens that day's channel breakdown.
(() => {
  const canvas = document.getElementById("visits-chart");
  const data = JSON.parse(canvas.dataset.series);
  const ctx = canvas.getContext("2d");
  const FONT = '13px -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif';
  const left = 60, bottom = 270, top = 30, width = canvas.width - left - 20;
  const max = Math.max(...data.map((d) => d.pv)) * 1.2;
  const week = ["Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat"];
  ctx.font = FONT;
  ctx.strokeStyle = "#e5e6eb";
  for (let i = 0; i <= 4; i++) {
    const y = bottom - (bottom - top) * i / 4;
    ctx.beginPath(); ctx.moveTo(left, y); ctx.lineTo(left + width, y); ctx.stroke();
    ctx.fillStyle = "#8f959e"; ctx.textAlign = "right"; ctx.fillText(Math.round(max * i / 4), left - 8, y + 4);
  }
  const slot = width / data.length, bw = slot * 0.55, bars = [];
  window.__hits = [];
  const r = canvas.getBoundingClientRect();
  data.forEach((d, i) => {
    const h = (bottom - top) * d.pv / max, x = left + slot * i + (slot - bw) / 2, y = bottom - h;
    ctx.fillStyle = "#3370ff"; ctx.fillRect(x, y, bw, h);
    ctx.fillStyle = "#1f2329"; ctx.textAlign = "center"; ctx.fillText(String(d.pv), x + bw / 2, y - 6);
    const dt = new Date(d.day + "T00:00:00");
    ctx.fillStyle = "#646a73";
    ctx.fillText(`${dt.getMonth() + 1}/${dt.getDate()} ${week[dt.getDay()]}`, x + bw / 2, bottom + 18);
    bars.push({x, y, w: bw, h, day: d.day});
    window.__hits.push({id: d.day, x: r.left + window.scrollX + x + bw / 2, y: r.top + window.scrollY + y + h / 2});
  });
  canvas.addEventListener("click", (e) => {
    const b = canvas.getBoundingClientRect();
    const x = (e.clientX - b.left) * canvas.width / b.width, y = (e.clientY - b.top) * canvas.height / b.height;
    const hit = bars.find((t) => x >= t.x && x <= t.x + t.w && y >= t.y && y <= t.y + t.h);
    if (hit) location.href = "/visits/" + hit.day;
  });
})();
