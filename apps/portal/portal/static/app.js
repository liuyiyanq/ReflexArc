// In-page confirmation modal (avoids window.confirm, since native dialogs block automation runners) and modals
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
})();
