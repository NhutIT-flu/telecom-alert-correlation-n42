import { AxiosError } from 'axios';
import { apiClient } from './api';
import { filterService } from './filterService';
import { FIXTURE_EVENTS_V1 } from '../fixtures';
import type {
  AlertEvent,
  ApiHealthResponse,
  EventListResponse,
  EventQueryParams,
  EventView,
  FilterCriteria,
} from '../types';

/**
 * Điều khiển chế độ dữ liệu Frontend:
 * - Khi VITE_USE_MOCK=true: Hoạt động trên dữ liệu giả lập chuẩn, không gửi HTTP thừa
 * - Khi VITE_USE_MOCK=false: Kết nối Backend FastAPI (Base URL: /api)
 *
 * Hợp đồng đối chiếu:
 * - Baseline W1: GET /api/health
 * - OpenAPI v1.0.0 (N42-62 / docs/openapi-v1.yaml):
 *   + GET /api/v1/events (from, to bắt buộc ISO-8601 UTC; cursor-based pagination)
 *   + GET /api/v1/events/{id}?event_timestamp=...
 */
const USE_MOCK = import.meta.env.VITE_USE_MOCK === 'true';
const DEFAULT_LOOKBACK_MS = 7 * 24 * 60 * 60 * 1000;

export interface QueryEventsResult {
  items: AlertEvent[];
  nextCursor: string | null;
  hasMore: boolean;
  totalMatched: number | null;
  source: 'api' | 'mock';
}

export interface QueryEventsOptions {
  criteria: FilterCriteria;
  limit?: number;
  cursor?: string | null;
  signal?: AbortSignal;
  forceMock?: boolean;
}

/**
 * Chuyển đổi EventView (OpenAPI v1.0.0) sang mô hình hiển thị AlertEvent trên Dashboard.
 * Không tự ý suy diễn giá trị mặc định cho các trường có thể null theo quy chuẩn N42-62.
 */
export function mapEventViewToAlertEvent(view: EventView): AlertEvent {
  return {
    id: view.id,
    received_at: view.received_at,
    event_timestamp: view.event_timestamp,
    source_ip: view.source_ip,
    hostname: view.hostname,
    facility: view.facility ?? -1,
    severity: view.severity ?? -1,
    severity_label: view.severity_label,
    vendor_severity: view.vendor_severity ?? null,
    timestamp_origin: view.timestamp_origin ?? null,
    interface: view.interface ?? null,
    state: view.state ?? null,
    program: view.program ?? '',
    mnemonic: view.mnemonic ?? null,
    message: view.message ?? '',
    raw_payload: '',
    vendor: view.vendor,
    category: view.category ?? 'UNCATEGORIZED',
    parse_status: view.parse_status,
  };
}

/**
 * Chuyển đổi FilterCriteria từ UI sang EventQueryParams chuẩn OpenAPI v1.0.0.
 * Đảm bảo luôn có cặp from/to hợp lệ chuẩn ISO-8601 UTC (bắt buộc bởi GET /api/v1/events).
 * Tuyệt đối không gửi các tham số ngoài hợp đồng OpenAPI (như keyword).
 */
export function buildEventQueryParams(
  criteria: FilterCriteria,
  limit: number = 50,
  cursor?: string | null
): EventQueryParams {
  const validation = filterService.validateCriteria(criteria);
  if (!validation.isValid) {
    throw new Error(validation.errorMessage || 'Bộ lọc thời gian không hợp lệ.');
  }

  const now = new Date();
  const rawEnd = criteria.endTime?.trim();
  const rawStart = criteria.startTime?.trim();

  const toDate = rawEnd ? new Date(rawEnd) : now;
  const fromDate = rawStart
    ? new Date(rawStart)
    : new Date(toDate.getTime() - DEFAULT_LOOKBACK_MS);

  if (Number.isNaN(fromDate.getTime()) || Number.isNaN(toDate.getTime())) {
    throw new Error('Mốc thời gian truy vấn không hợp lệ (cần chuẩn ISO-8601 UTC).');
  }
  if (fromDate > toDate) {
    throw new Error('Khoảng thời gian không hợp lệ: thời gian bắt đầu phải nhỏ hơn hoặc bằng thời gian kết thúc.');
  }

  const params: EventQueryParams = {
    from: fromDate.toISOString(),
    to: toDate.toISOString(),
    limit: Math.min(500, Math.max(1, limit)),
  };

  if (criteria.hostname && criteria.hostname.trim() !== '') {
    params.hostname = criteria.hostname.trim();
  }

  if (criteria.vendor && criteria.vendor.trim() !== '' && criteria.vendor !== 'ALL') {
    params.vendor = criteria.vendor.trim();
  }

  // OpenAPI v1.0.0 hiện khai báo severity đơn lẻ (integer 0..7)
  if (criteria.severity && criteria.severity.length === 1) {
    params.severity = criteria.severity[0];
  }

  if (cursor) {
    params.cursor = cursor;
  }

  return params;
}

/**
 * Chuẩn hóa thông báo lỗi HTTP thân thiện cho người vận hành NOC (TC-UI-006)
 */
function formatApiErrorMessage(err: unknown): string {
  if (err instanceof AxiosError) {
    if (err.code === 'ECONNABORTED') {
      return 'Kết nối tới máy chủ truy vấn bị quá thời gian (Timeout). Vui lòng thử lại.';
    }
    const status = err.response?.status;
    if (status === 422) {
      return 'Tham số truy vấn không hợp lệ theo hợp đồng API (lỗi 422 — kiểm tra định dạng thời gian UTC).';
    }
    if (status === 503) {
      return 'Hệ thống lưu trữ dữ liệu tạm thời gián đoạn (503 Service Unavailable).';
    }
    if (status && status >= 500) {
      return `Máy chủ gặp sự cố xử lý (HTTP ${status}). Vui lòng thử lại sau.`;
    }
    if (!err.response) {
      return 'Không thể kết nối tới máy chủ API. Vui lòng kiểm tra trạng thái Backend hoặc chuyển sang chế độ Dữ liệu mẫu.';
    }
    return `Yêu cầu truy vấn thất bại (HTTP ${status}).`;
  }
  if (err instanceof Error) {
    return err.message;
  }
  return 'Đã xảy ra lỗi không xác định khi truy vấn danh sách sự kiện.';
}

/**
 * Thực thi truy vấn trên dữ liệu mẫu (Mock / Offline fallback) có hỗ trợ phân trang cursor giả lập
 */
function queryMockEvents(
  criteria: FilterCriteria,
  limit: number,
  cursor?: string | null
): QueryEventsResult {
  const filtered = filterService.applyFilters(FIXTURE_EVENTS_V1, criteria);
  const offset = cursor ? Math.max(0, Number.parseInt(cursor, 10) || 0) : 0;
  const sliced = filtered.slice(offset, offset + limit);
  const nextOffset = offset + sliced.length;
  const hasMore = nextOffset < filtered.length;

  return {
    items: sliced,
    nextCursor: hasMore ? String(nextOffset) : null,
    hasMore,
    totalMatched: filtered.length,
    source: 'mock',
  };
}

export const alertService = {
  /**
   * Kiểm tra tình trạng liveness của Backend (GET /api/health)
   */
  async getHealth(): Promise<ApiHealthResponse> {
    if (USE_MOCK) {
      return { status: 'MOCK', service: 'n42-api (dev mock)', version: '1.0.0' };
    }
    try {
      const response = await apiClient.get<ApiHealthResponse>('/health');
      return response.data;
    } catch {
      return { status: 'DOWN', service: 'n42-api', version: '1.0.0' };
    }
  },

  /**
   * Truy vấn danh sách sự kiện phân trang theo Cursor (GET /api/v1/events)
   * Hỗ trợ AbortSignal để chống Race Condition khi người dùng lọc nhanh.
   * Khi gọi API thật bị lỗi, ném Error có thông điệp chuẩn tiếng Việt để UI hiển thị trạng thái Retry.
   */
  async queryEvents(options: QueryEventsOptions): Promise<QueryEventsResult> {
    const {
      criteria,
      limit = 50,
      cursor = null,
      signal,
      forceMock,
    } = options;

    if (forceMock ?? USE_MOCK) {
      return queryMockEvents(criteria, limit, cursor);
    }

    const isMultiSeverity = Boolean(criteria.severity && criteria.severity.length > 1);
    const MAX_MULTI_SEVERITY_PAGES = 10;

    try {
      if (!isMultiSeverity) {
        const params = buildEventQueryParams(criteria, limit, cursor);
        const response = await apiClient.get<EventListResponse>('/v1/events', {
          params,
          signal,
        });

        const data = response.data;
        const mappedItems = (data.items ?? []).map(mapEventViewToAlertEvent);

        return {
          items: mappedItems,
          nextCursor: data.next_cursor ?? null,
          hasMore: Boolean(data.has_more),
          totalMatched: data.total_matched ?? null,
          source: 'api',
        };
      }

      // OpenAPI v1.0.0 chỉ hỗ trợ 1 severity trên server; khi chọn nhiều severity,
      // gom các trang liên tiếp cho tới khi đủ limit bản ghi khớp hoặc hết dữ liệu
      const collected: AlertEvent[] = [];
      let pageCursor: string | null = cursor;
      let hasMore = false;
      let pagesFetched = 0;

      while (collected.length < limit && pagesFetched < MAX_MULTI_SEVERITY_PAGES) {
        const params = buildEventQueryParams(criteria, limit, pageCursor);
        const response = await apiClient.get<EventListResponse>('/v1/events', {
          params,
          signal,
        });

        const data = response.data;
        const mapped = (data.items ?? []).map(mapEventViewToAlertEvent);
        const filtered = mapped.filter((item) => criteria.severity!.includes(item.severity));
        collected.push(...filtered);

        pageCursor = data.next_cursor ?? null;
        hasMore = Boolean(data.has_more) && Boolean(pageCursor);
        pagesFetched += 1;

        if (!hasMore) {
          break;
        }
      }

      return {
        items: collected.slice(0, limit),
        nextCursor: hasMore ? pageCursor : null,
        hasMore,
        totalMatched: null,
        source: 'api',
      };
    } catch (err) {
      throw new Error(formatApiErrorMessage(err), { cause: err });
    }
  },

  /**
   * Lấy chi tiết một sự kiện theo cặp khóa tổ hợp (id, event_timestamp)
   * GET /api/v1/events/{id}?event_timestamp=...
   */
  async getEventByLocator(
    id: string,
    eventTimestamp: string,
    signal?: AbortSignal
  ): Promise<AlertEvent> {
    if (USE_MOCK) {
      const found = FIXTURE_EVENTS_V1.find((e) => e.id === id);
      if (!found) {
        throw new Error('Không tìm thấy sự kiện trong dữ liệu mẫu.');
      }
      return found;
    }

    try {
      const response = await apiClient.get<EventView>(
        `/v1/events/${encodeURIComponent(id)}`,
        {
          params: { event_timestamp: eventTimestamp },
          signal,
        }
      );
      return mapEventViewToAlertEvent(response.data);
    } catch (err) {
      throw new Error(formatApiErrorMessage(err), { cause: err });
    }
  },
};

export default alertService;
