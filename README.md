# m365-opencode

[OpenCode](https://github.com/anomalyco/opencode) (submodule `opencode/`) làm giao diện, **Microsoft 365 Copilot** làm
"LLM": `bridge/` là một endpoint kiểu OpenAI chạy trên máy (`http://127.0.0.1:4143/v1`), điều khiển Copilot qua
Microsoft Edge (Playwright). Đăng nhập một lần trong Edge có giao diện; sau đó Edge chạy ẩn.

```
OpenCode ──OpenAI chat/completions──▶ m365-bridge ──Playwright──▶ Edge (ẩn) ──▶ m365.cloud.microsoft/chat
```

## Chạy (Windows)
1. `python -m venv .venv` rồi `.venv\Scripts\pip install -r bridge\requirements.txt`
2. `scripts\m365-bridge.bat login` — đăng nhập tài khoản công ty trong cửa sổ Edge (mật khẩu/MFA bạn tự nhập).
3. `scripts\m365-bridge.bat serve` — để cửa sổ này chạy.
4. Chép `config\opencode.jsonc` vào `%USERPROFILE%\.config\opencode\` rồi chạy `opencode` trong thư mục dự án.

## Cách hoạt động
- Copilot không có tool calling: bridge dạy Copilot viết khối `[[TOOL tên]] … [[END]]` (mỗi khối trong một code
  block), đọc lại thành `tool_calls` cho OpenCode; kết quả tool gửi lại dạng `[[RESULT …]]`.
- OpenCode gửi cả lịch sử mỗi lần; bridge nhớ chat Copilot nào đã thấy gì và chỉ gửi phần mới. Không khớp (phiên mới,
  sau compaction, bridge khởi động lại) thì mở chat mới và gửi lại lịch sử.
- Tiêu đề phiên do bridge tự đặt (không tốn lượt Copilot).
- Tin nhắn dài hơn giới hạn ô chat được chia nhiều phần.
- Phần lõi Edge (đăng nhập, chọn model, hết lượt model, log) lấy từ m365-cli (`bridge/m365_cli`).

Trạng thái: **spike** — đã chạy thật trên Windows với Copilot thật (đọc/sửa/tạo file, chạy lệnh, nhiều tool một lượt).
