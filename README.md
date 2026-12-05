# Gmail + iPhone USB QR Automation Architecture

Hệ thống tự động tạo tài khoản Gmail/Google qua **YouTube trên PionLogin (PC)** kết hợp xác minh **QR bằng dàn iPhone kết nối USB (PandaHelper WDA + Safari ToolsRF QR Reader + YouTube iOS)**, hoàn tất **Passkey + 2FA TOTP**, lưu kết quả đồng bộ, và **reset nhanh + cài lại iPhone** sau khi mỗi máy tạo đủ 2 mail.

---

## 1. Kiến trúc tổng thể

```mermaid
flowchart TD
    PC["PC Controller (Python + Playwright CDP)"] -->|"1. Start profile & mở YouTube Sign-in"| PION["PionLogin Browser (:22222 -> CDP)"]
    PION -->|"2. Điền Họ/Tên, DOB 01/01/1999, Username, Password"| QR1["Màn hình QR1 (crossflowverification)"]
    QR1 -->|"3. Cắt & phóng đại ảnh QR JPEG (680x680)"| USB["USB iPhone Controller (pymobiledevice3 + usbmuxd :8100)"]
    USB -->|"4. POST /wda/importPhoto -> Album Photos"| PANDA["PandaHelper WDA trên iPhone"]
    PANDA -->|"5. Mở Safari toolsurf.com -> Up ảnh -> Open Link"| YT["App YouTube trên iPhone"]
    YT -->|"6. Cuộn tìm & bấm 'Phải, tiếp tục' -> Đóng X"| PC
    PC -->|"7a. Nếu lỗi/SMS trên QR1: bấm 'Thử lại' sang máy dự phòng"| QR1
    PC -->|"7b. QR1 pass: điền Email khôi phục, Skip SĐT, Tôi đồng ý, Skip Video Selfie"| QR2["Màn hình QR2 (chọn Quét mã QR)"]
    QR2 -->|"8. QR2 không giới hạn lượt quét -> Xác minh trên iPhone QR2"| SEC["Complete Security (YT + Gmail Inbox + Passkey Export + 2FA TOTP via 2fa.live)"]
    SEC -->|"9. Ghi MASTER.txt, CHITIET.json, TRANG-THAI.json & Đóng profile"| RESET["Reset nhanh iPhone xong 2 mail (Erase -> Activate -> Skip Setup -> Rename -> Wi-Fi -> DevMode -> PandaHelper)"]
```

---

## 2. Cấu trúc thư mục

```text
gmail-iphone-qr-automation/
├── .gitignore
├── config.example.json                 # Mẫu cấu hình đường dẫn, recovery email, Wi-Fi, router
├── requirements.txt
├── README.md
├── usb_ios/
│   ├── apple_mux_compat.py             # Fix lỗi mux 4294967295 của Apple Mobile Device Service trên Windows
│   ├── wda_http.py                     # HTTP client điều khiển Panda WDA sessionless qua USB cổng 8100 + raw binary importPhoto
│   └── prep_phone.py                   # Chuẩn bị iPhone: mở YouTube signed-out & Safari toolsurf (zoom 50%)
├── scripts/
│   ├── run_full_profile_via_phone.py   # Orchestrator E2E cho từng profile PionLogin
│   ├── post_qr_flow.py                 # Xử lý bước sau QR1: mail khôi phục, Skip phone, Agree, Skip Video Selfie, lấy QR2
│   ├── complete_security_and_save.py   # Kiểm tra YT/Gmail Inbox, tạo & xuất Passkey, bật 2FA TOTP, lưu file kết quả
│   └── reset_activate_panda.py         # Reset nhanh iPhone sau 2 mail -> Auto Activate -> Setup Skip -> Rename -> Wi-Fi -> DevMode -> Cài Panda IPA
└── router/
    └── apply_passwall2_proxies.py      # Cấu hình 1-1 HTTP proxy & rule ACL theo MAC trên OpenWrt PassWall2
```

---

## 3. Quy tắc vận hành cốt lõi

1. **Tỷ lệ QR & Giới hạn thiết bị:**
   - **1 mail = 2 lần quét QR:**
     - **QR1 (QR chính):** xuất hiện trước bước nhập email khôi phục (`crossflowverification`). **Mỗi iPhone chỉ chạy thành công tối đa 2 lần QR1** (= 2 mail / máy) trước khi cần reset nhanh.
     - **QR2 (QR phụ):** xuất hiện sau bước đăng nhập lại YouTube (`chọn cách xác minh -> Quét mã QR`). **Có thể quét trên bất kỳ iPhone nào không giới hạn số lần** (chỉ định qua `--qr2-slot` / `--qr2-udid`).
   - **Tự động xử lý lỗi/SMS ở QR1:** nếu iPhone đầu không đẩy được PC qua QR1 (do Google hỏi SMS hoặc lỗi QR), `run_full_profile_via_phone.py` tự động bấm nút **`Thử lại`** trên trình duyệt PC để lấy QR mới và chuyển sang các máy trong `--retry-phones`.

2. **Giao tiếp WDA sessionless qua USB (PandaHelper mới):**
   - Dùng `POST /wda/unlock`, `POST /wda/apps/launchUnattached`, `GET /wda/activeAppInfo`, `GET /wda/screen`, `POST /wda/tap`, `POST /wda/touchAndHold` **trực tiếp không kèm `/session/<id>`** (tránh lỗi chặn session hoặc `invalid session id`).
   - Chuyển ảnh QR thẳng qua USB bằng `POST /wda/importPhoto` (`image/jpeg`) và kiểm tra số lượng ảnh `/DCIM/100APPLE` qua `AfcService`. Nếu iOS hiện popup cấp quyền Photos cho Panda Helper, script tự động bấm *Allow Access to All Photos* và gửi lại ảnh.
   - Hỗ trợ tự động scale tọa độ cho cả màn hình **`375×667`** (iPhone 6s/7/8/SE) và **`414×736`** (iPhone 6s+/7+/8+).
   - Trong Safari `https://www.toolsurf.com/apps/qr-reader/`, trang được mở sẵn và thu nhỏ mức **50% (`AA -> thu nhỏ 4 lần`)** để khung upload và nút `Open Link` nằm gọn trong một màn hình mà không cần dán lại link mỗi lần quét.
   - Trên app YouTube sau khi bấm **`Phải, tiếp tục`** và hiện màn hình *"Quay lại thiết bị kia"*, luôn bấm **`X`** đóng về màn hình chính YouTube để lần mở link xác minh tiếp theo không bị kẹt giao diện cũ.

3. **Reset nhanh & Cài lại máy sau khi đủ 2 mail (`reset_activate_panda.py`):**
   - Lưu bảng mapping `UDID -> DeviceName` trước khi xóa máy vì erase sẽ đưa tên máy về mặc định `"iPhone"`.
   - Kiểm tra Find My iPhone tắt -> gửi lệnh Erase qua `Mobilebackup2Service` (fallback `MobileConfigService`) -> chờ máy reboot và kết nối lại USB.
   - Kích hoạt Apple tự động (`MobileActivationService.activate(skip_apple_id_query=True)`), áp dụng `SetCloudConfiguration` + `com.apple.purplebuddy` để bỏ qua toàn bộ màn hình chào.
   - Đặt lại đúng tên thiết bị (`iPhone XX`), múi giờ/ngôn ngữ, cài profile Wi-Fi với `DisableAssociationMACRandomization=True`, bật **Developer Mode** (`AmfiService`), cài `.ipa` PandaHelper WDA, sau đó dừng để người dùng bấm **Trust Panda** lần đầu trên máy.

4. **Bẫy kỹ thuật đã khắc phục (Windows + Playwright + `pymobiledevice3`):**
   - `pymobiledevice3` trên Windows yêu cầu `SelectorEventLoop` (không tương thích `ProactorEventLoop`), trong khi `sync_playwright()` trên Windows cần `ProactorEventLoop` cho subprocess driver. Vì vậy tuyệt đối không gọi `asyncio.set_event_loop_policy(WindowsSelectorEventLoopPolicy())` toàn cục trong script chạy Playwright — chỉ bọc cục bộ `with asyncio.Runner(loop_factory=asyncio.SelectorEventLoop)` quanh các hàm USB (`verify_qr_on_phone`, `prep_phone`).
   - `usb_ios/apple_mux_compat.py` xử lý lỗi mux `4294967295` khi liệt kê thiết bị USB qua Apple Mobile Device Service trên Windows.

---

## 4. Cài đặt & Sử dụng

### Yêu cầu môi trường
- Windows 10/11 + iTunes / Apple Mobile Device Service + Python 3.12+
- PionLogin đang chạy API tại `http://localhost:22222` (có extension Passkey authenticator cài sẵn trong profile)
- Các iPhone đã bật Developer Mode và đã bấm **Trust** ứng dụng PandaHelper (`com.facebook.WebDriverAgentRunner.xctrunner`)

```bash
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt
playwright install chromium
copy config.example.json config.json
```

### Bước 1 — Chuẩn bị điện thoại (YouTube + Safari ToolsRF)
```bash
python usb_ios/prep_phone.py --udids <UDID_1> <UDID_2>
```

### Bước 2 — Chạy tạo 1 profile Gmail E2E qua iPhone QR
```bash
python scripts/run_full_profile_via_phone.py ^
  --profile "PRF 1" ^
  --uuid "<PROFILE_UUID>" ^
  --username "firstlast.mt" ^
  --first "First" ^
  --last "Last" ^
  --slot "01" ^
  --udid "<UDID_QR1>" ^
  --qr2-slot "02" ^
  --qr2-udid "<UDID_QR2>" ^
  --retry-phones "03:<UDID_03>,04:<UDID_04>" ^
  --recovery-email "<YOUR_RECOVERY_EMAIL>" ^
  --ext-id "<YOUR_PASSKEY_EXTENSION_ID>" ^
  --batch-dir "./outputs/BATCH-DEMO"
```

### Bước 3 — Reset nhanh các iPhone đã xong đủ 2 mail
```bash
python scripts/reset_activate_panda.py ^
  --udids <UDID_1> <UDID_2> ^
  --names-json "./config.device_names.json" ^
  --wifi-ssid "<YOUR_WIFI_SSID>" ^
  --wifi-pass "<YOUR_WIFI_PASSWORD>" ^
  --panda-ipa "C:\path\to\PandaHelper.ipa"
```

### (Tùy chọn) Gán HTTP Proxy 1-1 theo MAC trên Router OpenWrt PassWall2
```bash
python router/apply_passwall2_proxies.py ^
  --plan "./proxy_plan.json" ^
  --host "<ROUTER_IP>" ^
  --user "root" ^
  --password "<ROUTER_PASSWORD>" ^
  --exclude-rules <EXCLUDED_RULE_ID>
```

---

## 5. Bảo mật & Tùy biến cho người dùng mới

- Người dùng tự điền toàn bộ thông số môi trường của mình trước khi chạy: `--recovery-email`, `--ext-id`, `--wifi-ssid`, `--wifi-pass`, `--panda-ipa`, `--host`, `--password` và file `proxy_plan.json` / `config.device_names.json`.
- Không commit mật khẩu tài khoản, secret 2FA, passkey JSON, danh sách proxy có user/pass hoặc file `outputs/*`, `DANH-SACH-GMAIL-*` lên Git (đã được chặn trong `.gitignore`).
