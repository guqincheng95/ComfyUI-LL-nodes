import { app } from '../../scripts/app.js';
import { api } from '../../scripts/api.js';

const TYPE = 'LLSaveImageNamed';
const ROUTE = '/ll-nodes/named-save/directories';

const el = (tag, value) => {
  const element = document.createElement(tag);
  if (value != null) element.textContent = value;
  return element;
};

const button = (label, fn) => {
  const element = el('button', label);
  element.type = 'button';
  element.style.cssText = 'padding:4px 8px;color:inherit;background:var(--comfy-input-bg,#333);border:1px solid #777;border-radius:4px;cursor:pointer';
  if (fn) element.addEventListener('click', fn);
  return element;
};

function unpack(value) {
  const split = String(value ?? '').indexOf(':');
  return split < 0 ? ['output', ''] : [value.slice(0, split), value.slice(split + 1)];
}

export function chooseSaveDirectory(initial, commit) {
  const dialog = el('dialog');
  dialog.setAttribute('aria-label', '选择保存目录');
  dialog.style.cssText = 'position:fixed;inset:0;margin:auto;box-sizing:border-box;width:min(530px,92vw);max-height:88vh;overflow:auto;padding:16px;color:var(--input-text,#eee);background:var(--comfy-menu-bg,#252525);border:1px solid #777;border-radius:8px;font:14px sans-serif';
  const title = el('h3', '选择保存目录');
  title.style.margin = '0 0 12px';
  const bar = el('div');
  bar.style.cssText = 'display:flex;gap:8px;align-items:center';
  const roots = el('select');
  roots.setAttribute('aria-label', '输出位置');
  roots.style.cssText = 'flex:1;min-width:0;color:inherit;background:var(--comfy-input-bg,#333);padding:4px';
  const status = el('div');
  status.setAttribute('role', 'status');
  status.style.cssText = 'overflow-wrap:anywhere;margin:10px 0';
  const list = el('div');
  list.style.cssText = 'height:min(35vh,260px);overflow:auto;display:flex;flex-direction:column;gap:4px;padding:4px 0';
  const create = el('form');
  create.style.cssText = 'display:flex;gap:8px;margin:10px 0';
  const name = el('input');
  name.placeholder = '新文件夹名称';
  name.setAttribute('aria-label', '新文件夹名称');
  name.maxLength = 120;
  name.style.cssText = 'min-width:0;flex:1;background:var(--comfy-input-bg,#333);color:inherit;border:1px solid #777;padding:4px';
  const newFolder = button('新建文件夹');
  newFolder.type = 'submit';
  create.append(name, newFolder);
  const footer = el('div');
  footer.style.cssText = 'display:flex;justify-content:flex-end;gap:8px';
  const confirm = button('使用此目录', () => {
    if (!current || pending) return;
    commit(`${current.root}:${current.path}`, current.roots.find(root => root.id === current.root)?.label);
    dialog.close();
  });
  const back = button('上一级', () => {
    if (current?.path) load(current.root, current.path.split('/').slice(0, -1).join('/'));
  });
  const reset = button('打开 output', () => load('output', ''));
  bar.append(roots, back, reset);
  footer.append(button('取消', () => dialog.close()), confirm);
  dialog.append(title, bar, status, list, create, footer);
  for (const type of ['pointerdown', 'mousedown', 'keydown', 'dblclick']) {
    dialog.addEventListener(type, event => event.stopPropagation());
  }
  let current;
  let pending;
  const updateControls = () => {
    confirm.disabled = !current || Boolean(pending);
    back.disabled = !current?.path || Boolean(pending);
    roots.disabled = Boolean(pending) || !current;
    name.disabled = newFolder.disabled = !current || Boolean(pending);
    for (const entry of list.querySelectorAll('button')) entry.disabled = Boolean(pending);
  };
  async function load(root, path, newName) {
    pending?.abort();
    const request = new AbortController();
    pending = request;
    updateControls();
    status.textContent = '正在读取目录…';
    try {
      const query = new URLSearchParams({ root, path });
      const route = newName == null ? `${ROUTE}?${query}` : ROUTE;
      const response = await api.fetchApi(route, {
        signal: request.signal,
        ...(newName == null ? {} : {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ root, path, name: newName }),
        }),
      });
      if (response.status === 404) throw new Error('目录接口未加载，请更新节点库并重启 ComfyUI。');
      const data = await response.json();
      if (request.signal.aborted) return;
      if (!response.ok) throw new Error(data.error || '读取目录失败');
      current = data;
      roots.replaceChildren(...data.roots.map(location => {
        const option = el('option', location.label);
        option.value = location.id;
        return option;
      }));
      roots.value = data.root;
      list.replaceChildren(...data.directories.map(folder => {
        const item = button(folder, () => load(data.root, data.path ? `${data.path}/${folder}` : folder));
        item.style.textAlign = 'left';
        return item;
      }));
      if (!data.directories.length) list.append(el('span', '这里没有子目录'));
      status.textContent = (data.roots.find(item => item.id === data.root)?.label || data.root)
        + (data.path ? ` / ${data.path}` : '');
      if (newName != null) name.value = '';
    } catch (error) {
      if (!request.signal.aborted) {
        status.textContent = error?.message || String(error);
        if (current) roots.value = current.root;
      }
    } finally {
      if (pending === request) {
        pending = undefined;
        updateControls();
      }
    }
  }
  roots.addEventListener('change', () => load(roots.value, ''));
  create.addEventListener('submit', event => {
    event.preventDefault();
    if (current && !pending && name.value.trim()) load(current.root, current.path, name.value.trim());
  });
  dialog.addEventListener('close', () => { pending?.abort(); dialog.remove(); }, { once: true });
  document.body.append(dialog);
  dialog.showModal();
  load(...unpack(initial));
  return dialog;
}

export function enhanceNamedSave(node) {
  if (node.comfyClass !== TYPE || node.__llNamedSave || !node.addDOMWidget) return;
  const original = node.widgets?.find(widget => widget.name === 'directory');
  if (!original) return;
  const index = node.widgets.indexOf(original);
  const panel = el('div');
  panel.style.cssText = 'box-sizing:border-box;width:100%;height:30px;display:flex;align-items:center;gap:6px;padding:1px 8px;color:var(--input-text,#ddd);font:12px sans-serif';
  const text = el('span');
  text.style.cssText = 'flex:1;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap';
  let value = original.value || 'output:';
  let externalLabel;
  let dialog;
  const refresh = () => {
    const [root, path] = unpack(value);
    const label = root === 'output' ? 'output' : externalLabel || '自选位置';
    text.textContent = text.title = path ? `${label}/${path}` : label;
  };
  const setValue = next => {
    if (next !== value) externalLabel = undefined;
    value = typeof next === 'string' ? next : 'output:';
    refresh();
  };
  const pick = button('选择目录', () => {
    if (dialog?.open) return;
    dialog = chooseSaveDirectory(value, (next, label) => {
      if (next !== value) {
        node.graph?.beforeChange?.();
        widget.value = next;
        widget.callback?.(next, app.canvas, node);
        node.graph?.afterChange?.();
        node.setDirtyCanvas?.(true, true);
      }
      externalLabel = label;
      refresh();
    });
  });
  panel.append(text, pick);
  for (const type of ['pointerdown', 'mousedown', 'dblclick', 'keydown']) {
    panel.addEventListener(type, event => event.stopPropagation());
  }
  node.widgets.splice(index, 1);
  const widget = node.addDOMWidget('directory', 'll_named_save_directory', panel, {
    ...original.options, serialize: true, margin: 0, hideOnZoom: true,
    getValue: () => value, setValue, onDraw: refresh,
    getMinHeight: () => 30, getMaxHeight: () => 30,
  });
  widget.callback = original.callback;
  widget.computeSize = width => [width ?? node.size?.[0] ?? 300, widget.hidden ? -4 : 30];
  widget.serializeValue = () => value;
  node.widgets.splice(node.widgets.indexOf(widget), 1);
  node.widgets.splice(index, 0, widget);
  const removed = node.onRemoved;
  node.onRemoved = function (...args) {
    if (dialog?.open) dialog.close();
    return removed?.apply(this, args);
  };
  node.__llNamedSave = true;
  refresh();
  if (node.size && node.computeSize && node.setSize) {
    node.setSize([node.size[0], Math.max(node.size[1], node.computeSize()[1])]);
  }
  node.setDirtyCanvas?.(true, true);
}

app.registerExtension({ name: 'LL.NamedSaveImage', nodeCreated: enhanceNamedSave, loadedGraphNode: enhanceNamedSave });
