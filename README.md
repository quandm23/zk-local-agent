# Agent chấm công ZKTeco

Chạy trên một máy tính **cùng mạng LAN với máy chấm công**: đọc log qua cổng 4370
rồi đẩy lên CRM qua Internet. Không cần mở cổng router. Mỗi địa điểm một máy tính,
một `config.json` riêng.

## Chạy thử ở địa điểm mới

1. Cài Python 3.10 trở lên (tick "Add python.exe to PATH").
2. Tải mã nguồn: trên GitHub bấm **Code → Download ZIP**, giải nén ra `C:\zk-agent`
   (hoặc `git clone`).
3. Bấm đúp `setup.bat`.
4. Lấy IP máy chấm công: trên máy vào **Menu → Comm / Kết nối → Ethernet**. Kiểm từ máy tính:

   ```powershell
   Test-NetConnection <IP máy chấm công> -Port 4370
   ```

   Phải thấy `TcpTestSucceeded : True`.
5. Chép `config.example.json` thành `config.json`, điền `device_ip`
   (và `comm_password` nếu máy có đặt).
6. Bấm đúp `doc_thu.bat`. Thấy số lượt quẹt và 20 lượt mới nhất là đọc được.
   Bước này **không gửi gì lên CRM**, chưa cần `push_secret`.

## Đấu vào CRM

1. Kiểm `code_prefix`. Máy thứ hai trở đi **bắt buộc** có (`M2-`, `M3-`...), nếu không
   mã `15` của máy này bị tính công cho người giữ mã `15` ở máy khác.
   Đã đẩy dữ liệu rồi thì không đổi tiền tố.
2. Điền `push_secret`. Không gửi giá trị này qua chat, không commit `config.json`.
3. Bấm đúp `run_once.bat`, mở `agent.log`, thấy `Đồng bộ xong` là được.
4. HCNS vào CRM, màn **Mã máy chấm công → nhân viên**, gắn các mã `M2-...`.
   CRM tự ghép theo tên khi tên trùng khớp, nên soát lại những mã đã tự ghép.
5. Tự chạy 9h và 18h: mở PowerShell Administrator, chạy

   ```powershell
   powershell -ExecutionPolicy Bypass -File C:\zk-agent\cai_lich.ps1
   ```

Ô trạng thái agent trên CRM chỉ có một, nhiều địa điểm sẽ ghi đè trạng thái của nhau.
Muốn biết địa điểm nào lỗi thì xem `agent.log` tại máy đó.

## Lỗi thường gặp

| Lỗi | Cách xử lý |
|---|---|
| `Không kết nối được máy chấm công` | Máy tính không cùng mạng, sai IP, hoặc sai `comm_password` |
| `status 401` | `push_secret` sai |
| `status 503` | Server chưa đặt `ZK_PUSH_SECRET` |
| Đọc lỗi giữa chừng, máy chấm công bị khoá | Chạy lại `run_once.bat`, lượt thành công sẽ mở khoá. Tránh giờ cao điểm |
| Cột tên trống hoặc sai | `.venv\Scripts\python.exe zk_local_agent.py --probe-names` rồi đặt `device_encoding` |

## Test

```powershell
.venv\Scripts\python.exe -m unittest test_zk_local_agent
```
