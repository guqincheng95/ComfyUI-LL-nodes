import assert from 'node:assert/strict';
import fs from 'node:fs/promises';

const app = { registerExtension(value) { this.extension = value; } };
globalThis.__aspectTargetTestApp = app;
const source = (await fs.readFile(new URL('../web/aspect_target.js', import.meta.url), 'utf8'))
  .replace("import { app } from '../../scripts/app.js';", 'const app=globalThis.__aspectTargetTestApp;');
await import('data:text/javascript;base64,' + Buffer.from(source).toString('base64'));
const basis = { name: 'scale_to_side', value: 'total_kpixels', type: 'combo' };
const length = { name: 'scale_to_length', value: 1280, type: 'number' };
const mp = { name: 'target_megapixels', value: 1, type: 'number' };
let changes = 0;
basis.callback = () => ++changes;
const node = {
  comfyClass: 'LLImageAspectScale', widgets: [basis, length, mp], inputs: [], size: [380, 200],
  computeSize() { return [300, 100 + this.widgets.filter(w => !w.hidden).length * 20]; },
  setSize(size) { this.size = size; },
};
app.extension.loadedGraphNode(node);
assert.equal(length.label, '目标总像素（kpx）');
assert.equal(mp.hidden, true);
assert.equal(basis.callback('total_megapixels'), 1);
basis.value = 'total_megapixels';
await Promise.resolve();
assert.equal(length.hidden, true);
assert.equal(mp.hidden, false);
assert.equal(mp.label, '目标总像素（MP）');
mp.value = 1.28;
basis.value = 'longest';
node.onWidgetChanged(basis.name, basis.value);
assert.equal(length.label, '目标边长（px）');
assert.equal(length.hidden, false);
assert.equal(mp.hidden, true);
node.inputs = [{ name: 'scale_to_side', link: 7 }];
node.onConnectionsChange();
assert.equal(mp.hidden, false);
assert.equal(length.hidden, false);
node.inputs = [];
basis.value = 'none';
node.onConfigure({});
assert.equal(length.hidden, true);
assert.equal(mp.hidden, true);
basis.value = 'total_megapixels';
app.extension.loadedGraphNode(node);
assert.equal(mp.hidden, false);
assert.deepEqual(node.widgets, [basis, length, mp]);
assert.equal(length.value, 1280);
assert.equal(mp.value, 1.28);
assert.equal(node.size[0], 380);
console.log('PASS: target units, first-click mode changes, saved values, dynamic basis and workflow reload.');
