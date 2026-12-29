import { apiClient } from './api';
import type { PipelineHealthSnapshot } from '../types/correlation';

export const pipelineService = {
  async getHealth(signal?: AbortSignal): Promise<PipelineHealthSnapshot> {
    const response = await apiClient.get<PipelineHealthSnapshot>('/pipeline/health', {
      signal,
    });
    return response.data;
  },
};
