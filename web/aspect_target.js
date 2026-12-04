import { app } from '../../scripts/app.js';

export function enhanceAspectTarget(node) {
  if (node.comfyClass !== 'LLImageAspectScale' || node.__llAspectTarget) return;
  const find = name => node.widgets?.find(widget => widget.name === name);
  const basis = find('scale_to_side');
  const length = find('scale_to_length');
  const mp = find('target_megapixels');
  if (!basis || !length || !mp) return;
  const isLinked = widget => node.inputs?.some(input =>
    (input.name === widget.name || input.widget?.name === widget.name) && input.link != null);

  const refresh = (value = basis.value) => {
    // A connected basis is only known at execution time. Keep both inputs available.
    const mode = isLinked(basis) ? undefined : value;
    const width = node.size?.[0];
    const before = node.computeSize?.()[1];
    let changed = false;
    for (const [widget, hide, label] of [
      [length, mode === 'total_megapixels' || mode === 'none',
        mode === 'total_kpixels' ? '目标总像素（kpx）' : mode ? '目标边长（px）' : '目标值（px / kpx）'],
      [mp, mode != null && mode !== 'total_megapixels', '目标总像素（MP）'],
    ]) {
      // Real converted widgets and their ports belong to ComfyUI.
      if (widget.type === 'converted-widget' || isLinked(widget)) continue;
      if (widget.label !== label) { widget.label = label; changed = true; }
      if (Boolean(widget.hidden) !== hide) { widget.hidden = hide; changed = true; }
    }
    if (!changed) return;
    const after = node.computeSize?.()[1];
    if (width != null && Number.isFinite(before) && Number.isFinite(after) && before !== after) {
      // Retain any extra height and the width the user set.
      node.setSize?.([width, Math.max(after, node.size[1] + after - before)]);
    }
    node.setDirtyCanvas?.(true, true);
  };

  let pending = false;
  const reconcile = () => {
    if (pending) return;
    pending = true;
    queueMicrotask(() => { pending = false; refresh(); });
  };
  const callback = basis.callback;
  basis.callback = function (...args) {
    const result = callback?.apply(this, args);
    refresh(args[0]);
    reconcile();
    return result;
  };
  for (const hook of ['onConfigure', 'onConnectionsChange', 'onWidgetChanged']) {
    const original = node[hook];
    node[hook] = function (...args) {
      const result = original?.apply(this, args);
      if (hook !== 'onWidgetChanged' || args[0] === basis.name) {
        refresh();
        reconcile();
      }
      return result;
    };
  }
  node.__llAspectTarget = { refresh };
  refresh();
}

app.registerExtension({
  name: 'LL.ImageAspectScale.TargetUnit',
  nodeCreated: enhanceAspectTarget,
  loadedGraphNode(node) {
    enhanceAspectTarget(node);
    node.__llAspectTarget?.refresh();
  },
});
