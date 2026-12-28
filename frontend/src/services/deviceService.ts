import { apiClient } from './api';
import type {
  DeviceCreatePayload,
  DeviceCreatedRecord,
  DeviceRecord,
  DeviceStatus,
  DeviceUpdatePayload,
  TokenRotatedRecord,
} from '../types/correlation';

export interface DeviceListResponse {
  items: DeviceRecord[];
  total: number;
}

export const deviceService = {
  async listDevices(
    params: { status?: DeviceStatus; vendor?: string; q?: string } = {},
    signal?: AbortSignal
  ): Promise<DeviceListResponse> {
    const cleanParams: Record<string, string> = {};
    if (params.status) cleanParams.status = params.status;
    if (params.vendor) cleanParams.vendor = params.vendor;
    if (params.q) cleanParams.q = params.q;
    const response = await apiClient.get<DeviceListResponse>('/v1/devices', {
      params: cleanParams,
      signal,
    });
    return response.data;
  },

  async getDevice(deviceId: string, signal?: AbortSignal): Promise<DeviceRecord> {
    const response = await apiClient.get<DeviceRecord>(
      `/v1/devices/${encodeURIComponent(deviceId)}`,
      { signal }
    );
    return response.data;
  },

  async createDevice(payload: DeviceCreatePayload): Promise<DeviceCreatedRecord> {
    const response = await apiClient.post<DeviceCreatedRecord>('/v1/devices', payload);
    return response.data;
  },

  async updateDevice(deviceId: string, payload: DeviceUpdatePayload): Promise<DeviceRecord> {
    const response = await apiClient.patch<DeviceRecord>(
      `/v1/devices/${encodeURIComponent(deviceId)}`,
      payload
    );
    return response.data;
  },

  async rotateToken(deviceId: string): Promise<TokenRotatedRecord> {
    const response = await apiClient.post<TokenRotatedRecord>(
      `/v1/devices/${encodeURIComponent(deviceId)}/rotate-token`
    );
    return response.data;
  },
};
