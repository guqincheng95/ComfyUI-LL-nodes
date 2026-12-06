import assert from 'node:assert/strict';
import fs from 'node:fs/promises';

const graph = {};
const node = { id: 7, graph };
const snapshot = {
  workflow: { nodes: [{ id: 7, widgets_values: ['B\nA', ''] }] },
  output: {
    7: { class_type: 'LLFolderImageQueue', inputs: { folders: 'B\nA', queue_item: '' } },
    8: { class_type: 'SaveImage', inputs: { images: ['7', 0] } },
    9: { class_type: 'PreviewImage', inputs: { images: ['7', 0] } },
    10: { class_type: 'Other', inputs: {} },
  },
};
const calls = [];
let stopAfter = Infinity, failAt = Infinity, snapshots = 0, releases = 0, action;
const runId = '1'.repeat(32);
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
    assert.equal(path, '/ll-nodes/folder-images/batches');
    const body = JSON.parse(options.body);
    if (body.action === 'release') {
      releases++;
      return { ok: true, json: async () => ({ ok: true }) };
    }
    assert.equal(body.loader, '7');
    assert.deepEqual(body.targets, ['8']);
    assert.equal(body.preview_key, 'preview');
    action = body.action;
    const jobs = action === 'resume' ? [[1, 'a.webp', 3]] :
      [[0, '1.png', 1], [0, '10.png', 2], [1, 'a.webp', 3]];
    return { ok: true, json: async () => ({
      scope: 'scope', lease: 'lease', jobs: jobs.map(item => ({ item: [...item, runId], targets: ['8'] })),
      total: 3, complete: action === 'resume' ? 1 : 0, pending: action === 'resume' ? 1 : 0,
    }) };
  },
  queuePrompt: async (priority, data, options) => {
    assert.equal(priority, 0);
    assert.equal(data.workflow, snapshot.workflow);
    assert.deepEqual(Object.keys(data.output), ['7', '8']);
    assert.deepEqual(options.partialExecutionTargets, ['8']);
    if (calls.length === failAt) throw new Error('工作流验证失败');
    calls.push(JSON.parse(data.output['7'].inputs.queue_item));
    return { prompt_id: String(calls.length) };
  },
};
globalThis.__llFolderQueueTest = { app, api };
const source = (await fs.readFile(new URL('../web/folder_batch.js', import.meta.url), 'utf8'))
  .replace(/import \{ app \}[^\n]+\nimport \{ api \}[^\n]+/, 'const { app, api } = globalThis.__llFolderQueueTest;');
const { enqueueFolderImages } = await import('data:text/javascript;base64,' + Buffer.from(source).toString('base64'));
const run = (action = 'start') => enqueueFolderImages(node, { targets: ['8'], preview: 'preview', action,
  status() {}, stopped: () => calls.length >= stopAfter });

assert.equal((await run()).queued, 3);
assert.deepEqual(calls, [[0, '1.png', 1, runId], [0, '10.png', 2, runId], [1, 'a.webp', 3, runId]]);
assert.equal(snapshots, 1);
assert.equal(snapshot.output[7].inputs.queue_item, '');
calls.length = 0;
assert.deepEqual(await run('resume'), { queued: 1, count: 1, total: 3, complete: 1, pending: 1, stopped: false });
assert.deepEqual(calls, [[1, 'a.webp', 3, runId]]);
calls.length = 0;
stopAfter = 2;
assert.equal((await run()).stopped, true);
assert.equal(calls.length, 2);
stopAfter = Infinity;
calls.length = 0;
failAt = 1;
await assert.rejects(run(), /已确认入队 1 \/ 3 张.*10.png.*工作流验证失败/);
assert.equal(calls.length, 1);
await assert.rejects(enqueueFolderImages({ ...node, graph: {} }, { status() {}, stopped: () => false }), /主工作流/);
assert.equal(releases, 4);
console.log('PASS: selected output closure, native partial targets, frozen indices, resume, stop and failed submission.');
