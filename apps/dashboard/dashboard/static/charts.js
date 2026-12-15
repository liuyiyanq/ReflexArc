// Dashboard charts: drawn with native Canvas 2D; values and buttons exist only on the canvas and cannot be read by DOM-only executors.
// Each clickable shape is registered in window.__hits (page coordinates) so golden scripts can click them.
(() => {
  const FONT = '13px -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif';
  const BLUE = '#3370ff', RED = '#f54a45', GRAY = '#8f959e', GREEN = '#34c724';
  window.__hits = [];

  function setup(canvas, onClick) {
    const ctx = canvas.getContext('2d');
    const hits = [];
    canvas.addEventListener('click', (e) => {
      const r = canvas.getBoundingClientRect();
      const x = (e.clientX - r.left) * canvas.width / r.width, y = (e.clientY - r.top) * canvas.height / r.height;
      // Shapes registered later are on top and take hit-test priority
      for (let i = hits.length - 1; i >= 0; i--) {
        const h = hits[i];
        if (h.contains ? h.contains(x, y) : (x >= h.x && x <= h.x + h.w && y >= h.y && y <= h.y + h.h)) { onClick(h); return; }
      }
    });
    function hit(h) {
      hits.push(h);
      const r = canvas.getBoundingClientRect();
      const box = h.box || [h.x, h.y, h.w, h.h];
      window.__hits.push({id: h.id, kind: h.kind, x: r.left + window.scrollX + box[0] + box[2] / 2, y: r.top + window.scrollY + box[1] + box[3] / 2});
    }
    return {ctx, hit, reset() { hits.length = 0; window.__hits = []; ctx.clearRect(0, 0, canvas.width, canvas.height); }};
  }

  function post(action, fields) {
    const f = document.createElement('form');
    f.method = 'post'; f.action = action;
    for (const [k, v] of Object.entries(fields)) {
      const i = document.createElement('input'); i.type = 'hidden'; i.name = k; i.value = v; f.appendChild(i);
    }
    document.body.appendChild(f); f.submit();
  }

  function button(c, id, x, y, w, h, label, color) {
    c.ctx.fillStyle = color; c.ctx.fillRect(x, y, w, h);
    c.ctx.fillStyle = '#fff'; c.ctx.font = FONT; c.ctx.textAlign = 'center'; c.ctx.textBaseline = 'middle';
    c.ctx.fillText(label, x + w / 2, y + h / 2);
    c.hit({id, kind: 'button', x, y, w, h});
  }

  const money = (v) => 'CNY ' + v.toLocaleString('en-US', {minimumFractionDigits: 2, maximumFractionDigits: 2});
  const tenK = (v) => (v / 10000).toFixed(2);

  // Monthly revenue bar chart: bar tops show amounts (in 10k CNY), anomaly months are red; clicking a bar opens that month's detail page
  function monthlyBars(canvas, data) {
    const c = setup(canvas, (h) => { location.href = '/month/' + h.id; });
    const {ctx} = c, left = 70, bottom = 390, top = 40, width = canvas.width - left - 30;
    const max = Math.max(...data.map(d => d.revenue)) * 1.15;
    ctx.font = FONT; ctx.fillStyle = '#1f2329'; ctx.textAlign = 'left'; ctx.fillText('Monthly Revenue (10k CNY)', left, 22);
    ctx.strokeStyle = '#e5e6eb';
    for (let i = 0; i <= 4; i++) {
      const y = bottom - (bottom - top) * i / 4;
      ctx.beginPath(); ctx.moveTo(left, y); ctx.lineTo(left + width, y); ctx.stroke();
      ctx.fillStyle = GRAY; ctx.textAlign = 'right'; ctx.fillText((max * i / 4 / 10000).toFixed(0), left - 8, y + 4);
    }
    const slot = width / data.length, bw = slot * 0.6;
    data.forEach((d, i) => {
      const h = (bottom - top) * d.revenue / max, x = left + i * slot + (slot - bw) / 2, y = bottom - h;
      ctx.fillStyle = d.anomaly ? RED : BLUE; ctx.fillRect(x, y, bw, h);
      ctx.fillStyle = '#1f2329'; ctx.textAlign = 'center'; ctx.fillText(tenK(d.revenue), x + bw / 2, y - 6);
      ctx.fillStyle = GRAY; ctx.fillText(d.month, x + bw / 2, bottom + 18);
      c.hit({id: d.month, kind: 'bar', x, y, w: bw, h});
    });
    ctx.fillStyle = RED; ctx.fillRect(left + width - 150, 12, 12, 12);
    ctx.fillStyle = GRAY; ctx.textAlign = 'left'; ctx.fillText('Marked as anomaly', left + width - 132, 22);
  }

  // Daily revenue line chart: labels only the highest and lowest days; clicking a day opens the annotation modal; top-right button toggles anomaly status
  function dailyLine(canvas, data) {
    const c = setup(canvas, (h) => {
      if (h.kind === 'button') { post('/month/' + data.month + '/anomaly', {value: data.anomaly ? 0 : 1}); return; }
      document.getElementById('annotate-day').textContent = h.id;
      document.getElementById('annotate-day-input').value = h.id;
      document.getElementById('annotate-modal').hidden = false;
      document.getElementById('annotate-content').focus();
    });
    const {ctx} = c, left = 70, bottom = 380, top = 70, width = canvas.width - left - 40;
    const vals = data.days.map(d => d.revenue), max = Math.max(...vals) * 1.1, min = Math.min(...vals) * 0.85;
    const X = (i) => left + width * i / (data.days.length - 1), Y = (v) => bottom - (bottom - top) * (v - min) / (max - min);
    ctx.font = FONT; ctx.fillStyle = '#1f2329'; ctx.textAlign = 'left';
    ctx.fillText(data.month + ' Daily Revenue' + (data.anomaly ? ' (Marked as Anomaly)' : ''), left, 24);
    ctx.strokeStyle = '#e5e6eb';
    for (let i = 0; i <= 4; i++) {
      const v = min + (max - min) * i / 4, y = Y(v);
      ctx.beginPath(); ctx.moveTo(left, y); ctx.lineTo(left + width, y); ctx.stroke();
      ctx.fillStyle = GRAY; ctx.textAlign = 'right'; ctx.fillText(Math.round(v), left - 8, y + 4);
    }
    ctx.strokeStyle = BLUE; ctx.lineWidth = 2; ctx.beginPath();
    data.days.forEach((d, i) => (i ? ctx.lineTo(X(i), Y(d.revenue)) : ctx.moveTo(X(i), Y(d.revenue))));
    ctx.stroke(); ctx.lineWidth = 1;
    const iMax = vals.indexOf(Math.max(...vals)), iMin = vals.indexOf(Math.min(...vals));
    data.days.forEach((d, i) => {
      const x = X(i), y = Y(d.revenue), noted = data.notes.includes(d.day);
      ctx.fillStyle = noted ? '#ff8800' : BLUE; ctx.beginPath(); ctx.arc(x, y, noted ? 6 : 4, 0, Math.PI * 2); ctx.fill();
      const dayNum = Number(d.day.slice(8));
      if (dayNum === 1 || dayNum % 5 === 0) { ctx.fillStyle = GRAY; ctx.textAlign = 'center'; ctx.fillText('Day ' + dayNum, x, bottom + 20); }
      if (i === iMax || i === iMin) {
        ctx.fillStyle = i === iMax ? RED : GREEN; ctx.textAlign = 'center';
        ctx.fillText((i === iMax ? 'High ' : 'Low ') + 'Day ' + dayNum + ' ' + money(d.revenue), x, i === iMax ? y - 12 : y + 20);
      }
      // Clicking anywhere in a day's column (point, label, or x-axis tick) selects that day, since 30 points are too dense to hit directly
      const slot = width / (data.days.length - 1);
      c.hit({id: d.day, kind: 'point', x: x - slot / 2, y: top - 30, w: slot, h: bottom - top + 60});
    });
    button(c, 'anomaly', canvas.width - 190, 12, 150, 30, data.anomaly ? 'Unmark Anomaly' : 'Mark as Anomaly', data.anomaly ? GRAY : RED);
    document.getElementById('annotate-cancel').addEventListener('click', () => { document.getElementById('annotate-modal').hidden = true; });
  }

  // Regional pie chart: shows region name and share next to each slice; click a slice to select, then click the right-hand button to toggle key region
  function regionPie(canvas, data) {
    let selected = null;
    const total = data.reduce((s, d) => s + d.revenue, 0);
    const cx = 300, cy = 230, R = 170;
    const c = setup(canvas, (h) => {
      if (h.kind === 'button') {
        if (selected) post('/regions/' + encodeURIComponent(selected.name) + '/key', {value: selected.key ? 0 : 1});
        return;
      }
      selected = data.find(d => d.name === h.id); draw();
    });
    function draw() {
      c.reset();
      const {ctx} = c;
      let a = -Math.PI / 2;
      const colors = ['#3370ff', '#34c724', '#ff8800', '#7f3bf5', '#14c0ff', '#f54a45'];
      ctx.font = FONT;
      data.forEach((d, i) => {
        const span = Math.PI * 2 * d.revenue / total, start = a, end = a + span, mid = a + span / 2;
        const r = selected && selected.name === d.name ? R + 12 : R;
        ctx.fillStyle = colors[i % colors.length]; ctx.beginPath(); ctx.moveTo(cx, cy); ctx.arc(cx, cy, r, start, end); ctx.closePath(); ctx.fill();
        const lx = cx + Math.cos(mid) * (R + 40), ly = cy + Math.sin(mid) * (R + 40);
        ctx.fillStyle = '#1f2329'; ctx.textAlign = Math.cos(mid) >= 0 ? 'left' : 'right';
        ctx.fillText((d.key ? '★ ' : '') + d.name + ' ' + d.share + '%', lx, ly);
        const px = cx + Math.cos(mid) * R * 0.6, py = cy + Math.sin(mid) * R * 0.6;
        c.hit({id: d.name, kind: 'slice', box: [px - 8, py - 8, 16, 16], contains(x, y) {
          const dx = x - cx, dy = y - cy, dist = Math.hypot(dx, dy);
          let ang = Math.atan2(dy, dx); if (ang < -Math.PI / 2) ang += Math.PI * 2;
          return dist <= R + 12 && ang >= start && ang < end;
        }});
        a = end;
      });
      ctx.fillStyle = '#1f2329'; ctx.textAlign = 'left';
      ctx.fillText(selected ? 'Selected: ' + selected.name + ' (Revenue ' + money(selected.revenue) + ')' : 'No region selected', 640, 140);
      if (selected) button(c, 'key', 640, 160, 180, 34, selected.key ? 'Remove Key Region' : 'Set as Key Region', selected.key ? GRAY : BLUE);
    }
    draw();
  }

  // Alert rules panel: one rule per row, with toggle switch and − / + buttons drawn on the canvas
  function alertPanel(canvas, data) {
    const c = setup(canvas, (h) => {
      const [kind, id] = h.id.split(':');
      const rule = data.find(d => String(d.id) === id);
      if (kind === 'switch') post('/alerts/' + id, {enabled: rule.enabled ? 0 : 1});
      else post('/alerts/' + id, {delta: kind === 'plus' ? 1 : -1});
    });
    const {ctx} = c;
    ctx.font = FONT; ctx.textBaseline = 'middle';
    ctx.fillStyle = GRAY; ctx.textAlign = 'left';
    ['Rule', 'Threshold', 'Adjust', 'Status'].forEach((t, i) => ctx.fillText(t, [30, 300, 460, 640][i], 24));
    data.forEach((d, i) => {
      const y = 70 + i * 56;
      ctx.strokeStyle = '#eef0f2'; ctx.beginPath(); ctx.moveTo(20, y + 26); ctx.lineTo(canvas.width - 20, y + 26); ctx.stroke();
      ctx.fillStyle = '#1f2329'; ctx.textAlign = 'left'; ctx.fillText(d.name, 30, y);
      ctx.fillText(String(d.threshold), 300, y);
      button(c, 'minus:' + d.id, 460, y - 14, 36, 28, '−', GRAY);
      button(c, 'plus:' + d.id, 506, y - 14, 36, 28, '+', BLUE);
      ctx.fillStyle = d.enabled ? GREEN : '#c9cdd4';
      ctx.beginPath(); ctx.roundRect(640, y - 13, 52, 26, 13); ctx.fill();
      ctx.fillStyle = '#fff'; ctx.beginPath(); ctx.arc(d.enabled ? 679 : 653, y, 10, 0, Math.PI * 2); ctx.fill();
      ctx.fillStyle = d.enabled ? GREEN : GRAY; ctx.textAlign = 'left'; ctx.fillText(d.enabled ? 'Enabled' : 'Disabled', 704, y);
      c.hit({id: 'switch:' + d.id, kind: 'switch', x: 640, y: y - 13, w: 52, h: 26});
    });
  }

  window.Charts = {monthlyBars, dailyLine, regionPie, alertPanel};
})();
