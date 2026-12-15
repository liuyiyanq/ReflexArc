// Daily order count bar chart for the last 14 days: rendered on native Canvas so DOM-only executors cannot read values.
// Each bar is registered in window.__hits (page coordinates) for golden scripts; clicking a bar opens that day's order details.
(() => {
  const canvas = document.querySelector("canvas[data-series]");
  const data = JSON.parse(canvas.dataset.series);
  const ctx = canvas.getContext("2d");
  const FONT = '12px -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif';
  const left = 60, bottom = 270, top = 30, width = canvas.width - left - 20;
  const max = Math.max(...data.map((d) => d.n)) * 1.2;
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
    const h = (bottom - top) * d.n / max, x = left + slot * i + (slot - bw) / 2, y = bottom - h;
    ctx.fillStyle = "#3370ff"; ctx.fillRect(x, y, bw, h);
    ctx.fillStyle = "#1f2329"; ctx.textAlign = "center"; ctx.fillText(String(d.n), x + bw / 2, y - 6);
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
    if (hit) location.href = canvas.dataset.link + hit.day;
  });
})();
