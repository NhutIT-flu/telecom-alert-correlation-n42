# N42-73 – Danh mục minh chứng kiểm thử

Các log pytest, kết quả SQL/HTTP, cursor phân trang và Network JSON được lưu trong từng thư mục kiểm thử. Ảnh giao diện và DevTools được đóng gói riêng để giảm dung lượng repository.

## Ảnh minh chứng

<a id="image-archive"></a>

- Tệp ZIP `N42-73-UI-EVIDENCE-20261219.zip`.
- SHA-256 ZIP: `9bf487a50a1b25bdd353c8c5b247406b603461743759d4dff4ebb91eae6b8178`.
- Tổng số ảnh **24**, dung lượng gốc **3.548.530 byte**.
- **Google Drive** — [Tải ZIP minh chứng N42-73](https://drive.google.com/file/d/19pkJS4MSbpuh8z1nJpldAIutH3bFomd_/view?usp=sharing). QA đã tải lại và xác nhận 24 ảnh PNG, kích thước 3.363.928 byte, SHA-256 khớp bản ZIP local.

Cấu trúc ZIP giữ nguyên tên lượt kiểm thử và tên ảnh. Các đường dẫn dưới đây là vị trí của từng ảnh trong ZIP. SHA-256 của mỗi ảnh đã được đối chiếu sau khi đóng gói. [Manifest ảnh và SHA-256](image-archive-manifest.json).

| Ảnh trong ZIP | Dung lượng (byte) | SHA-256 |
| --- | ---: | --- |
| `n42-73/n42-73-20261219T043644Z/ui-api-error.png` | 125,469 | `cff6c7057a4dd63cc38d7e588e61e88dca2fa907c61a62eef9641eb9413bccdc` |
| `n42-73/n42-73-20261219T043644Z/ui-api-retry.png` | 133,931 | `9e25cc018da592c3a73ce58db7bfb24f96c1247ef94e400753bbc20bd727ac9f` |
| `n42-73/n42-73-20261219T043644Z/ui-devtools-network.png` | 363,253 | `07660f89e14b311ef449ed30e8458b50c0b3c6527ab64bf232963fca700aab02` |
| `n42-73/n42-73-20261219T043644Z/ui-empty-host.png` | 124,509 | `2fc3e69011d8fa40b2572acab9cbd9a33a29278c43675625b14987537a21a937` |
| `n42-73/n42-73-20261219T043644Z/ui-fixture-cursor-reset.png` | 152,909 | `77a7a5bef8828841b95a1d97e25a79c2bfc3b2cc1394f19986fd3bfb8a17fe61` |
| `n42-73/n42-73-20261219T043644Z/ui-fixture-page-2.png` | 163,490 | `60fbfc066c85995df11e6d1e70d3dfb327daa631a1b4351b18bfa3ceccc8aab7` |
| `n42-73/n42-73-20261219T043644Z/ui-modal-down.png` | 187,316 | `4ba17a9371083c860cb9ef9d4440b6238baf5798537947a686ae52e675db8f3b` |
| `n42-73/n42-73-20261219T043644Z/ui-modal-up.png` | 186,933 | `c267a93e989713481a83a829b8b8f44800de4407118e2ea2d151875fe6572a75` |
| `n42-73/n42-73-20261219T043644Z/ui-rapid-filter.png` | 133,931 | `9e25cc018da592c3a73ce58db7bfb24f96c1247ef94e400753bbc20bd727ac9f` |
| `n42-73/n42-73-20261219T043644Z/ui-table.png` | 133,931 | `9e25cc018da592c3a73ce58db7bfb24f96c1247ef94e400753bbc20bd727ac9f` |
| `n42-73/n42-73-20261219T043644Z/ui-vendor-defect-before.png` | 123,761 | `9d9711ae645c5e28f4cabfb2cc72a1ce97617f59b459845c8e7ef93df7201269` |
| `n42-73/n42-73-isolated-manual-20261219/ui-api-back-page-1.png` | 139,538 | `52a69d52e5124aec282b5f0ced513a59e370bc56ecf73ad07d903323e7f681c2` |
| `n42-73/n42-73-isolated-manual-20261219/ui-api-page-1.png` | 139,538 | `52a69d52e5124aec282b5f0ced513a59e370bc56ecf73ad07d903323e7f681c2` |
| `n42-73/n42-73-isolated-manual-20261219/ui-api-page-12.png` | 139,315 | `400bfcd99241401739fe4c9458da9afa655eab31ef4e4c028fe70b8cab220d15` |
| `n42-73/n42-73-isolated-manual-20261219/ui-api-page-2.png` | 138,610 | `ef7df3dcaf8ff88012459740785a6b7f324e97d1e6dc0627eb12519d9ba81011` |
| `n42-73/n42-73-isolated-manual-20261219/ui-api-reset-cursor.png` | 115,647 | `2944f402901df9fffd3bce714c66a231bf01699ef0c74ac61044152082ed7d2d` |
| `n42-73/n42-73-pr60-recheck-20261219T063452Z/bug-01-vendor.png` | 136,986 | `ba3a16be377ca7e5b416b82b81db941e84d88d021da7e76ce695dab16ccfb694` |
| `n42-73/n42-73-pr60-recheck-20261219T063452Z/bug-02-chart.png` | 120,885 | `bfb91eac467b25de3b4daae268239bb7fabfa7c5aeafc62610e2e7bff7407f6f` |
| `n42-73/n42-73-pr60-recheck-20261219T063452Z/bug-03-error.png` | 128,300 | `c00dd01347fa5c6378d23b22fcfce42c86b2d25a93ff30dba178eaa47f519bfe` |
| `n42-73/n42-73-pr60-recheck-20261219T063452Z/bug-03-retry.png` | 136,986 | `ba3a16be377ca7e5b416b82b81db941e84d88d021da7e76ce695dab16ccfb694` |
| `n42-73/n42-73-pr60-retest-20261219T061502Z/bug-01-vendor.png` | 136,980 | `5a9668e12556f9e611d4972c52a9cd913c4c6e0a7d7092c60be11edd8627bddd` |
| `n42-73/n42-73-pr60-retest-20261219T061502Z/bug-02-chart.png` | 121,038 | `c04f8a40292e36f2276fbd4de966bc34b9106ccca6448115c8b83d5da7c8771a` |
| `n42-73/n42-73-pr60-retest-20261219T061502Z/bug-03-error.png` | 128,294 | `a3d7ea9a1ef422dfdcc6567204a68b1117461fbcd34559f7ae27a19081fa5d67` |
| `n42-73/n42-73-pr60-retest-20261219T061502Z/bug-03-retry.png` | 136,980 | `5a9668e12556f9e611d4972c52a9cd913c4c6e0a7d7092c60be11edd8627bddd` |

Ảnh terminal gốc của hai ca TimescaleDB cô lập vẫn chờ QA cung cấp. Kết quả pytest từ ảnh terminal và bằng chứng kiểm chứng độc lập đã được ghi trong hồ sơ lượt chạy tương ứng.

## Hồ sơ từng lượt kiểm thử

- [n42-73-20261219T043644Z](n42-73-20261219T043644Z/README.md)
- [n42-73-isolated-manual-20261219](n42-73-isolated-manual-20261219/README.md)
- [n42-73-pr60-recheck-20261219T063452Z](n42-73-pr60-recheck-20261219T063452Z/README.md)
- [n42-73-pr60-retest-20261219T061502Z](n42-73-pr60-retest-20261219T061502Z/README.md)
- [n42-73-review-20261219T053926Z](n42-73-review-20261219T053926Z/README.md)
