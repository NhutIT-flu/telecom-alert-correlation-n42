import type { AlertEvent, FilterCriteria, FilterValidationResult, TimePreset } from '../types';

const STRICT_ISO_UTC_REGEX =
  /^(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2}):(\d{2})(\.\d{1,9})?(Z|[+-](?:[01]\d|2[0-3]):[0-5]\d)$/i;

/**
 * Phân tích chuỗi thời gian chuẩn ISO 8601 / RFC 3339 có múi giờ tường minh (Z hoặc ±HH:MM).
 * - Từ chối chuỗi thiếu múi giờ để kết quả lọc luôn bất biến theo UTC, không phụ thuộc múi giờ máy.
 * - Từ chối ngày không tồn tại trên lịch (ví dụ: 2026-02-30, 2026-02-29, 2026-04-31) thay vì để JS tự rollover.
 */
function parseStrictIsoTimestamp(value: string): number | null {
  const match = STRICT_ISO_UTC_REGEX.exec(value);
  if (!match) {
    return null;
  }

  const year = Number(match[1]);
  const month = Number(match[2]);
  const day = Number(match[3]);
  const hour = Number(match[4]);
  const minute = Number(match[5]);
  const second = Number(match[6]);

  if (month < 1 || month > 12 || hour > 23 || minute > 59 || second > 59) {
    return null;
  }

  // Kiểm tra ngày có thực sự tồn tại trong tháng/năm đó không (tránh JS tự cộng dồn ngày)
  const calendarCheck = new Date(Date.UTC(year, month - 1, day));
  if (
    calendarCheck.getUTCFullYear() !== year ||
    calendarCheck.getUTCMonth() !== month - 1 ||
    calendarCheck.getUTCDate() !== day
  ) {
    return null;
  }

  const parsedMs = Date.parse(value);
  return Number.isNaN(parsedMs) ? null : parsedMs;
}

/**
 * Filter Engine Core cho Module M7 (Dashboard)
 * Thực thi các yêu cầu nghiệp vụ theo Thẻ N42-28:
 * - AC 1: Lọc kết hợp đa tiêu chí (Thời gian UTC, Hostname, Vendor, Severity)
 * - AC 2: Bắt lỗi thời gian sai định dạng, thiếu múi giờ, ngày không tồn tại và thời gian đảo (startTime > endTime)
 * - AC 4: Hỗ trợ cấu trúc tham số chuẩn để reset con trỏ phân trang
 * - TC-UI-002: Lọc theo Mức độ nghiêm trọng (Severity)
 */
export const filterService = {
  /**
   * Kiểm tra tính hợp lệ của tiêu chí lọc (Validation)
   * - Kiểm tra độc lập từng mốc thời gian theo chuẩn ISO 8601 có múi giờ tường minh
   * - Bắt lỗi thời gian đảo theo tiêu chuẩn AC 2 (startTime > endTime)
   */
  validateCriteria(criteria: FilterCriteria): FilterValidationResult {
    const startStr = criteria.startTime?.trim() ?? '';
    const endStr = criteria.endTime?.trim() ?? '';

    let startMs: number | null = null;
    let endMs: number | null = null;

    if (startStr !== '') {
      startMs = parseStrictIsoTimestamp(startStr);
      if (startMs === null) {
        return {
          isValid: false,
          errorMessage:
            'Mốc thời gian bắt đầu không hợp lệ (cần đúng lịch và có múi giờ ISO 8601 UTC, ví dụ: 2026-11-19T00:00:00Z).',
        };
      }
    }

    if (endStr !== '') {
      endMs = parseStrictIsoTimestamp(endStr);
      if (endMs === null) {
        return {
          isValid: false,
          errorMessage:
            'Mốc thời gian kết thúc không hợp lệ (cần đúng lịch và có múi giờ ISO 8601 UTC, ví dụ: 2026-11-19T23:59:59Z).',
        };
      }
    }

    if (startMs !== null && endMs !== null && startMs > endMs) {
      return {
        isValid: false,
        errorMessage:
          'Khoảng thời gian không hợp lệ: Thời gian bắt đầu không được lớn hơn thời gian kết thúc (thời gian đảo).',
      };
    }

    return { isValid: true };
  },

  /**
   * Thuật toán lọc sự kiện thuần khiết (Pure function)
   * Không làm thay đổi mảng gốc, kết quả được sắp xếp theo event_timestamp mới nhất lên đầu
   */
  applyFilters(events: AlertEvent[], criteria: FilterCriteria): AlertEvent[] {
    // Nếu tiêu chí thời gian không hợp lệ, trả về mảng rỗng
    const validation = this.validateCriteria(criteria);
    if (!validation.isValid) {
      return [];
    }

    return events
      .filter((evt) => {
        const evtTime = new Date(evt.event_timestamp).getTime();

        // 1. Lọc theo thời gian bắt đầu (startTime)
        if (criteria.startTime && criteria.startTime.trim() !== '') {
          const start = parseStrictIsoTimestamp(criteria.startTime.trim());
          if (start !== null && evtTime < start) return false;
        }

        // 2. Lọc theo thời gian kết thúc (endTime)
        if (criteria.endTime && criteria.endTime.trim() !== '') {
          const end = parseStrictIsoTimestamp(criteria.endTime.trim());
          if (end !== null && evtTime > end) return false;
        }

        // 3. Lọc theo Hostname / Thiết bị (Không phân biệt hoa thường)
        if (criteria.hostname && criteria.hostname.trim() !== '') {
          const query = criteria.hostname.trim().toLowerCase();
          if (!evt.hostname.toLowerCase().includes(query)) {
            return false;
          }
        }

        // 4. Lọc theo Hãng / Vendor (So sánh chính xác)
        if (criteria.vendor && criteria.vendor.trim() !== '' && criteria.vendor !== 'ALL') {
          if (evt.vendor.toUpperCase() !== criteria.vendor.trim().toUpperCase()) {
            return false;
          }
        }

        // 5. Lọc theo Mức độ nghiêm trọng / Severity (TC-UI-002, RFC 5424)
        if (criteria.severity && criteria.severity.length > 0) {
          if (!criteria.severity.includes(evt.severity)) {
            return false;
          }
        }

        return true;
      })
      .sort(
        (a, b) => new Date(b.event_timestamp).getTime() - new Date(a.event_timestamp).getTime()
      );
  },

  /**
   * Tính toán dải thời gian theo các Preset chọn nhanh (15m, 1h, 6h, 24h, 7d)
   */
  getTimePresetRange(preset: TimePreset, referenceDate: Date = new Date()): { startTime: string; endTime: string } {
    if (preset === 'all') {
      return { startTime: '', endTime: '' };
    }

    const end = new Date(referenceDate);
    const start = new Date(referenceDate);

    switch (preset) {
      case '15m':
        start.setMinutes(start.getMinutes() - 15);
        break;
      case '1h':
        start.setHours(start.getHours() - 1);
        break;
      case '6h':
        start.setHours(start.getHours() - 6);
        break;
      case '24h':
        start.setHours(start.getHours() - 24);
        break;
      case '7d':
        start.setDate(start.getDate() - 7);
        break;
    }

    return {
      startTime: start.toISOString(),
      endTime: end.toISOString(),
    };
  },
};

export default filterService;
