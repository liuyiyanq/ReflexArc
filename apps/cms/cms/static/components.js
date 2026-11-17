// 封闭 Shadow DOM 组件：控件在 closed shadow root 里，外部脚本和 DOM 类执行器都碰不到，
// 只能看截图按坐标操作。组件把当前值写进表单里的隐藏字段，随“保存文章”一起提交。
// window.__hitPoint(id) 返回组件内某个控件的页面坐标，供标准答案脚本点击。
(() => {
  const hitEls = new Map();
  window.__hitPoint = (id) => {
    const el = hitEls.get(id);
    if (!el || !el.isConnected) return null;
    const r = el.getBoundingClientRect();
    return {x: r.left + r.width / 2, y: r.top + r.height / 2};
  };
  const CSS = `
    :host { display: inline-block; font: 14px -apple-system, "PingFang SC", "Microsoft YaHei", sans-serif; }
    .chip { display: inline-flex; align-items: center; gap: 4px; background: #e8f3ff; color: #1664ff; border-radius: 3px; padding: 2px 8px; margin-right: 6px; }
    .chip span.x { cursor: pointer; color: #86909c; padding: 0 2px; }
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

  // 标签：每个标签带 × 删除；输入框加“添加”按钮
  customElements.define('cms-tags', class extends Base {
    render() {
      const tags = this.value ? this.value.split(',') : [];
      this.shell(tags.map((t, i) => `<span class="chip">${t}<span class="x" data-i="${i}" title="删除标签 ${t}">×</span></span>`).join('')
        + `<input placeholder="新标签"> <button type="button">添加标签</button>`);
      this.root.querySelectorAll('.x').forEach((x) => {
        this.reg('remove:' + tags[x.dataset.i], x);
        x.addEventListener('click', () => { tags.splice(Number(x.dataset.i), 1); this.value = tags.join(','); this.render(); });
      });
      const input = this.reg('input', this.root.querySelector('input'));
      const add = () => {
        const t = input.value.trim().replace(/,|，/g, '');
        if (t && !tags.includes(t)) tags.push(t);
        this.value = tags.join(','); this.render();
      };
      this.reg('add', this.root.querySelector('button')).addEventListener('click', add);
      input.addEventListener('keydown', (e) => { if (e.key === 'Enter') { e.preventDefault(); add(); } });
    }
  });

  // 开关：点击在 on / off 两个值之间切换
  customElements.define('cms-switch', class extends Base {
    render() {
      const on = this.value === this.getAttribute('on');
      this.shell(`<span class="switch"><span class="track ${on ? 'on' : ''}"><span class="knob"></span></span>
        <span>${on ? this.getAttribute('text-on') : this.getAttribute('text-off')}</span></span>`);
      this.reg('switch', this.root.querySelector('.track')).addEventListener('click', () => {
        this.value = on ? this.getAttribute('off') : this.getAttribute('on'); this.render();
      });
    }
  });

  // 下拉：点击当前值展开选项列表，点击选项选中
  customElements.define('cms-select', class extends Base {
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
