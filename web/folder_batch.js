import { app } from '../../scripts/app.js';
import { api } from '../../scripts/api.js';

const NODE_TYPE = 'LLFolderImageQueue';
const MANIFEST = '/ll-nodes/folder-images/manifest';
const BATCHES = '/ll-nodes/folder-images/batches';
const SORTS = {
  name_asc: '文件名：升序', name_desc: '文件名：降序',
  modified_asc: '修改时间：旧 → 新', modified_desc: '修改时间：新 → 旧',
};
let activeBatch;

async function post(route, body) {
  const response = await api.fetchApi(route, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  });
  if (response.status === 404) throw new Error('目录接口未加载，请更新节点库并重启 ComfyUI。');
  const data = await response.json();
  if (!response.ok) throw new Error(data.error || '读取目录失败');
  return data;
}

function readManifest(folders, sort_order) {
  if (typeof folders !== 'string' || !folders.trim()) {
    throw new Error('请先在节点内填写文件夹，每行一个。');
  }
  return post(MANIFEST, { folders, sort_order });
}

async function queueContext(node) {
  // Take a workflow snapshot once, so edits during submission cannot change the batch.
  const graph = app.rootGraph ?? app.graph;
  if (node.graph !== graph) throw new Error('请将文件夹图片队列节点放在主工作流画布。');
  const snapshot = await app.graphToPrompt(graph);
  const targets = Object.entries(snapshot.output).filter(([, target]) => target.class_type === NODE_TYPE);
  const id = String(node.id);
  if (targets.length !== 1 || targets[0][0] !== id) {
    throw new Error('批量工作流请只启用一个文件夹图片队列节点，并连接到后续处理和输出节点。');
  }
  return { snapshot, id, target: targets[0][1] };
}

export function keepDependencies(prompt, targets) {
  const result = Object.create(null);
  const remaining = [...targets];
  const seen = new Set();
  while (remaining.length) {
    const id = remaining.pop();
    if (seen.has(id) || !Object.hasOwn(prompt, id)) continue;
    seen.add(id);
    result[id] = prompt[id];
    for (const input of Object.values(prompt[id].inputs)) {
      if (Array.isArray(input) && input.length === 2 && typeof input[0] === 'string' && Number.isInteger(input[1])) {
        remaining.push(input[0]);
      }
    }
  }
  return result;
}

export async function enqueueFolderImages(node, {
  status, stopped, targets, action = 'start', sort = 'name_asc', preview, context,
}) {
  const { snapshot, id, target } = context ?? await queueContext(node);
  const plan = await post(BATCHES, { action, loader: id, prompt: snapshot.output,
    targets, sort_order: sort, preview_key: preview });
  let queued = 0;
  const outcome = { total: plan.total, complete: plan.complete, pending: plan.pending, count: plan.jobs.length };
  status(`待补 ${plan.jobs.length} 张｜已完成 ${plan.complete}｜队列中 ${plan.pending}`);
  try {
    for (const job of plan.jobs) {
      if (stopped()) return { ...outcome, queued, stopped: true };
      const [, name, ordinal] = job.item;
      try {
        const output = keepDependencies(snapshot.output, job.targets);
        output[id] = { ...target, inputs: { ...target.inputs, queue_item: JSON.stringify(job.item) } };
        const result = await api.queuePrompt(0, {
          workflow: snapshot.workflow,
          output,
        }, { partialExecutionTargets: job.targets });
        if (!result?.prompt_id) throw new Error('服务端未返回任务编号。');
        queued++;
        status(`已入队 ${queued} / ${plan.jobs.length}｜第 ${ordinal} 张 ${name}`);
        if (Object.keys(result.node_errors ?? {}).length) {
          throw new Error('部分输出节点校验失败，请检查工作流中的报错节点。');
        }
      } catch (error) {
        throw new Error(`已确认入队 ${queued} / ${plan.jobs.length} 张，在「${name}」处停止：${error?.message || error}。请查看队列后使用续跑。`);
      }
    }
    return { ...outcome, queued, stopped: false };
  } finally {
    await post(BATCHES, { action: 'release', scope: plan.scope, lease: plan.lease }).catch(() => {});
  }
}

const el = (tag, content) => {
  const element = document.createElement(tag);
  if (content != null) element.textContent = content;
  return element;
};

function openBatchOptions(node, context, sort, submit) {
  const dialog = el('dialog');
  dialog.setAttribute('aria-label', '批量排队设置');
  dialog.style.cssText = 'position:fixed;inset:0;margin:auto;box-sizing:border-box;width:min(580px,92vw);max-height:90vh;overflow:auto;padding:16px;color:var(--input-text,#eee);background:var(--comfy-menu-bg,#252525);border:1px solid #777;border-radius:8px;font:14px sans-serif';
  const makeButton = (name, fn) => {
    const result = el('button', name);
    result.type = 'button';
    result.style.cssText = 'padding:5px 8px;color:inherit;background:var(--comfy-input-bg,#333);border:1px solid #777;border-radius:4px';
    result.addEventListener('click', fn);
    return result;
  };
  const select = el('select');
  select.setAttribute('aria-label', '文件夹内排序');
  select.style.cssText = 'color:inherit;background:var(--comfy-input-bg,#333);padding:4px';
  for (const [code, label] of Object.entries(SORTS)) {
    const option = el('option', label);
    option.value = code;
    select.append(option);
  }
  select.value = SORTS[sort] ? sort : 'name_asc';
  const outputList = el('div');
  outputList.style.cssText = 'max-height:135px;overflow:auto;display:grid;gap:3px;padding:4px 0';
  const info = el('div', '读取排序预览…');
  info.setAttribute('role', 'status');
  const files = el('ol');
  files.setAttribute('aria-label', '新批次图片顺序');
  files.style.cssText = 'max-height:min(32vh,240px);height:180px;overflow:auto;margin:6px 0;padding-left:30px;overflow-wrap:anywhere';
  const footer = el('div');
  footer.style.cssText = 'display:flex;gap:6px;justify-content:flex-end;flex-wrap:wrap;margin-top:8px';
  const selections = [];
  let manifest;
  let sequence = 0;
  let open = true;
  function chosen() { return selections.filter(item => item.checked).map(item => item.value); }
  function finish(action) {
    const targets = chosen();
    if (!targets.length || (action === 'start' && !manifest)) return;
    dialog.close();
    submit({ action, targets, sort: select.value, preview: manifest?.preview_key, context });
  }
  const start = makeButton('开始新批次', () => finish('start'));
  const resume = makeButton('按旧清单续跑', () => finish('resume'));
  footer.append(makeButton('取消', () => dialog.close()), resume, start);
  function buttons() {
    start.disabled = !manifest || !chosen().length;
    resume.disabled = !chosen().length;
  }
  async function showManifest() {
    const token = ++sequence;
    manifest = undefined;
    buttons();
    info.textContent = '读取新批次顺序…';
    files.replaceChildren();
    try {
      const result = await readManifest(context.target.inputs.folders, select.value);
      if (!open || token !== sequence) return;
      manifest = result;
      info.textContent = `共 ${result.total} 张 · 文件夹按填写顺序`;
      files.replaceChildren(...result.groups.flatMap((names, i) => names.map(name => el('li', `目录 ${i + 1} · ${name}`))));
    } catch (error) {
      if (open && token === sequence) info.textContent = error?.message || String(error);
    } finally {
      if (open && token === sequence) buttons();
    }
  }
  select.addEventListener('change', showManifest);
  const heading = el('h3', '批量排队设置');
  heading.style.margin = '0 0 10px';
  dialog.append(heading, el('div', '执行这些输出节点'), outputList, select, info, files, footer);
  for (const event of ['pointerdown', 'mousedown', 'dblclick', 'keydown']) {
    dialog.addEventListener(event, e => e.stopPropagation());
  }
  dialog.addEventListener('close', () => { open = false; dialog.remove(); }, { once: true });
  document.body.append(dialog);
  dialog.showModal();
  buttons();
  outputList.append(el('span', '正在识别相连的输出节点…'));
  post(BATCHES, { action: 'outputs', loader: context.id, prompt: context.snapshot.output })
    .then(({ outputs }) => {
      if (!open) return;
      outputList.replaceChildren();
      if (!outputs.length) outputList.append(el('span', '未找到相连的保存或预览节点。'));
      const saved = new Set(Array.isArray(node.properties?.ll_batch_output_ids) ? node.properties.ll_batch_output_ids : []);
      const useSaved = outputs.some(entry => saved.has(entry.id));
      for (const entry of outputs) {
        const label = el('label');
        const box = el('input');
        box.type = 'checkbox';
        box.value = entry.id;
        box.checked = !useSaved || saved.has(entry.id);
        box.addEventListener('change', buttons);
        const title = node.graph?.getNodeById?.(Number(entry.id))?.title || entry.type;
        label.append(box, document.createTextNode(` #${entry.id} · ${title}`));
        outputList.append(label);
        selections.push(box);
      }
      buttons();
    })
    .catch(error => { if (open) outputList.textContent = error?.message || String(error); });
  showManifest();
  return dialog;
}

export function enhanceFolderBatch(node) {
  if (node.comfyClass !== NODE_TYPE || node.__llFolderBatch || !node.addDOMWidget) return;
  const folders = node.widgets?.find(widget => widget.name === 'folders');
  const sortOrder = node.widgets?.find(widget => widget.name === 'sort_order');
  if (!folders) return;
  const root = document.createElement('div');
  root.style.cssText = 'display:flex;flex-direction:column;gap:4px;padding:3px 8px;box-sizing:border-box;width:100%;min-width:0;font:12px sans-serif;color:var(--input-text,#ddd)';
  const row = document.createElement('div');
  row.style.cssText = 'display:flex;gap:4px;min-width:0;width:100%';
  const label = document.createElement('div');
  label.setAttribute('role', 'status');
  label.style.cssText = 'overflow:hidden;text-overflow:ellipsis;white-space:nowrap;line-height:16px';
  const status = value => { label.textContent = label.title = value; };
  const button = text => {
    const element = document.createElement('button');
    element.type = 'button';
    element.textContent = text;
    element.style.cssText = 'flex:1 1 auto;min-width:0;height:25px;padding:0 4px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;background:var(--comfy-input-bg,#333);color:inherit;border:1px solid #666;border-radius:4px;cursor:pointer';
    row.append(element);
    return element;
  };
  const add = button('＋文件夹');
  const inspect = button('检查顺序');
  const run = button('整批排队');
  root.append(row, label);
  for (const event of ['pointerdown', 'mousedown', 'dblclick', 'keydown']) {
    root.addEventListener(event, e => e.stopPropagation());
  }
  status('每行一个目录；从上到下逐张运行');
  const panel = node.addDOMWidget('ll_folder_queue_panel', 'll_folder_queue', root, {
    serialize: false, margin: 0, hideOnZoom: true, getMinHeight: () => 52, getMaxHeight: () => 52,
  });
  panel.serialize = false;
  panel.computeSize = width => [width ?? node.size?.[0] ?? 320, 52];
  node.__llFolderBatch = true;
  const [width, height] = node.size ?? [320, 0];
  if (node.computeSize) node.setSize?.([Math.max(width, 300), Math.max(height, node.computeSize()[1])]);

  add.addEventListener('click', () => {
    const value = globalThis.prompt('填写 ComfyUI 所在电脑的目录；相对路径从 input 起算。', '');
    if (!value?.trim() || /[\r\n]/.test(value)) return;
    const previous = String(folders.value ?? '').trimEnd();
    const next = previous ? previous + '\n' + value.trim() : value.trim();
    if (typeof folders.setValue === 'function') {
      folders.setValue(next, { node, canvas: app.canvas });
    } else {
      node.graph?.beforeChange?.();
      folders.value = next;
      folders.callback?.(next, app.canvas, node);
      node.graph?.afterChange?.();
    }
    node.setDirtyCanvas?.(true, true);
    status('已添加目录，可继续添加或排队');
  });

  async function submit(options) {
    if (activeBatch) { status('另一个文件夹队列正在提交'); return; }
    const batch = { node, stop: false };
    activeBatch = batch;
    add.disabled = inspect.disabled = true;
    run.textContent = '停止入队';
    node.properties ??= {};
    node.properties.ll_batch_output_ids = [...options.targets];
    if (sortOrder && options.action === 'start') {
      sortOrder.value = options.sort;
      sortOrder.callback?.(options.sort, app.canvas, node);
    }
    try {
      const result = await enqueueFolderImages(node, { ...options, status, stopped: () => batch.stop });
      status(result.stopped
        ? `已停止提交：${result.queued} / ${result.count} 张；已入队任务继续执行`
        : `本次入队 ${result.queued} 张｜已完成 ${result.complete}｜原队列中 ${result.pending}`);
    } catch (error) {
      status(error?.message || String(error));
    } finally {
      activeBatch = undefined;
      add.disabled = inspect.disabled = run.disabled = false;
      run.textContent = '整批排队';
    }
  }

  let opening = false;
  let dialog;
  let disposed = false;
  async function openOptions() {
    if (opening || dialog?.open || disposed) return;
    if (activeBatch) { status('另一个文件夹队列正在提交'); return; }
    opening = true;
    try {
      const context = await queueContext(node);
      if (!disposed) dialog = openBatchOptions(node, context, sortOrder?.value ?? 'name_asc', submit);
    } catch (error) {
      status(error?.message || String(error));
    } finally {
      opening = false;
    }
  }
  inspect.addEventListener('click', openOptions);
  run.addEventListener('click', () => {
    if (activeBatch?.node === node) {
      activeBatch.stop = true;
      run.disabled = true;
      status('正在停止提交，已入队任务仍会执行');
      return;
    }
    openOptions();
  });
  const previous = node.onRemoved;
  node.onRemoved = function (...args) {
    disposed = true;
    if (dialog?.open) dialog.close();
    if (activeBatch?.node === node) activeBatch.stop = true;
    return previous?.apply(this, args);
  };
}

app.registerExtension({ name: 'LL.FolderImageQueue', nodeCreated: enhanceFolderBatch,
  loadedGraphNode: enhanceFolderBatch });
