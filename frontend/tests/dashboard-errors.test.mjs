import test from 'node:test';
import assert from 'node:assert/strict';
import { createServer } from 'vite';
import React from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { AxiosError } from 'axios';

const server = await createServer({
  configFile: false,
  server: { middlewareMode: true, hmr: false, ws: false },
  optimizeDeps: { noDiscovery: true, include: [] },
  appType: 'custom',
});

try {
  const { classifyApiError } = await server.ssrLoadModule('/src/services/api.ts');
  const { ApiErrorBanner } = await server.ssrLoadModule('/src/components/common/ApiErrorBanner.tsx');
  const { STATISTICS_REQUEST_TIMEOUT_MS } = await server.ssrLoadModule('/src/api/statisticsApi.ts');

  for (const [status, code, expected] of [
    [401, 'LOGIN_REQUIRED', 'unauthorized'],
    [403, 'FORBIDDEN', 'forbidden'],
    [403, 'RECENT_LOGIN_REQUIRED', 'unauthorized'],
    [500, 'SERVER_ERROR', 'server'],
  ]) {
    test(`classifies HTTP ${status} ${code}`, () => {
      const error = new AxiosError('Request failed');
      error.response = { status, data: { detail: { code } } };
      const result = classifyApiError(new Error('Wrapped', { cause: error }));
      assert.equal(result.kind, expected);
      assert.equal(result.status, status);
      if (code === 'RECENT_LOGIN_REQUIRED') assert.match(result.message, /đăng nhập lại/);
    });
  }

  test('classifies statistics timeout and cancellation separately', () => {
    assert.equal(STATISTICS_REQUEST_TIMEOUT_MS, 25_000);
    assert.equal(classifyApiError(new AxiosError('timeout', 'ECONNABORTED')).kind, 'timeout');
    assert.equal(classifyApiError(new AxiosError('cancel', 'ERR_CANCELED')).kind, 'canceled');
  });

  test('error banner exposes retry when provided', () => {
    const html = renderToStaticMarkup(React.createElement(ApiErrorBanner, {
      kind: 'timeout', message: 'Quá thời gian chờ', onRetry: () => {},
    }));
    assert.match(html, /role="alert"/);
    assert.match(html, /Thử lại/);
  });
} finally {
  await server.close();
}
