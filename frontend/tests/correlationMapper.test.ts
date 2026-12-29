import { describe, it } from 'node:test';
import assert from 'node:assert/strict';
import {
  classifyRestError,
  formatGroupValues,
  formatTimestampPair,
  mapAlertSummary,
  mapEvidenceLocator,
  mapLifecycleTransition,
} from '../src/utils/correlationMapper.ts';
import type {
  AlertStateHistoryItem,
  CorrelationAlert,
  CorrelationAlertEvent,
} from '../src/types/correlation.ts';

describe('formatTimestampPair', () => {
  it('returns local vi-VN time and canonical UTC string for valid ISO timestamp', () => {
    const pair = formatTimestampPair('2026-12-29T02:00:05.000Z');
    assert.equal(pair.raw, '2026-12-29T02:00:05.000Z');
    assert.equal(pair.utc, '2026-12-29T02:00:05Z');
    assert.ok(pair.local.includes('09:00:05'), `Expected UTC+7 09:00:05, got ${pair.local}`);
  });

  it('handles null and invalid strings gracefully', () => {
    assert.deepEqual(formatTimestampPair(null), { raw: null, local: '—', utc: '—' });
    assert.deepEqual(formatTimestampPair('not-a-date'), {
      raw: 'not-a-date',
      local: 'not-a-date',
      utc: 'not-a-date',
    });
  });
});

describe('formatGroupValues', () => {
  it('extracts priority target key in short mode and hides internal ids', () => {
    assert.equal(
      formatGroupValues({ interface_name: 'Gi0/0/0/1', device_id: 'dev-1' }, true),
      'Gi0/0/0/1'
    );
    assert.equal(
      formatGroupValues({ interface_name: 'Gi0/0/0/1', device_id: 'dev-1' }, false),
      'interface_name: Gi0/0/0/1'
    );
    assert.equal(formatGroupValues(null), '—');
  });
});

describe('mapAlertSummary', () => {
  it('maps full CorrelationAlert and handles nullable fields', () => {
    const alert: CorrelationAlert = {
      id: '11111111-1111-4111-8111-111111111101',
      incident_name: '',
      rule_key: 'link_flap',
      rule_version: '1.0.0',
      group_values: { interface_name: 'Gi0/0/0/1' },
      hostname: 'LAB-XR-PE01',
      severity: null,
      signal_status: 'active',
      workflow_status: 'new',
      state_version: 2,
      first_seen: '2026-12-29T02:00:05Z',
      last_seen: '2026-12-29T02:00:21Z',
      event_count: 5,
      summary: null,
      evidence_review_required: true,
      created_at: '2026-12-29T02:00:24Z',
      updated_at: '2026-12-29T02:00:24Z',
    };

    const view = mapAlertSummary(alert);
    assert.equal(view.incidentName, 'link_flap');
    assert.equal(view.ruleLabel, 'link_flap · v1.0.0');
    assert.equal(view.targetLabel, 'Gi0/0/0/1');
    assert.equal(view.severity, null);
    assert.equal(view.summary, null);
    assert.equal(view.evidenceReviewRequired, true);
    assert.equal(view.firstSeen.utc, '2026-12-29T02:00:05Z');
    assert.equal(view.lastSeen.utc, '2026-12-29T02:00:21Z');
  });
});

describe('mapEvidenceLocator', () => {
  it('maps active and invalidated evidence with locator key', () => {
    const base: CorrelationAlertEvent = {
      event_id: '22222222-2222-4222-8222-222222222201',
      event_received_at: '2026-12-29T02:00:06Z',
      relation_type: 'TRIGGER',
      evidence_active: true,
      matched_at: '2026-12-29T02:00:24Z',
      invalidated_at: null,
      invalidation_reason: null,
      event_time: '2026-12-29T02:00:05Z',
      effective_ts: '2026-12-29T02:00:05Z',
      time_status: 'trusted',
      source_ip: '198.51.100.10',
      hostname: 'LAB-XR-PE01',
      vendor: 'CISCO',
      facility: 23,
      severity: 3,
      program: 'ifmgr',
      mnemonic: 'LINK-3-UPDOWN',
      category: 'INTERFACE',
      message: 'down',
      attributes: null,
      normalization_status: 'ok',
    };

    const active = mapEvidenceLocator(base);
    assert.equal(active.locatorKey, '22222222-2222-4222-8222-222222222201@2026-12-29T02:00:06Z');
    assert.equal(active.isActive, true);
    assert.equal(active.statusLabel, 'Còn hiệu lực');

    const invalidated = mapEvidenceLocator({
      ...base,
      evidence_active: false,
      invalidated_at: '2026-12-29T02:00:40Z',
      invalidation_reason: 'LATE_EVENT_RECOMPUTE',
    });
    assert.equal(invalidated.isActive, false);
    assert.equal(invalidated.statusLabel, 'Đã vô hiệu hóa');
    assert.equal(invalidated.invalidationReason, 'LATE_EVENT_RECOMPUTE');
    assert.equal(invalidated.invalidatedAt.utc, '2026-12-29T02:00:40Z');
  });
});

describe('mapLifecycleTransition', () => {
  it('classifies ACTIVATE, RECOVER, OPERATOR, and UPDATE transitions with locators', () => {
    const activate: AlertStateHistoryItem = {
      state_version: 1,
      effective_at: '2026-12-29T02:00:21Z',
      recorded_at: '2026-12-29T02:00:24Z',
      actor: null,
      decision_source: 'dispatcher',
      reason_code: 'LINK_FLAP_THRESHOLD',
      before_state: null,
      after_state: { signal_status: 'active' },
      changed_event_locators: [
        { event_id: 'evt-1', event_received_at: '2026-12-29T02:00:06Z' },
      ],
    };
    const actView = mapLifecycleTransition(activate);
    assert.equal(actView.lifecycleTag, 'ACTIVATE');
    assert.equal(actView.sourceLabel, 'dispatcher');
    assert.equal(actView.changedLocators[0].label, 'evt-1@2026-12-29T02:00:06Z');

    const recover: AlertStateHistoryItem = {
      ...activate,
      state_version: 3,
      reason_code: 'LINK_FLAP_QUIET_PERIOD',
      before_state: { signal_status: 'active' },
      after_state: { signal_status: 'recovered' },
      changed_event_locators: [],
    };
    assert.equal(mapLifecycleTransition(recover).lifecycleTag, 'RECOVER');

    const operator: AlertStateHistoryItem = {
      ...activate,
      state_version: 4,
      actor: 'op-lab',
      reason_code: 'OPERATOR_ACK',
      before_state: { workflow_status: 'new' },
      after_state: { workflow_status: 'acknowledged' },
    };
    assert.equal(mapLifecycleTransition(operator).lifecycleTag, 'OPERATOR');
  });
});

describe('classifyRestError', () => {
  it('maps 401/403/404/422/503 and timeout distinctly', () => {
    assert.equal(classifyRestError({ response: { status: 401 } }, 'events').errorCode, 'LOGIN_REQUIRED');
    assert.equal(classifyRestError({ response: { status: 403 } }, 'events').errorCode, 'FORBIDDEN');
    assert.equal(classifyRestError({ response: { status: 404, data: { detail: { code: 'ALERT_NOT_FOUND' } } } }).errorCode, 'ALERT_NOT_FOUND');
    assert.equal(classifyRestError({ response: { status: 422 } }).errorCode, 'INVALID_PARAMETER');
    assert.equal(classifyRestError({ response: { status: 503 } }).errorCode, 'STORE_UNAVAILABLE');
    assert.equal(classifyRestError({ code: 'ECONNABORTED', message: 'timeout of 10000ms exceeded' }).errorCode, 'TIMEOUT');
  });
});
