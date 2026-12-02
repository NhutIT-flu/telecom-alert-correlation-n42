import type { AlertEvent, FilterCriteria, FilterValidationResult, TimePreset } from '../types';

const STRICT_ISO_UTC_REGEX =
  /^(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2}):(\d{2})(\.\d{1,9})?(Z|[+-](?:[01]\d|2[0-3]):[0-5]\d)$/i;

/**
 * Phân tích chuỗi thời gian chuẩn ISO 8601 / RFC 3339 có múi giờ tường minh (Z hoặc ±HH:MM)
 * trả về tổng số nanosecond từ Unix epoch (BigInt).
 * - Từ chối chuỗi thiếu múi giờ để kết quả lọc luôn bất biến theo UTC, không phụ thuộc múi giờ máy.
 * - Từ chối ngày không tồn tại trên lịch (ví dụ: 2026-02-30, 2026-02-29, 2026-04-31).
 * - Giữ nguyên độ chính xác dưới mili giây (microsecond / nanosecond) khi so sánh biên và khoảng đảo.
 */
function parseStrictIsoTimestampNs(value: string): bigint | null {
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

  // Kiểm tra ngày có thực sự tồn tại trong tháng/năm đó không (tránh JS tự rollover)
  const calendarCheck = new Date(Date.UTC(year, month - 1, day));
  if (
    calendarCheck.getUTCFullYear() !== year ||
    calendarCheck.getUTCMonth() !== month - 1 ||
    calendarCheck.getUTCDate() !== day
  ) {
    return null;
  }

  const baseMs = Date.UTC(year, month - 1, day, hour, minute, second, 0);
  if (Number.isNaN(baseMs)) {
    return null;
  }

  // Quy đổi offset (±HH:MM) về UTC chuẩn
  const tz = match[8];
  let offsetMs = 0;
  if (tz.toUpperCase() !== 'Z') {
    const sign = tz[0] === '-' ? -1 : 1;
    const tzHours = Number(tz.slice(1, 3));
    const tzMinutes = Number(tz.slice(4, 6));
    offsetMs = sign * (tzHours * 60 + tzMinutes) * 60_000;
  }

  const utcWholeMs = BigInt(baseMs - offsetMs);
  const fracDigits = match[7] ? match[7].slice(1).padEnd(9, '0') : '000000000';
  const fracNs = BigInt(fracDigits);

  return utcWholeMs * 1_000_000n + fracNs;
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

    let startNs: bigint | null = null;
    let endNs: bigint | null = null;

    if (startStr !== '') {
      startNs = parseStrictIsoTimestampNs(startStr);
      if (startNs === null) {
        return {
          isValid: false,
          errorMessage:
            'Mốc thời gian bắt đầu không hợp lệ (cần đúng lịch và có múi giờ ISO 8601 UTC, ví dụ: 2026-11-19T00:00:00Z).',
        };
      }
    }

    if (endStr !== '') {
      endNs = parseStrictIsoTimestampNs(endStr);
      if (endNs === null) {
        return {
          isValid: false,
          errorMessage:
            'Mốc thời gian kết thúc không hợp lệ (cần đúng lịch và có múi giờ ISO 8601 UTC, ví dụ: 2026-11-19T23:59:59Z).',
        };
      }
    }

    if (startNs !== null && endNs !== null && startNs > endNs) {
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
   * Không làm thay đổi mảng gốc, giữ nguyên độ chính xác dưới mili giây và sắp xếp mới nhất lên đầu
   */
  applyFilters(events: AlertEvent[], criteria: FilterCriteria): AlertEvent[] {
    // Nếu tiêu chí thời gian không hợp lệ, trả về mảng rỗng
    const validation = this.validateCriteria(criteria);
    if (!validation.isValid) {
      return [];
    }

    const startNs = criteria.startTime?.trim()
      ? parseStrictIsoTimestampNs(criteria.startTime.trim())
      : null;
    const endNs = criteria.endTime?.trim()
      ? parseStrictIsoTimestampNs(criteria.endTime.trim())
      : null;

    return events
      .filter((evt) => {
        const evtTimeNs = parseStrictIsoTimestampNs(evt.event_timestamp.trim());
        if (evtTimeNs === null) return false;

        // 1. Lọc theo thời gian bắt đầu (startTime) chính xác tới nanosecond
        if (startNs !== null && evtTimeNs < startNs) return false;

        // 2. Lọc theo thời gian kết thúc (endTime) chính xác tới nanosecond
        if (endNs !== null && evtTimeNs > endNs) return false;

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
      .sort((a, b) => {
        const timeA = parseStrictIsoTimestampNs(a.event_timestamp.trim()) ?? 0n;
        const timeB = parseStrictIsoTimestampNs(b.event_timestamp.trim()) ?? 0n;
        if (timeB > timeA) return 1;
        if (timeB < timeA) return -1;
        return 0;
      });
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
