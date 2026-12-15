# m365-opencode

[OpenCode](https://github.com/anomalyco/opencode) (submodule `opencode/`) làm giao diện, **Microsoft 365 Copilot** làm
"LLM": `bridge/` là một endpoint kiểu OpenAI chạy trên máy (`http://127.0.0.1:4143/v1`), điều khiển Copilot qua
Microsoft Edge (Playwright). Đăng nhập một lần trong Edge có giao diện; sau đó Edge chạy ẩn.

```
OpenCode ──OpenAI chat/completions──▶ m365-bridge ──Playwright──▶ Edge (ẩn) ──▶ m365.cloud.microsoft/chat
```

## Cài và chạy (Windows)
**Người dùng:** tải `m365-opencode-setup-<version>.exe` ở trang Releases, cài, rồi trong terminal mới:
`m365-opencode login` (một lần, đăng nhập trong Edge) và `m365-opencode` trong thư mục dự án.
`m365-opencode` nhận mọi tham số của `opencode` (ví dụ `m365-opencode run "..."`); nó tự mở m365-bridge trong một
cửa sổ thu nhỏ nếu bridge chưa chạy, và tạo cấu hình OpenCode `%USERPROFILE%\.config\opencode\opencode.jsonc` lần đầu.

**Từ source:** `python -m venv .venv`, `.venv\Scripts\pip install -r bridge\requirements.txt`, rồi
`scripts\m365-bridge.bat login`, `scripts\m365-bridge.bat serve`, và chạy `opencode` với `config\opencode.jsonc`.

**Build:** GitHub Actions (`.github/workflows/windows.yml`) chạy unit test, build `m365-opencode.exe` (PyInstaller), lấy
`opencode.exe` của OpenCode, đóng bộ cài NSIS, cài/gỡ thử im lặng, và tạo Release khi `VERSION` mới.

## Cách hoạt động
- Copilot không có tool calling: bridge dạy Copilot viết khối `[[TOOL tên]] … [[END]]` (mỗi khối trong một code
  block), đọc lại thành `tool_calls` cho OpenCode; kết quả tool gửi lại dạng `[[RESULT …]]`.
- OpenCode gửi cả lịch sử mỗi lần; bridge nhớ chat Copilot nào đã thấy gì và chỉ gửi phần mới. Không khớp (phiên mới,
  sau compaction, bridge khởi động lại) thì mở chat mới và gửi lại lịch sử.
- Tiêu đề phiên do bridge tự đặt (không tốn lượt Copilot).
- Tin nhắn dài hơn giới hạn ô chat được chia nhiều phần.
- Phần lõi Edge (đăng nhập, chọn model, hết lượt model, log) lấy từ m365-cli (`bridge/m365_cli`).

Trạng thái: **spike** — đã chạy thật trên Windows với Copilot thật (đọc/sửa/tạo file, chạy lệnh, nhiều tool một lượt).
