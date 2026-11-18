// 页面内确认框（不用 window.confirm，原生对话框会卡住自动化执行器）、弹窗、批量勾选和处理人自动补全
(() => {
  const mask = document.getElementById("confirm-modal");
  const text = document.getElementById("confirm-text");
  let pending = null;
  const closeConfirm = () => { mask.hidden = true; pending = null; };
  document.addEventListener("submit", (e) => {
    const form = e.target;
    const msg = (e.submitter && e.submitter.dataset.confirm) || form.dataset.confirm;
    if (!msg) return;
    e.preventDefault();
    pending = {form, submitter: e.submitter};
    text.textContent = msg;
    mask.hidden = false;
    document.getElementById("confirm-ok").focus();
  });
  document.getElementById("confirm-ok").addEventListener("click", () => {
    const p = pending;
    closeConfirm();
    if (!p) return;
    if (p.submitter && p.submitter.name) {
      const h = document.createElement("input");
      h.type = "hidden"; h.name = p.submitter.name; h.value = p.submitter.value;
      p.form.appendChild(h);
    }
    p.form.submit();
  });
  document.getElementById("confirm-cancel").addEventListener("click", closeConfirm);

  // 带 data-open 的按钮打开对应弹窗，弹窗里带 data-close 的按钮关闭
  document.querySelectorAll("[data-open]").forEach((b) => b.addEventListener("click", () => {
    const m = document.getElementById(b.dataset.open);
    m.hidden = false;
    const first = m.querySelector("textarea, input:not([type=hidden])");
    first && first.focus();
  }));
  document.querySelectorAll("[data-close]").forEach((b) => b.addEventListener("click", () => {
    b.closest(".modal-mask").hidden = true;
  }));
  document.addEventListener("keydown", (e) => {
    if (e.key !== "Escape") return;
    document.querySelectorAll(".modal-mask").forEach((m) => { m.hidden = true; });
    pending = null;
  });

  // 批量勾选
  const all = document.getElementById("check-all");
  const boxes = () => document.querySelectorAll('input[name="ids"]');
  const count = () => {
    const n = [...boxes()].filter((b) => b.checked).length;
    const el = document.getElementById("bulk-count");
    if (el) el.textContent = n;
  };
  if (all) all.addEventListener("change", () => { boxes().forEach((b) => { b.checked = all.checked; }); count(); });
  boxes().forEach((b) => b.addEventListener("change", count));

  // 处理人自动补全：输入后才出现候选，必须从候选里点选
  document.querySelectorAll(".combo").forEach((combo) => {
    const agents = JSON.parse(combo.dataset.agents);
    const input = combo.querySelector("input:not([type=hidden])");
    const value = combo.querySelector(".combo-value");
    const list = combo.querySelector(".combo-list");
    const pick = (name) => { input.value = name; value.value = name; list.hidden = true; };
    input.addEventListener("input", () => {
      value.value = "";
      const q = input.value.trim();
      const hits = q ? agents.filter((a) => a.includes(q)) : [];
      list.innerHTML = "";
      hits.forEach((a) => {
        const o = document.createElement("div");
        o.className = "combo-option"; o.textContent = a;
        o.addEventListener("mousedown", (e) => { e.preventDefault(); pick(a); });
        list.appendChild(o);
      });
      if (q && !hits.length) {
        const o = document.createElement("div");
        o.className = "combo-empty"; o.textContent = "没有匹配的处理人";
        list.appendChild(o);
      }
      list.hidden = !q;
    });
    input.addEventListener("keydown", (e) => {
      if (e.key !== "Enter") return;
      const opts = list.querySelectorAll(".combo-option");
      if (!list.hidden && opts.length === 1) { e.preventDefault(); pick(opts[0].textContent); }
    });
    input.addEventListener("blur", () => { list.hidden = true; });
  });
})();
