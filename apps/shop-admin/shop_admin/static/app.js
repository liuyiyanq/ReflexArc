// 带 data-confirm 的表单提交前弹出页面内的确认框（不用 window.confirm，原生对话框会卡住自动化执行器）
(() => {
  const mask = document.getElementById("confirm-modal");
  const text = document.getElementById("confirm-text");
  let pending = null;
  const close = () => { mask.hidden = true; pending = null; };
  document.addEventListener("submit", (e) => {
    const form = e.target;
    if (!form.dataset.confirm) return;
    e.preventDefault();
    pending = form;
    text.textContent = form.dataset.confirm;
    mask.hidden = false;
    document.getElementById("confirm-ok").focus();
  });
  document.getElementById("confirm-ok").addEventListener("click", () => { const f = pending; close(); f && f.submit(); });
  document.getElementById("confirm-cancel").addEventListener("click", close);
  document.addEventListener("keydown", (e) => { if (e.key === "Escape" && !mask.hidden) close(); });
})();
