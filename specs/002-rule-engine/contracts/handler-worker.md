# Contract: Worker, dispatcher và handler

| Phần giao tiếp | Hợp đồng |
|---|---|
| Dữ liệu đưa vào worker | [Bản chiếu sự kiện 001](../../001-correlation-input/contracts/normalized-event.md) |
| Điều kiện gọi handler | [Điều phối theo ứng viên](../engine-design.md#4-hợp-đồng-dữ-liệu-và-điều-phối) và [disposition 001](../../001-correlation-input/contracts/input-disposition.md) |
| Handler | [Metadata, context, năm thao tác và RuleResult](../engine-design.md#11-hợp-đồng-handler) |
| Worker và DB | [Sở hữu, work receipt và retry](../engine-design.md#13-nhận-việc-quyền-sở-hữu-retry-và-shutdown) và [giao dịch batch](../engine-design.md#giao-dịch-batch) |
| Scheduler và history | [Thứ tự nguồn và tính bù](../engine-design.md#12-thời-gian-nguồn-đệm-và-tính-bù-chung) và [HistoryContext](../engine-design.md#17-hợp-đồng-nạp-lịch-sử) |
| Cleanup | [Hai mức dọn cache](../engine-design.md#82-hai-mức-dọn) |

Xem [C01–C48 trong thiết kế engine](../engine-design.md#10-quan-sát-và-nghiệm-thu) để kiểm chứng các hợp đồng trên.
