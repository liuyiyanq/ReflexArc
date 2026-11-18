// 页面内确认框（不用 window.confirm，原生对话框会卡住自动化执行器）、弹窗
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
})();
