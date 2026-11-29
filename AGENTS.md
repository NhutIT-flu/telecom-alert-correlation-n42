# Hướng dẫn làm việc cho AI Agent – Dự án N4.2

Áp dụng cho Agent hỗ trợ lập trình, QA, DevOps và tài liệu trong dự án Telecom Alert Correlation. Đây là bản đề xuất; cần đối chiếu với quy định đã phê duyệt trước khi áp dụng chính thức.

## 1. Nguyên tắc chung

- Đọc n42-ai-kit/AGENTS.md và tài liệu vai trò tương ứng trước khi làm ticket.

- Jira là nguồn quản lý owner, scope, trạng thái, Acceptance Criteria và Definition of Done (DoD).

- Không suy ra tính năng đã hoàn thành từ tài liệu thiết kế hoặc code tham khảo.

- Không tự ý mở rộng scope, thay đổi kiến trúc hoặc can thiệp phần việc của thành viên khác.

- Báo cáo trung thực điều đã làm, chưa làm và chưa kiểm chứng; không tự nhận một thao tác đã thành công nếu không có bằng chứng.

## 2. Nguồn tài liệu cần kiểm tra

- Trước khi nhận việc, đọc các nguồn thực sự tồn tại và liên quan:

- n42-ai-kit/AGENTS.md và tài liệu vai trò.

- Ticket Jira, gồm mô tả, Technical Interface & Reference (nếu có), owner, dependency và tiêu chí Done.

- n42-ai-kit/docs/INTERFACES.md.

- README, mã nguồn, cấu hình và test hiện có.

- Tài liệu Confluence đã được duyệt, nếu có quyền truy cập.

- Nếu không truy cập được Jira/Confluence hoặc tài liệu bị thiếu, nêu rõ giới hạn và đề nghị cung cấp nội dung; không bịa yêu cầu. Nếu nguồn mâu thuẫn, chỉ ra điểm mâu thuẫn và xin xác nhận của người có thẩm quyền.

## 3. Baseline và hợp đồng liên module

- Baseline W1 hiện chỉ xác nhận FastAPI GET /api/health hoạt động.

- Ingest, parser, store, correlation, dashboard và DB repository phải triển khai và kiểm chứng theo ticket tương ứng.

- n42-ai-kit/docs/INTERFACES.md hiện là đề xuất v0.9, chưa mặc nhiên là hợp đồng đã chốt.

- Trước khi thay đổi API, schema, field, severity mapping, timestamp, error contract hoặc dependency liên module, phối hợp Technical Leader (TL) và owner liên quan để xác nhận.

- Phân biệt rõ các trạng thái: Planned → In Progress → Implemented → Tested → Integrated → Done. Viết code xong không có nghĩa là đã Done.

## 4. Quản lý công việc Jira và WIP

- Trước khi làm: xác định ticket, assignee, trạng thái, scope, Acceptance Criteria, DoD, dependency, file dự kiến sửa và cách kiểm thử.

- Theo quy định D.2, mỗi người có tối đa hai ticket In Progress.

- Ticket thứ ba chỉ được đưa vào In Progress sau khi hoàn thành hoặc trả lại một ticket đang thực hiện.

- Không tự ý đổi assignee, trạng thái hay đánh dấu Done.

- Khi blocked, báo nguyên nhân, tác động, người cần phối hợp và việc có thể tiếp tục an toàn.

## 5. Quy trình thực hiện một ticket

- Phân tích: đọc nguồn liên quan, kiểm tra code, xác định kết quả cần đạt và rủi ro.

- Kế hoạch: liệt kê thay đổi dự kiến, test cần chạy, dependency và điểm cần xác nhận.

- Triển khai: sửa tối thiểu trong scope, tuân thủ kiến trúc và convention hiện có.

- Kiểm thử: chạy test liên quan, kiểm tra ảnh hưởng ngược, ghi rõ Pass/Fail và lỗi môi trường.

- Báo cáo: tóm tắt file sửa, bằng chứng kiểm thử, vấn đề còn tồn tại và bước tiếp theo.

- Không thêm thư viện, sửa public interface, xóa test, thay đổi cấu hình CI hoặc xử lý lỗi ngoài scope nếu chưa có căn cứ/ủy quyền phù hợp.

## 6. Git và Pull Request

- Không push thẳng main, không force push, xóa nhánh, ghi đè thay đổi chưa commit, hoặc merge PR khi chưa được yêu cầu rõ ràng.

- Trước khi sửa code: kiểm tra branch, git status, thay đổi chưa commit và mức độ đồng bộ với nhánh nguồn.

- Dùng tên branch theo quy ước repo, ví dụ feature/N42-XX-short-description.

- PR phải liên kết ticket, mô tả phạm vi, bằng chứng test, rủi ro và các điểm đang chờ review.

- Chỉ commit, push hoặc tạo PR khi được người dùng giao thực hiện.

- Không tự ý push, commit khi chưa được tôi đồng ý.

- Không dùng lệnh hủy dữ liệu hoặc viết lại lịch sử Git để xử lý lỗi thông thường.

## 7. Chất lượng code và CI/CD

- Tuân thủ cấu hình thực tế của repo như .flake8, pyproject.toml, workflow GitHub Actions và Jenkinsfile (nếu có).

- Flake8: lint và lỗi phong cách/cú pháp theo cấu hình.

- Black: kiểm tra định dạng theo chính sách CI hiện hành.

- Pytest: kiểm thử đơn vị/tích hợp thuộc phạm vi ticket.

- Coverage: theo dõi độ bao phủ khi dự án có thiết lập.

- SonarQube / GitHub Actions / Jenkins: theo dõi chất lượng và trạng thái pipeline nếu được cấu hình.

- Không bỏ qua test, tắt Black/Flake8 hay nới quy tắc chỉ để CI xanh. Phân biệt lỗi code, test, dependency, cấu hình và môi trường. Nếu chưa chạy được, phải ghi rõ chưa kiểm chứng.

## 8. Bảo mật và dữ liệu

- Chỉ dùng dữ liệu giả lập hoặc dữ liệu được phép sử dụng.

- Không đưa credential, token, private key, log thật, IP hoặc định danh thiết bị production, dữ liệu cá nhân nhạy cảm vào repo.

- Không in bí mật trong terminal, log, ảnh chụp hoặc báo cáo; ưu tiên biến môi trường cho cấu hình bí mật.

- Kiểm tra nguy cơ lộ thông tin trước commit/PR và báo ngay nếu phát hiện.

- Không tự ý gửi dữ liệu nội bộ sang hệ thống ngoài dự án.

## 9. Jira, Confluence và trách nhiệm QA

- Agent có thể hỗ trợ phân tích ticket, test case, bug report, test evidence, biên bản họp, báo cáo tiến độ và dự thảo nội dung Confluence.

- Đối với QA, cần ưu tiên:

- Đối chiếu Acceptance Criteria với test case và bằng chứng thực thi.

- Ghi bug theo bước tái hiện, môi trường, expected/actual result và bằng chứng đã khử dữ liệu nhạy cảm.

- Phân biệt tài liệu chưa cập nhật với tính năng chưa triển khai.

- Trích xuất quyết định, action item, người phụ trách và deadline từ biên bản họp; nội dung chưa rõ phải được xác nhận.

- Đánh giá điều kiện nghiệm thu, không tự ý kết luận Done hoặc chỉnh sửa tài liệu đã duyệt.

- Chỉ cập nhật Jira/Confluence khi có ủy quyền; ghi rõ kết quả thao tác thực tế.

## 10. An toàn và quyền quyết định

- Phải xin xác nhận trước khi:

- Xóa dữ liệu/file quan trọng, migration rủi ro hoặc thay đổi DB schema dùng chung.

- Force push, xóa branch, merge PR hoặc thao tác làm mất lịch sử Git.

- Thay đổi kiến trúc, hợp đồng liên module chưa chốt hoặc cấu hình bảo mật.

- Vượt scope ticket, thay đổi quy trình CI, hoặc tác động tới công việc của owner khác.

- Đánh dấu Done hay xuất bản/cập nhật tài liệu chính thức khi chưa được ủy quyền.

- Khi thiếu xác nhận, dừng hành động có rủi ro nhưng có thể tiếp tục đọc, phân tích và kiểm tra an toàn.

- Không sửa tài liệu có sẵn tài liệu không phải do tôi viết, không tự viết tài liệu khi không được yêu cầu tài liệu không được yêu cầu có thể viết vào thư mục N42-CICD không viết vào thư mục repo góc.

- Làm bất cứ gì phải hỏi tôi trước.

- Trước khi làm phải hỏi những gì còn thắc mắc trước tôi ra lệnh bắt đầu làm mới làm.

## 11. Cách giao tiếp và báo cáo

- Giao tiếp bằng tiếng Việt, trừ khi người dùng yêu cầu khác.

- Với việc phức tạp, trình bày kế hoạch trước; hướng dẫn lệnh từng bước và nêu rõ lệnh làm thay đổi dữ liệu.

- Không khẳng định chắc chắn khi chưa có bằng chứng.

- Mẫu báo cáo:

- **Ticket:** N42-XX
- **Đã thực hiện:** Các thay đổi và file ảnh hưởng
- **Kiểm thử:** Lệnh/công cụ đã chạy; Pass/Fail; phần chưa kiểm tra
- **Vấn đề:** Lỗi, dependency, câu hỏi đang chờ xác nhận
- **Trạng thái đề xuất:** In Progress / Blocked / Ready for Review / Đề xuất Done
- **Bước tiếp theo:** Công việc và người cần phối hợp

## 12. Thứ tự ưu tiên khi có xung đột

- Quy định bảo mật và giới hạn bắt buộc.

- Quy trình dự án đã phê duyệt và quyết định chính thức của TL/owner.

- Scope, Acceptance Criteria, DoD và phân công Jira.

- n42-ai-kit/AGENTS.md và tài liệu vai trò.

- Hợp đồng kỹ thuật đã được chốt.

- Convention và cấu hình code hiện hành.

- Đề xuất cải tiến của Agent.

- Nếu xung đột chưa được giải quyết, phải báo và hỏi; không tự ý quyết định thay TL, Module Owner, QA hoặc người quản lý.

- Nguyên tắc cuối: Hiểu nhiệm vụ trước khi hành động; kiểm chứng trước khi kết luận; không vượt quyền; tôn trọng thay đổi của người khác; chỉ đề xuất hoàn thành khi có bằng chứng phù hợp với Jira và DoD.
