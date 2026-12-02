// Draws the Estate panel's getOption with the dashboard's data shape and
// asserts every text's box lies inside the box it belongs to.
// Run: mise exec -- node platform/kube-prometheus-stack/dashboards/home/estate.test.mjs
import { readFileSync } from 'node:fs';
import assert from 'node:assert/strict';

const dash = JSON.parse(readFileSync(new URL('./home.json', import.meta.url)));
const find = (ps) => ps.flatMap((p) => (p.title === 'Estate' ? [p] : find(p.panels || [])));
const [panel] = find(dash.panels);
const getOption = new Function('context', panel.options.getOption);

const nodes = [
  ['vm-rke2-01', 'infra', 'pve-2'], ['vm-rke2-02', 'infra', 'pve-2'], ['vm-rke2-03', 'infra', 'pve-2'],
  ['vm-rke2-04', 'apps', 'pve-2'], ['vm-rke2-05', 'apps', 'pve-2'], ['vm-rke2-06', 'sandbox', 'pve-1'],
];
const frame = (refId, f) => ({ refId, fields: [
  { name: 'node', type: 'string', values: nodes.map((n) => n[0]) },
  { name: 'v', type: 'number', values: nodes.map(f) },
  { name: 'pool', type: 'string', values: nodes.map((n) => n[1]) },
  { name: 'hypervisor', type: 'string', values: nodes.map((n) => n[2]) }] });
const series = [frame('A', () => 0.31), frame('B', () => 0.62), frame('C', () => 42), frame('D', () => 1),
  frame('E', () => 1), frame('F', (_, i) => 1)];

const textWidth = (s) => {
  const px = Number(/(\d+)px/.exec(s.font)[1]);
  const w = [...s.text].length * px * 0.62;
  return s.width ? Math.min(w, s.width) : w;
};
const textHeight = (s) => Number(/(\d+)px/.exec(s.font)[1]) * 1.2;

for (const [W, H] of [[1200, 500], [800, 400], [500, 900], [1600, 300]]) {
  const { graphic } = getOption({ panel: { data: { series }, chart: { getWidth: () => W + 1, getHeight: () => H } } });
  const at = (g) => ({ x: g.x ?? g.left, y: g.y ?? g.top });
  const rects = graphic.filter((g) => g.type === 'rect').map((g) => ({ ...at(g), w: g.shape.width, h: g.shape.height }));
  const texts = graphic.filter((g) => g.type === 'text');
  assert(texts.length > 0);
  for (const g of texts) {
    const s = g.style, { x, y } = at(g), w = textWidth(s), h = textHeight(s);
    const x0 = s.textAlign === 'right' ? x - w : x, x1 = x0 + w;
    const own = rects.filter((r) => x0 >= r.x - 1 && x <= r.x + r.w && y >= r.y && y <= r.y + r.h)
      .sort((a, b) => a.w * a.h - b.w * b.h)[0];
    const label = `${W}x${H} "${s.text}"`;
    assert(own, `${label}: no box`);
    assert(x0 >= own.x && x1 <= own.x + own.w, `${label}: x ${x0}..${x1} outside ${own.x}..${own.x + own.w}`);
    assert(y >= own.y && y + h <= own.y + own.h, `${label}: y outside box`);
    if (s.textAlign === 'right') assert(s.text.length > 0 && x1 <= own.x + own.w - 8, `${label}: not inside the right padding`);
  }
  const top = Math.min(...rects.map((r) => r.y));
  assert.equal(top, 0, `${W}x${H}: map not at the top`);
}
console.log('estate: every label inside its box');
