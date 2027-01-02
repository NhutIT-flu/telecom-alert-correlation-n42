import test from 'node:test';
import assert from 'node:assert/strict';
import { createServer } from 'vite';

// Exercise the real hook with a small deterministic hook and timer harness.
const reactHarness = `
let slots = [], cursor = 0, effects = [], pending = [];
export function begin() { cursor = 0; pending = []; }
export function finish() {
  for (const run of pending) run();
}
export function dispose() { for (const e of effects) e?.cleanup?.(); }
export function useState(initial) {
  const i = cursor++;
  if (!(i in slots)) slots[i] = initial;
  return [slots[i], value => { slots[i] = typeof value === 'function' ? value(slots[i]) : value; }];
}
export function useRef(initial) {
  const i = cursor++;
  return slots[i] ??= { current: initial };
}
export function useCallback(fn, deps) {
  const i = cursor++;
  if (!slots[i] || deps.some((d, j) => !Object.is(d, slots[i].deps[j]))) slots[i] = { fn, deps };
  return slots[i].fn;
}
export function useEffect(fn, deps) {
  const i = cursor++;
  if (!effects[i] || deps.some((d, j) => !Object.is(d, effects[i].deps[j]))) {
    pending.push(() => { effects[i]?.cleanup?.(); effects[i] = { deps, cleanup: fn() }; });
  }
}
`;

test('polling pauses on failure, resumes on retry, and stops on unmount', async () => {
  const timers = new Map();
  let timerId = 0;
  const previousWindow = globalThis.window;
  globalThis.window = {
    setTimeout(fn, delay) { const id = ++timerId; timers.set(id, { fn, delay }); return id; },
    clearTimeout(id) { timers.delete(id); },
  };
  let fail = true;
  let calls = 0;
  globalThis.__n42Fetch = async () => {
    calls++;
    if (fail) throw new Error('offline');
    return { summary: { total: 1 }, points: [] };
  };
  const server = await createServer({
    configFile: false, server: { middlewareMode: true, hmr: false, ws: false }, appType: 'custom',
    ssr: { noExternal: ['react'] },
    optimizeDeps: { noDiscovery: true, include: [] },
    plugins: [{
      name: 'n42-hook-test', enforce: 'pre',
      resolveId(source, importer) {
        if (!importer?.endsWith('/useAlertStatistics.ts')) return;
        if (source === 'react') return '\0n42-react';
        if (source === '../api/statisticsApi') return '\0n42-statistics';
      },
      load(id) {
        if (id === '\0n42-react') return reactHarness;
        if (id === '\0n42-statistics') return `export const STATISTICS_REQUEST_TIMEOUT_MS = 25000; export const fetchAlertStatistics = (...args) => globalThis.__n42Fetch(...args);`;
      },
    }],
  });
  try {
    const harness = await server.ssrLoadModule('\0n42-react');
    const { useAlertStatistics } = await server.ssrLoadModule('/src/hooks/useAlertStatistics.ts');
    const options = { filterKey: '15m', buildQuery: () => ({}), refreshIntervalMs: 30_000 };
    const render = () => { harness.begin(); const result = useAlertStatistics(options); harness.finish(); return result; };
    const runTimer = async () => {
      assert.equal(timers.size, 1);
      const [id, timer] = timers.entries().next().value;
      timers.delete(id); timer.fn();
      await new Promise(resolve => setImmediate(resolve));
      return timer.delay;
    };
    render();
    assert.equal(await runTimer(), 0);
    assert.equal(timers.size, 0);
    let state = render();
    assert.ok(state.error);
    assert.equal(state.data, null);
    fail = false;
    state.refetch();
    render();
    await runTimer();
    state = render();
    assert.equal(state.error, null);
    assert.equal(state.data.summary.total, 1);
    assert.equal(calls, 2);
    assert.ok([...timers.values()][0].delay <= 30_000);
    harness.dispose();
    assert.equal(timers.size, 0);
  } finally {
    await server.close();
    globalThis.window = previousWindow;
    delete globalThis.__n42Fetch;
  }
});
