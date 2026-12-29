import { apiClient } from './api';
import type {
  AlertSignalStatus,
  AlertStateHistoryItem,
  AlertWorkflowStatus,
  CorrelationAlert,
  CorrelationAlertEvent,
  CursorPage,
  RuleRevision,
  RuleSummary,
} from '../types/correlation';

export interface AlertQueryParams {
  from?: string;
  to?: string;
  hostname?: string;
  rule_key?: string;
  signal_status?: AlertSignalStatus;
  workflow_status?: AlertWorkflowStatus;
  limit?: number;
  cursor?: string | null;
}

export const correlationAlertService = {
  async listAlerts(
    params: AlertQueryParams = {},
    signal?: AbortSignal
  ): Promise<CursorPage<CorrelationAlert>> {
    const cleanParams: Record<string, string | number> = {};
    if (params.from) cleanParams.from = params.from;
    if (params.to) cleanParams.to = params.to;
    if (params.hostname) cleanParams.hostname = params.hostname;
    if (params.rule_key) cleanParams.rule_key = params.rule_key;
    if (params.signal_status) cleanParams.signal_status = params.signal_status;
    if (params.workflow_status) cleanParams.workflow_status = params.workflow_status;
    if (params.limit) cleanParams.limit = params.limit;
    if (params.cursor) cleanParams.cursor = params.cursor;

    const response = await apiClient.get<CursorPage<CorrelationAlert>>('/v1/alerts', {
      params: cleanParams,
      signal,
    });
    return response.data;
  },

  async getAlert(alertId: string, signal?: AbortSignal): Promise<CorrelationAlert> {
    const response = await apiClient.get<CorrelationAlert>(
      `/v1/alerts/${encodeURIComponent(alertId)}`,
      { signal }
    );
    return response.data;
  },

  async getAlertEvents(
    alertId: string,
    options: { limit?: number; cursor?: string | null; signal?: AbortSignal } = {}
  ): Promise<CursorPage<CorrelationAlertEvent>> {
    const params: Record<string, string | number> = {
      limit: options.limit ?? 50,
    };
    if (options.cursor) params.cursor = options.cursor;
    const response = await apiClient.get<CursorPage<CorrelationAlertEvent>>(
      `/v1/alerts/${encodeURIComponent(alertId)}/events`,
      { params, signal: options.signal }
    );
    return response.data;
  },

  async getAlertHistory(
    alertId: string,
    options: { limit?: number; cursor?: string | null; signal?: AbortSignal } = {}
  ): Promise<CursorPage<AlertStateHistoryItem>> {
    const params: Record<string, string | number> = {
      limit: options.limit ?? 50,
    };
    if (options.cursor) params.cursor = options.cursor;
    const response = await apiClient.get<CursorPage<AlertStateHistoryItem>>(
      `/v1/alerts/${encodeURIComponent(alertId)}/history`,
      { params, signal: options.signal }
    );
    return response.data;
  },

  async getAlertChanges(
    after?: string | null,
    limit: number = 100,
    signal?: AbortSignal
  ): Promise<{ items: CorrelationAlert[]; cursor?: string | null; has_more?: boolean }> {
    const params: Record<string, string | number> = { limit };
    if (after) params.after = after;
    const response = await apiClient.get<{
      items: CorrelationAlert[];
      cursor?: string | null;
      has_more?: boolean;
    }>('/v1/alerts/changes', { params, signal });
    return response.data;
  },

  async ackAlert(
    alertId: string,
    expectedVersion: number,
    operatorToken?: string
  ): Promise<CorrelationAlert> {
    const headers: Record<string, string> = {};
    if (operatorToken?.trim()) {
      headers['X-Lab-Operator-Token'] = operatorToken.trim();
    }
    const response = await apiClient.post<CorrelationAlert>(
      `/v1/alerts/${encodeURIComponent(alertId)}/ack`,
      { expected_version: expectedVersion },
      { headers }
    );
    return response.data;
  },

  async closeAlert(
    alertId: string,
    expectedVersion: number,
    operatorToken?: string
  ): Promise<CorrelationAlert> {
    const headers: Record<string, string> = {};
    if (operatorToken?.trim()) {
      headers['X-Lab-Operator-Token'] = operatorToken.trim();
    }
    const response = await apiClient.post<CorrelationAlert>(
      `/v1/alerts/${encodeURIComponent(alertId)}/close`,
      { expected_version: expectedVersion },
      { headers }
    );
    return response.data;
  },

  async listRules(signal?: AbortSignal): Promise<CursorPage<RuleSummary>> {
    const response = await apiClient.get<CursorPage<RuleSummary>>('/v1/rules', {
      params: { limit: 100 },
      signal,
    });
    return response.data;
  },

  async getRuleRevision(
    ruleKey: string,
    version: string | number,
    signal?: AbortSignal
  ): Promise<RuleRevision> {
    const response = await apiClient.get<RuleRevision>(
      `/v1/rules/${encodeURIComponent(ruleKey)}/revisions/${encodeURIComponent(String(version))}`,
      { signal }
    );
    return response.data;
  },

  buildAlertStreamUrl(
    after?: string | null,
    filters?: Omit<AlertQueryParams, 'limit' | 'cursor'>
  ): string {
    const baseUrl = (apiClient.defaults.baseURL || '/api').replace(/\/$/, '');
    const params = new URLSearchParams();
    if (after) params.set('after', after);
    if (filters?.from) params.set('from', filters.from);
    if (filters?.to) params.set('to', filters.to);
    if (filters?.hostname) params.set('hostname', filters.hostname);
    if (filters?.rule_key) params.set('rule_key', filters.rule_key);
    if (filters?.signal_status) params.set('signal_status', filters.signal_status);
    if (filters?.workflow_status) params.set('workflow_status', filters.workflow_status);
    const qs = params.toString();
    return `${baseUrl}/v1/alerts/stream${qs ? `?${qs}` : ''}`;
  },
};
