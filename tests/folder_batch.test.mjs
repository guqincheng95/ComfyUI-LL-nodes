import assert from 'node:assert/strict';
import fs from 'node:fs/promises';

const graph = {};
const node = { id: 7, graph };
const snapshot = {
  workflow: { nodes: [{ id: 7, widgets_values: ['B\nA', ''] }] },
  output: {
    7: { class_type: 'LLFolderImageQueue', inputs: { folders: 'B\nA', queue_item: '' } },
    8: { class_type: 'SaveImage', inputs: { images: ['7', 0] } },
  },
};
const calls = [];
let stopAfter = Infinity;
let failAt = Infinity;
let snapshots = 0;
const app = {
  graph, graphToPrompt: async currentGraph => {
    assert.equal(currentGraph, graph);
    snapshots++;
    return snapshot;
  },
  registerExtension() {},
};
const api = {
  fetchApi: async (path, options) => {
    assert.equal(path, '/ll-nodes/folder-images/manifest');
    assert.deepEqual(JSON.parse(options.body), { folders: 'B\nA' });
    return { ok: true, json: async () => ({ groups: [['1.png', '10.png'], ['a.webp']], total: 3 }) };
  },
  queuePrompt: async (priority, data) => {
    assert.equal(priority, 0);
    assert.equal(data.workflow, snapshot.workflow);
    assert.equal(data.output['8'], snapshot.output['8']);
    if (calls.length === failAt) throw new Error('工作流验证失败');
    calls.push(JSON.parse(data.output['7'].inputs.queue_item));
    return { prompt_id: String(calls.length) };
  },
};
globalThis.__llFolderQueueTest = { app, api };
const source = (await fs.readFile(new URL('../web/folder_batch.js', import.meta.url), 'utf8'))
  .replace(/import \{ app \}[^\n]+\nimport \{ api \}[^\n]+/, 'const { app, api } = globalThis.__llFolderQueueTest;');
const { enqueueFolderImages } = await import('data:text/javascript;base64,' + Buffer.from(source).toString('base64'));
const run = () => enqueueFolderImages(node, { status() {}, stopped: () => calls.length >= stopAfter });

assert.deepEqual(await run(), { queued: 3, total: 3, stopped: false });
assert.deepEqual(calls, [[0, '1.png', 1], [0, '10.png', 2], [1, 'a.webp', 3]]);
assert.equal(snapshots, 1);
assert.equal(snapshot.output[7].inputs.queue_item, '');
calls.length = 0;
stopAfter = 2;
assert.deepEqual(await run(), { queued: 2, total: 3, stopped: true });
assert.equal(calls.length, 2);
stopAfter = Infinity;
calls.length = 0;
failAt = 1;
await assert.rejects(run(), /已确认入队 1 \/ 3 张.*10.png.*工作流验证失败/);
assert.equal(calls.length, 1);
await assert.rejects(enqueueFolderImages({ ...node, graph: {} }, { status() {}, stopped: () => false }), /主工作流/);
delete snapshot.output[8];
await assert.rejects(run(), /连接到后续处理/);
console.log('PASS: folder/file order, one prompt per image, snapshot isolation, stop and submission errors.');
