// Closed Shadow DOM components: controls live inside a closed shadow root unreachable by external scripts or DOM executors,
// requiring visual coordinate interaction. Components sync their values into hidden form inputs submitted with "Save Settings".
// window.__hitPoint(id) returns page coordinates for a control inside a component for golden scripts.
(() => {
  const hitEls = new Map();
  window.__hitPoint = (id) => {
    const el = hitEls.get(id);
    if (!el || !el.isConnected) return null;
    const r = el.getBoundingClientRect();
    return {x: r.left + r.width / 2, y: r.top + r.height / 2};
  };
  const CSS = `
    :host { display: inline-block; font: 14px -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif; }
    input { padding: 4px 6px; border: 1px solid #d0d3d6; border-radius: 4px; width: 110px; font: inherit; }
    button { padding: 4px 10px; border: 1px solid #d0d3d6; background: #fff; border-radius: 4px; cursor: pointer; font: inherit; }
    .switch { display: inline-flex; align-items: center; gap: 8px; cursor: pointer; }
    .track { width: 44px; height: 22px; border-radius: 11px; background: #c9cdd4; position: relative; }
    .track.on { background: #34c724; }
    .knob { width: 18px; height: 18px; border-radius: 9px; background: #fff; position: absolute; top: 2px; left: 2px; }
    .track.on .knob { left: 24px; }
    .select { position: relative; }
    .current { border: 1px solid #d0d3d6; border-radius: 4px; padding: 4px 28px 4px 10px; cursor: pointer; min-width: 110px; background: #fff; }
    .current::after { content: "▾"; position: absolute; right: 10px; color: #86909c; }
    .menu { position: absolute; top: 32px; left: 0; background: #fff; border: 1px solid #d0d3d6; border-radius: 4px; z-index: 10; min-width: 140px; box-shadow: 0 4px 12px rgba(0,0,0,.12); }
    .menu div { padding: 6px 12px; cursor: pointer; }
    .menu div:hover { background: #f2f3f5; }
  `;

  class Base extends HTMLElement {
    connectedCallback() {
      this.root = this.attachShadow({mode: 'closed'});
      this.hidden_ = document.createElement('input');
      this.hidden_.type = 'hidden';
      this.hidden_.name = this.getAttribute('name');
      this.appendChild(this.hidden_);
      this.value = this.getAttribute('value') || '';
      this.render();
    }
    set value(v) { this._v = v; if (this.hidden_) this.hidden_.value = v; }
    get value() { return this._v; }
    reg(id, el) { hitEls.set(this.getAttribute('name') + ':' + id, el); return el; }
    shell(html) { this.root.innerHTML = `<style>${CSS}</style>${html}`; }
  }

  // Toggle switch: toggles between "on" and "off" on click.
  customElements.define('shop-switch', class extends Base {
    render() {
      const on = this.value === 'on';
      this.shell(`<span class="switch"><span class="track ${on ? 'on' : ''}"><span class="knob"></span></span>
        <span>${on ? 'On' : 'Off'}</span></span>`);
      this.reg('switch', this.root.querySelector('.track')).addEventListener('click', () => {
        this.value = on ? 'off' : 'on'; this.render();
      });
    }
  });

  // Dropdown select: clicking the current value opens the option list; clicking an option selects it.
  customElements.define('shop-select', class extends Base {
    render(open = false) {
      const opts = this.getAttribute('options').split('|');
      this.shell(`<div class="select"><div class="current">${this.value}</div>
        ${open ? `<div class="menu">${opts.map(o => `<div data-v="${o}">${o}</div>`).join('')}</div>` : ''}</div>`);
      this.reg('open', this.root.querySelector('.current')).addEventListener('click', () => this.render(!open));
      this.root.querySelectorAll('.menu div').forEach((d) => {
        this.reg('option:' + d.dataset.v, d).addEventListener('click', () => { this.value = d.dataset.v; this.render(false); });
      });
    }
  });
})();
