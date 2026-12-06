import { app } from '../../scripts/app.js';
import { api } from '../../scripts/api.js';

const NODE_TYPE = 'LLFolderImageQueue';
const MANIFEST = '/ll-nodes/folder-images/manifest';
let activeBatch;

async function readManifest(folders) {
  if (typeof folders !== 'string' || !folders.trim()) {
    throw new Error('请先在节点内填写文件夹，每行一个。');
  }
  const response = await api.fetchApi(MANIFEST, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ folders }),
  });
  if (response.status === 404) throw new Error('目录接口未加载，请更新节点库并重启 ComfyUI。');
  const data = await response.json();
  if (!response.ok) throw new Error(data.error || '读取目录失败');
  return data;
}

function describe(manifest) {
  const counts = manifest.groups.map((files, i) => `#${i + 1}：${files.length} 张`);
  const first = manifest.groups.find(files => files.length)?.[0];
  return `共 ${manifest.total} 张｜${counts.join('，')}｜首张：${first}`;
}

export async function enqueueFolderImages(node, { status, stopped }) {
  // Take a workflow snapshot once, so edits during submission cannot change the batch.
  const graph = app.rootGraph ?? app.graph;
  if (node.graph !== graph) throw new Error('请将文件夹图片队列节点放在主工作流画布。');
  const snapshot = await app.graphToPrompt(graph);
  const targets = Object.entries(snapshot.output).filter(([, target]) => target.class_type === NODE_TYPE);
  const id = String(node.id);
  if (targets.length !== 1 || targets[0][0] !== id) {
    throw new Error('批量工作流请只启用一个文件夹图片队列节点，并连接到后续处理和输出节点。');
  }
  const connected = Object.values(snapshot.output).some(entry =>
    Object.values(entry.inputs ?? {}).some(input => Array.isArray(input) && String(input[0]) === id));
  if (!connected) throw new Error('请先将文件夹图片队列连接到后续处理和输出节点。');
  const target = targets[0][1];
  const manifest = await readManifest(target.inputs.folders);
  let queued = 0;
  status(`正在排队：0 / ${manifest.total}`);
  for (const [folder, files] of manifest.groups.entries()) {
    for (const name of files) {
      if (stopped()) return { queued, total: manifest.total, stopped: true };
      try {
        const result = await api.queuePrompt(0, {
          workflow: snapshot.workflow,
          output: {
            ...snapshot.output,
            [id]: { ...target, inputs: { ...target.inputs, queue_item: JSON.stringify([folder, name, queued + 1]) } },
          },
        });
        if (!result?.prompt_id) throw new Error('服务端未返回任务编号。');
        queued++;
        status(`已入队 ${queued} / ${manifest.total}｜${name}`);
        if (Object.keys(result.node_errors ?? {}).length) {
          throw new Error('部分输出节点校验失败，请检查工作流中的报错节点。');
        }
      } catch (error) {
        throw new Error(`已确认入队 ${queued} / ${manifest.total} 张，在「${name}」处停止：${error?.message || error}。请先查看 ComfyUI 队列再重试。`);
      }
    }
  }
  return { queued, total: manifest.total, stopped: false };
}

export function enhanceFolderBatch(node) {
  if (node.comfyClass !== NODE_TYPE || node.__llFolderBatch || !node.addDOMWidget) return;
  const folders = node.widgets?.find(widget => widget.name === 'folders');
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
  const inspect = button('检查目录');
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

  inspect.addEventListener('click', async () => {
    inspect.disabled = true;
    try {
      status(describe(await readManifest(folders.value)));
    } catch (error) {
      status(error?.message || String(error));
    } finally {
      inspect.disabled = false;
    }
  });

  run.addEventListener('click', async () => {
    if (activeBatch?.node === node) {
      activeBatch.stop = true;
      run.disabled = true;
      status('正在停止提交，已入队任务仍会执行');
      return;
    }
    if (activeBatch) { status('另一个文件夹队列正在提交'); return; }
    const batch = { node, stop: false };
    activeBatch = batch;
    add.disabled = inspect.disabled = true;
    run.textContent = '停止入队';
    try {
      const result = await enqueueFolderImages(node, { status, stopped: () => batch.stop });
      status(result.stopped
        ? `已停止提交：${result.queued} / ${result.total} 张；已入队任务继续执行`
        : `已入队 ${result.queued} 张，执行情况见 ComfyUI 队列`);
    } catch (error) {
      status(error?.message || String(error));
    } finally {
      activeBatch = undefined;
      add.disabled = inspect.disabled = run.disabled = false;
      run.textContent = '整批排队';
    }
  });
  const previous = node.onRemoved;
  node.onRemoved = function (...args) {
    if (activeBatch?.node === node) activeBatch.stop = true;
    return previous?.apply(this, args);
  };
}

app.registerExtension({ name: 'LL.FolderImageQueue', nodeCreated: enhanceFolderBatch,
  loadedGraphNode: enhanceFolderBatch });
