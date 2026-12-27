# VietTV Launcher v1.0

Màn hình chính (launcher) tối giản cho truyền hình Việt Nam: giao diện kính lỏng,
đồng hồ ngày giờ theo múi giờ tuỳ chọn, thanh **Apps** có thể ghim ứng dụng và
**VNTV** được nhúng sẵn để xem truyền hình trực tuyến.

## Mở nhanh

- Giải nén thư mục này ra bất kỳ đâu.
- Nháy đúp **`index.html`** (Chrome, Edge, Cốc Cốc, Firefox…). Không cần cài đặt,
  không cần máy chủ, không cần Internet cho giao diện launcher.

### Các tệp trong gói

| Tệp | Vai trò |
| --- | --- |
| `index.html` | Toàn bộ launcher + VNTV + hình ảnh, biểu tượng (đã nhúng sẵn). **Chỉ cần tệp này là đủ.** |
| `MainActivity.html` | Tệp chuyển hướng nhỏ, tuỳ chọn, dành cho công cụ đóng gói chỉ chấp nhận tên tệp này. Mở tệp sẽ chuyển sang `index.html` đặt cạnh nó. |
| `README.md` | Hướng dẫn này. |

## Tính năng

- **Đồng hồ trên thanh tiêu đề**: giờ, ngày (ví dụ `Chủ Nhật, 27 tháng 12, 2026`)
  và múi giờ (`GMT+7 · Việt Nam`). Hỗ trợ 24 giờ / 12 giờ (`SA` / `CH`), hiển thị giây.
- **Thanh Apps**: mục đầu tiên là **All Apps** (xem mọi ứng dụng, ghim / bỏ ghim),
  tiếp theo là các ứng dụng đã ghim. Mặc định ghim sẵn **VNTV**.
- **VNTV**: mở ngay trong launcher. Thanh trên cùng của launcher có nút **VietTV · Màn hình chính**,
  **Tuỳ chỉnh truyền hình** (mở thẳng phần Cài đặt của VNTV) và **Đóng**.
  Đóng ứng dụng sẽ dừng phát và giải phóng iframe; mỗi lần mở lại VNTV được tải mới.
- **Cài đặt launcher** (nút bánh răng hoặc phím `S`):
  - Hình nền: Hồ Banff, Núi vàng, Cực quang đêm, Hoàng hôn son, hoặc tải ảnh riêng
    (JPG / PNG / WEBP / AVIF, tối đa 20 MB — ảnh được thu nhỏ và nén tự động).
  - Độ tối phủ nền (0–65%).
  - Múi giờ (Tự động theo thiết bị hoặc chọn vùng), định dạng giờ, hiển thị giây.
  - Màu nhấn: Vàng VietTV, Xanh băng, Ngọc lục, Hồng san hô.
  - **Tuỳ chỉnh truyền hình**: mở Cài đặt của VNTV (nguồn phát, phím remote, yêu thích…).
  - **Khôi phục mặc định**: đưa launcher về cấu hình ban đầu và xoá ảnh nền tải lên.
- **Ứng dụng có sẵn trong All Apps**:
  - **VNTV** — truyền hình trực tuyến (danh sách kênh công khai, cần Internet khi xem).
  - **Ảnh** — bộ sưu tập hình nền, đặt nhanh làm hình nền.
  - **Lịch** — lịch tháng, ngày hiện tại, tuần trong năm (theo múi giờ đang chọn).
  - **Ghi chú** — ghi chú tự động lưu; bấm “Xoá nội dung” hai lần để xoá.

## Điều khiển

| Phím | Tác dụng |
| --- | --- |
| `←` `→` | Di chuyển giữa các ứng dụng trong thanh Apps và nút Cài đặt |
| `↑` `↓` | Chuyển giữa thanh Apps và nút Cài đặt; di chuyển trong hộp thoại |
| `Enter` / `Space` | Mở mục đang chọn |
| `Esc` | Đóng hộp thoại / đóng ứng dụng; trong VNTV: đóng lớp phủ, danh sách kênh, tìm kiếm trước, khi về trang chủ VNTV thì thoát ứng dụng |
| `S` | Mở nhanh Cài đặt launcher (khi đang ở màn hình chính) |

Chuột và màn hình cảm ứng cũng dùng được đầy đủ.

## Ghi chú kỹ thuật

- `index.html` chạy hoàn toàn độc lập: CSS, JavaScript, biểu tượng, hai hình nền,
  logo và toàn bộ mã nguồn VNTV đều được nhúng trong một tệp duy nhất. Không có
  tệp hay URL nào bắt buộc phải tải thêm để launcher hoạt động.
- VNTV được nạp vào iframe bằng `srcdoc`; phần Cài đặt của VNTV và launcher trao
  đổi với nhau qua `postMessage` (`launcher:open-settings`, `launcher:go-home`,
  `vntv:ready`, `vntv:exit`).
- Cài đặt launcher lưu trong `localStorage` với tiền tố `viettv.` (trạng thái,
  ảnh nền tải lên, ghi chú); nếu trình duyệt chặn `localStorage` (một số WebView)
  launcher tự chuyển sang bộ nhớ tạm. Cài đặt của VNTV vẫn dùng khoá `nova.` riêng.
- Ảnh nền tải lên được lưu trong `viettv.customWallpaper`; nếu trình duyệt hết
  dung lượng, launcher tự nén nhỏ hơn và báo nếu vẫn không thể lưu.
- VNTV cần Internet để tải danh sách kênh và phát luồng. Launcher tự hoạt động
  bình thường khi không có mạng; VNTV sẽ hiển thị thông báo lỗi và nút thử lại.
- Mở từ `file://` hoạt động bình thường trong Chrome / Edge / Firefox. Nếu trình
  duyệt chặn `file://` trong iframe `srcdoc`, hãy phục vụ thư mục bằng một máy chủ
  tĩnh bất kỳ (ví dụ `python -m http.server`) rồi mở `http://localhost:8000/`.

## Build lại từ mã nguồn

Mã nguồn nằm trong `build/src/` (HTML, CSS, JS) và `build/_assets/` (ảnh đã tối ưu).
Chạy `python build/build.py` ở thư mục gốc dự án để tạo lại `dist/` và
`VietTV-Launcher.zip`.

Phiên bản: **VietTV 1.0**
