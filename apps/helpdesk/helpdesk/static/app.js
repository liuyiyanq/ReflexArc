// In-page confirmation modal (avoids window.confirm, which blocks automated runners), dialogs, bulk selection, and assignee autocomplete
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

  // Buttons with data-open open the target modal; buttons with data-close inside a modal close it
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

  // Bulk selection
  const all = document.getElementById("check-all");
  const boxes = () => document.querySelectorAll('input[name="ids"]');
  const count = () => {
    const n = [...boxes()].filter((b) => b.checked).length;
    const el = document.getElementById("bulk-count");
    if (el) el.textContent = n;
  };
  if (all) all.addEventListener("change", () => { boxes().forEach((b) => { b.checked = all.checked; }); count(); });
  boxes().forEach((b) => b.addEventListener("change", count));

  // Assignee autocomplete: suggestions appear while typing and must be picked from the list
  document.querySelectorAll(".combo").forEach((combo) => {
    const agents = JSON.parse(combo.dataset.agents);
    const input = combo.querySelector("input:not([type=hidden])");
    const value = combo.querySelector(".combo-value");
    const list = combo.querySelector(".combo-list");
    const pick = (name) => { input.value = name; value.value = name; list.hidden = true; };
    input.addEventListener("input", () => {
      value.value = "";
      const q = input.value.trim();
      const hits = q ? agents.filter((a) => a.toLowerCase().includes(q.toLowerCase())) : [];
      list.innerHTML = "";
      hits.forEach((a) => {
        const o = document.createElement("div");
        o.className = "combo-option"; o.textContent = a;
        o.addEventListener("mousedown", (e) => { e.preventDefault(); pick(a); });
        list.appendChild(o);
      });
      if (q && !hits.length) {
        const o = document.createElement("div");
        o.className = "combo-empty"; o.textContent = "No matching agents";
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
