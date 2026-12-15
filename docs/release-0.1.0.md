# m365-opencode 0.1.0 (bản thử đầu tiên)

[OpenCode](https://github.com/anomalyco/opencode) 2.5.1 dùng **Microsoft 365 Copilot** (qua Microsoft Edge, chạy ẩn) làm model.

## Cài đặt
1. Tải **`m365-opencode-setup-0.1.0.exe`** ở Assets và chạy (không cần quyền admin; cài vào `%LOCALAPPDATA%\Programs\m365-opencode`, thêm vào PATH).
2. Mở terminal **mới**:
   ```
   m365-opencode login     # lần đầu: đăng nhập tài khoản công ty trong cửa sổ Edge (mật khẩu/MFA bạn tự nhập)
   cd D:\du-an-cua-ban
   m365-opencode           # mở OpenCode; m365-bridge tự chạy trong một cửa sổ thu nhỏ
   ```
3. Đổi model trong OpenCode (`/models`): `m365/copilot` (theo cấu hình), `m365/opus`, `m365/sonnet`, `m365/gpt`, `m365/auto`.

Cần có: Windows 10/11, Microsoft Edge, tài khoản Microsoft 365 có Copilot.

## Đã kiểm tra trên Windows với Copilot thật
Sửa lỗi + viết test + chạy test (`calc`), hội thoại 3 lượt có `--continue`, tìm kiếm chỉ đọc trong một repo C thật,
tìm một dòng trong file 4000 dòng, file tên tiếng Việt và giữ CRLF. Mỗi lượt Copilot mất khoảng 5–10 giây.

## Giới hạn
- Copilot không có tool calling thật: bridge dạy Copilot một định dạng văn bản; model đôi khi phải gửi lại.
- Chưa hỗ trợ đính kèm ảnh/file; tắt sẵn các tool tìm web, Code Mode và subagent cho nhanh.
- Mỗi lượt chậm hơn API thật (trang web Copilot), và chịu giới hạn lượt dùng của tài khoản.
