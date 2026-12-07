import type { EventListResponse } from '../../types/alert';
import page1Json from './events-page-1.json';
import page2Json from './events-page-2.json';
import emptyJson from './events-empty.json';
import errorJson from './events-error.json';

export interface N4262ErrorResponse {
  error: {
    code: string;
    message: string;
    details?: Record<string, unknown>;
  };
}

export const FIXTURE_N42_62_PAGE_1 = page1Json as EventListResponse;
export const FIXTURE_N42_62_PAGE_2 = page2Json as EventListResponse;
export const FIXTURE_N42_62_EMPTY = emptyJson as EventListResponse;
export const FIXTURE_N42_62_ERROR = errorJson as N4262ErrorResponse;
