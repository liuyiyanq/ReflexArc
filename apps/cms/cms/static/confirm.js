// Show an in-page confirmation modal before submitting forms with data-confirm
(() => {
  const mask = document.getElementById('confirm-modal'), text = document.getElementById('confirm-text');
  let pending = null;
  document.addEventListener('submit', (e) => {
    if (!e.target.dataset.confirm) return;
    e.preventDefault(); pending = e.target; text.textContent = pending.dataset.confirm; mask.hidden = false;
  });
  document.getElementById('confirm-ok').addEventListener('click', () => { mask.hidden = true; pending && pending.submit(); });
  document.getElementById('confirm-cancel').addEventListener('click', () => { mask.hidden = true; pending = null; });
})();
