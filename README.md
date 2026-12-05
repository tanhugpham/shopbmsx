# shopbmsx — đồng bộ danh mục sản phẩm sang Google Sheets

Hệ thống Python đọc danh mục từ các nguồn đã cấu hình, tính giá bán và cập nhật
một Google Spreadsheet có sẵn. Bảng giá khách nằm trên tab `MENU`; báo cáo có thể
được ghi vào Google Document khi đã cấu hình.

README công khai không chứa địa chỉ dịch vụ, đường dẫn API, khóa truy cập hoặc
ví dụ yêu cầu đến nhà cung cấp. Thông tin kết nối được cấu hình riêng qua biến
môi trường và không được commit vào repository.

## Đang chạy những gì

- Đọc catalog, tính giá bán từ giá gốc + lợi nhuận, ghi `SAN_PHAM`, `BIEN_THE`,
  `BANG_GIA_BAN`, `LICH_SU_GIA`, `NHAT_KY_DONG_BO`, `CAU_HINH`.
- Hợp nhất `BAO_GIA` (từ nguồn sản phẩm) và `NASTELEID` (nhập tay) thành `MENU` và
  `BAO_GIA_TONG_HOP`; chỉ ghi cột `A:H`, không đụng `J:M`.
- `sync-menu` chạy trên GitHub Actions: preflight → snapshot bền vùng sắp ghi vào
  tab `_MENU_SYNC_BACKUP` → ghi MENU → gom sản phẩm cùng họ về cạnh nhau.
- Tự mở rộng vùng MENU khi nguồn nhiều hơn số dòng trống.
- Dòng MENU bị ẩn bằng chuột phải vẫn đủ dữ liệu nhưng khách không thấy gói nào;
  `sync-menu` tự hiện lại dòng nhập tay `NASTELEID`, không đụng dòng API mà chủ
  shop cố ý ẩn; `sync-menu-preflight` chỉ cảnh báo khi dòng ẩn là sản phẩm nhập tay.
- So sánh hai nhà cung cấp: `SO_SANH_NGUON`, `BANG_GIA_TOI_UU`,
  `CAN_GHEP_SAN_PHAM`, các tab `NASTELE_*`.
- Web Service Render chỉ để `/health` và gọi tay; **luôn dry-run**, scheduler tắt.

## Cấu trúc

```text
src/shop_integration/     mã nguồn (api, pricing, sheets, menu, suppliers, catalog)
tests/                    kiểm thử bằng dữ liệu và dịch vụ giả lập
docs/                     setup_vi.md, architecture.md, operations.md
docs/archive/             tài liệu phase cũ (chỉ để tham khảo)
scripts/                  start_web.py (Render), render_sync.sh (chạy tay)
data/                     menu-baseline.json, content_overrides.json
.github/workflows/        ci.yml, sync-menu.yml, sync-sources.yml
backups/                  snapshot local, đã gitignore, không commit
```

## Cài đặt nhanh

```powershell
cd shopbmsx
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
Copy-Item .env.example .env
```

Điền các biến bắt buộc theo `.env.example`, rồi đặt JSON service account tại
`./GOOGLE_CREDENTIALS_FILE.json` (hoặc trỏ `GOOGLE_CREDENTIALS_FILE`).
Chia sẻ spreadsheet và document cho email service account với quyền **Người chỉnh
sửa**. Không commit `.env` hay file JSON đó.

```powershell
$env:PYTHONPATH = "src"
python -m shop_integration config-check
python -m shop_integration ping
python -m shop_integration sync-menu        # DRY_RUN=true: chỉ lập kế hoạch
```

`DRY_RUN=true` là mặc định: mọi lệnh chỉ đọc. Chỉ đặt `DRY_RUN=false` khi thật sự
muốn ghi Google, và chỉ sau khi `backup`/preflight đã đạt.

## Lệnh chính

| Lệnh | Việc làm |
| --- | --- |
| `config-check` | In cấu hình hiệu lực, biến cũ bị bỏ qua. Không gọi mạng. |
| `ping`, `products` | Kiểm tra kết nối và đọc danh mục từ nguồn đã cấu hình. |
| `quote-layout` | In bảng cột chuẩn của spreadsheet. |
| `sync` | Đồng bộ catalog sang Sheets, ghi Docs nếu đã cấu hình. |
| `sync-menu` | Nguồn sản phẩm → `BAO_GIA` → `MENU`/`BAO_GIA_TONG_HOP`, kèm guard + backup bền. |
| `sync-menu-preflight --verify-backup` | Cổng an toàn trước khi ghi MENU. |
| `menu-baseline [--out|--compare]` | Chụp/so cấu trúc MENU (merge, công thức, dropdown, protected range). |
| `menu-audit` | Đọc MENU, đối chiếu ProductID/VariantID, dòng lạ. Chỉ đọc. |
| `menu-migrate` | Lập kế hoạch migration schema nguồn; mặc định chạy thử. |
| `sync-sources`, `sources` | Đọc Nastele, so giá, ghi tab nguồn khi không dry-run. |
| `backup`, `backup-check`, `backup-readiness` | Snapshot Sheets/Docs, kiểm checksum, đánh giá đủ điều kiện live. |
| `restore-plan`, `restore --confirm` | Đối chiếu và khôi phục khi không còn xung đột. |
| `report` | So sánh giá và ghi báo cáo vào Google Doc. |
| `content-override` | Đọc/ghi khóa nội dung bán hàng trong `data/content_overrides.json`. |

## An toàn

- Khóa truy cập và JSON service account chỉ nằm trong biến môi trường hoặc `.env`.
- Nhật ký, Sheets, Docs được lọc nếu vô tình chứa API key dài từ 8 ký tự.
- Chuyển hướng HTTP bị từ chối để không gửi key sang máy chủ khác.
- `ENABLE_PURCHASE` và `ENABLE_TELEGRAM` luôn `false`; mã không có đường tạo đơn.
- Render không ghi MENU. Workflow GitHub Actions `sync-menu` chỉ chạy khi được
  kích hoạt; lịch tự động hiện đang tắt.
- Mọi lượt ghi MENU đều có snapshot bền trên tab `_MENU_SYNC_BACKUP` trước khi ghi;
  thiếu backup `verified` thì không ghi.

## Tài liệu

- Cài đặt, cấu hình, triển khai: [docs/setup_vi.md](docs/setup_vi.md)
- Kiến trúc, hợp đồng cột, khóa layout MENU: [docs/architecture.md](docs/architecture.md)
- Lịch chạy, backup, khôi phục, xử lý lỗi: [docs/operations.md](docs/operations.md)

## Kiểm thử

```powershell
$env:PYTHONPATH = "src"
python -m pytest
```

Các bài kiểm thử dùng HTTP giả lập và gateway Google trong bộ nhớ; không cần
khóa thật và không gọi mạng. CI chạy cùng lệnh này trên mỗi push/PR.
