"""Agent đồng bộ chấm công vân tay ZKTeco — chạy TẠI văn phòng (cùng LAN với
máy chấm công), đọc log qua giao thức thiết bị (pyzk, cổng 4370) rồi ĐẨY lên
server cloud qua ``POST /api/attendance/zk-push``.

Vì sao cần agent này: server CRM chạy trên cloud (crm.miraclegroup.vn), máy
chấm công nằm ở IP LAN văn phòng (192.168.x.x) — cloud không thể kết nối
thẳng tới IP LAN qua Internet. Agent đứng ở phía văn phòng, tự kết nối máy
được (cùng mạng), rồi chủ động đẩy dữ liệu ra ngoài — không cần mở cổng nào
trên router văn phòng.

Độc lập hoàn toàn với backend Flask (không import gì từ thư mục backend/) —
chỉ cần máy văn phòng cài Python + hai gói trong requirements.txt.

Cách chạy:
    python zk_local_agent.py                # lặp vô hạn, đồng bộ mỗi INTERVAL_SEC
    python zk_local_agent.py --once          # chạy đúng 1 lần rồi thoát (dùng với Task Scheduler)
    python zk_local_agent.py --config C:\\path\\to\\config.json

Xem README.md trong thư mục này để biết cách cài đặt + chạy nền trên Windows.
"""

from __future__ import annotations

import argparse
import json
import logging
import socket
import sys
import time
from contextlib import suppress
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import requests

logger = logging.getLogger("zk_local_agent")

# Gửi kèm mỗi lượt đẩy (khối ``agent``) để màn «Mã máy chấm công» trên CRM biết
# agent còn sống không, đẩy theo chu kỳ nào (#389). Đổi hành vi agent thì tăng số.
AGENT_VERSION = "2026.10-389"

DEFAULT_CONFIG_FILE = Path(__file__).with_name("config.json")
DEFAULT_DEVICE_PORT = 4370
DEFAULT_DEVICE_TIMEOUT = 10
DEFAULT_INTERVAL_SEC = 300
DEFAULT_REQUEST_TIMEOUT_SEC = 30
DEFAULT_BATCH_SIZE = 500
# 0 = đẩy toàn bộ log máy đang giữ (mặc định — không tự bỏ dữ liệu của ai).
DEFAULT_PUSH_DAYS = 0

# Bảng mã máy dùng để lưu TÊN nhân viên. pyzk mặc định UTF-8 và decode với
# errors="ignore", nên tên tiếng Việt lưu bằng bảng mã khác sẽ bị nuốt sạch ký tự
# có dấu — ra chuỗi rỗng hoặc vài byte rác. Đúng chuyện đã xảy ra: bảng công tháng
# 8/2026 có 57/107 người trống tên, trong đó mã 155/163 chỉ còn đúng một ký tự
# "\x96"; đối chiếu file HCNS thì đó là "Nguyễn Hoàng Hiếu" và "Nguyễn Phương Anh".
DEFAULT_DEVICE_ENCODING = "UTF-8"
# Các bảng mã hay gặp trên máy ZKTeco bán ở VN — dùng cho chế độ dò `--probe-names`.
PROBE_ENCODINGS = ("UTF-8", "UTF-16-LE", "cp1258", "GBK", "cp1252", "latin-1")

REQUIRED_FIELDS = ("device_ip", "cloud_url", "push_secret")


class AgentConfigError(Exception):
    pass


class AgentError(Exception):
    pass


def load_config(path: Path) -> dict[str, Any]:
    if not path.exists():
        raise AgentConfigError(
            f"Không tìm thấy file cấu hình {path} — copy config.example.json thành "
            "config.json rồi điền thông tin (xem README.md)."
        )
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise AgentConfigError(f"File cấu hình {path} không phải JSON hợp lệ: {exc}") from exc

    missing = [f for f in REQUIRED_FIELDS if not str(data.get(f) or "").strip()]
    if missing:
        raise AgentConfigError(f"Thiếu trường bắt buộc trong {path}: {', '.join(missing)}")

    return {
        "device_ip": str(data["device_ip"]).strip(),
        "device_port": int(data.get("device_port") or DEFAULT_DEVICE_PORT),
        "comm_password": int(data.get("comm_password") or 0),
        "device_timeout": int(data.get("device_timeout") or DEFAULT_DEVICE_TIMEOUT),
        # Sai bảng mã thì log quẹt VẪN đúng (chỉ có số), chỉ mất tên — xem
        # DEFAULT_DEVICE_ENCODING và chế độ `--probe-names` để dò đúng bảng mã.
        "device_encoding": str(data.get("device_encoding") or DEFAULT_DEVICE_ENCODING).strip(),
        "cloud_url": str(data["cloud_url"]).strip(),
        "push_secret": str(data["push_secret"]).strip(),
        "interval_sec": max(60, int(data.get("interval_sec") or DEFAULT_INTERVAL_SEC)),
        "request_timeout_sec": int(data.get("request_timeout_sec") or DEFAULT_REQUEST_TIMEOUT_SEC),
        "batch_size": max(1, int(data.get("batch_size") or DEFAULT_BATCH_SIZE)),
        # 0 = đẩy toàn bộ log trên máy. Xem _prioritize() vì sao cần giới hạn.
        "push_days": max(0, int(data.get("push_days") or DEFAULT_PUSH_DAYS)),
        # Từ máy chấm công thứ hai trở đi BẮT BUỘC có: CRM nhận người theo mã trên
        # máy, không biết mã đến từ máy nào.
        "code_prefix": str(data.get("code_prefix") or "").strip(),
    }


def _prioritize(records: list[dict[str, Any]], push_days: int, now: datetime) -> list[dict[str, Any]]:
    """Sắp log MỚI NHẤT TRƯỚC, và (tuỳ chọn) bỏ phần quá cũ.

    Vì sao bắt buộc: giao thức thiết bị không lọc được theo thời gian nên mỗi lượt
    chạy đọc TOÀN BỘ log — tháng 2 tới tháng 8 là cỡ 25–30 nghìn bản ghi, tức 50–60
    lô. Đẩy theo thứ tự cũ→mới thì lượt chạy nào cũng nướng thời gian vào log cũ
    (server đã có sẵn) và phần CUỐI log — chính là hôm nay — không bao giờ tới lượt.

    Đúng chuyện đã xảy ra 15–17/08/2026: bảng công cả công ty đứng ở 14/08 08:54,
    trong khi lượt đẩy sáng 17/08 vẫn chèn 162 dòng mới nhưng toàn của tháng 2–5.

    Mới-nhất-trước sửa gốc vấn đề: lượt quẹt hôm nay nằm ở lô số 1, lô cũ có bị cắt
    giữa đường cũng chỉ chậm phần backfill lịch sử. ``push_days`` cắt hẳn phần quá
    cũ để lượt chạy ngắn lại — chỉ nên đặt sau khi đã backfill xong lịch sử.
    """
    def _key(rec: dict[str, Any]) -> str:
        return str(rec.get("punch_time") or "")

    ordered = sorted(records, key=_key, reverse=True)
    if not push_days:
        return ordered
    # So sánh trên chuỗi ISO: cùng định dạng nên so chuỗi = so thời gian, và khỏi
    # phải parse lại 30 nghìn timestamp mỗi lượt.
    cutoff = (now - timedelta(days=push_days)).isoformat()
    return [r for r in ordered if _key(r) >= cutoff]


def _make_zk(ZK, cfg: dict[str, Any], encoding: str | None = None):
    """Dựng đối tượng ZK. ``encoding`` để None = lấy từ cấu hình.

    pyzk cũ (<0.9) chưa có tham số ``encoding`` — bắt TypeError rồi gọi lại không
    kèm tham số, vì thà mất tên còn hơn agent không chạy được.
    """
    kwargs = {
        "port": cfg["device_port"],
        "timeout": cfg["device_timeout"],
        "password": cfg["comm_password"],
        "force_udp": False,
        "ommit_ping": False,
    }
    try:
        return ZK(cfg["device_ip"], encoding=encoding or cfg["device_encoding"], **kwargs)
    except TypeError:
        logger.warning("pyzk trên máy này chưa hỗ trợ chọn bảng mã — dùng mặc định của thư viện.")
        return ZK(cfg["device_ip"], **kwargs)


def clean_device_name(raw: Any, emp_code: str) -> str | None:
    """Tên khai trên máy, đã lọc rác. Trả None nếu không còn gì đọc được.

    Trả None thay vì chuỗi rác là CÓ CHỦ Ý: server dùng ``coalesce`` nên None sẽ
    giữ nguyên tên cũ đã lưu, còn chuỗi rác thì ghi đè lên tên đúng. Ngoài ra bảng
    công để trống tên còn đọc được là "chưa khai", chứ hiện "\\x96" thì HCNS tưởng
    dữ liệu hỏng.
    """
    name = str(raw or "").strip()
    # pyzk đặt tên giả "NN-<user_id>" cho nhân viên chưa khai tên trên máy.
    if not name or name == f"NN-{emp_code}":
        return None
    # Sai bảng mã thì LOẠI CẢ TÊN, không vớt phần đọc được: "N�guy�n" mà gột thành
    # "Nguyn" sẽ trông như một cái tên thật và ghi đè lên tên đúng đang lưu, trong
    # khi None thì server giữ nguyên tên cũ (coalesce) và HCNS biết là chưa khai.
    if any(ch == "�" or (not ch.isprintable() and not ch.isspace()) for ch in name):
        return None
    # Không có lấy một chữ cái thì đó là rác, không phải tên.
    if not any(ch.isalpha() for ch in name):
        return None
    return name


def fetch_from_device(
    cfg: dict[str, Any], lock: bool = True,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Đọc TOÀN BỘ log chấm công + danh sách nhân viên đang lưu trên máy —
    giao thức thiết bị không hỗ trợ lọc theo khoảng thời gian, dedupe là việc
    của server (cặp emp_code+punch_time), giống hệt
    backend/integrations/zkteco_device.py.

    Log quẹt CHỈ có mã nhân viên; tên nằm ở bảng user riêng của thiết bị nên
    phải đọc thêm ``get_users()`` — đọc luôn trong cùng kết nối.

    Trả ``(records, users)``.
    """
    try:
        from zk import ZK
    except ImportError as exc:
        raise AgentError(
            "Thiếu thư viện pyzk — cài bằng: pip install -r requirements.txt"
        ) from exc

    zk = _make_zk(ZK, cfg)
    try:
        conn = zk.connect()
    except Exception as exc:  # pyzk ném nhiều loại exception tuỳ lỗi mạng/timeout
        raise AgentError(f"Không kết nối được máy chấm công {cfg['device_ip']}:{cfg['device_port']} — {exc}") from exc

    try:
        try:
            if lock:
                conn.disable_device()
        except Exception:  # noqa: BLE001
            logger.warning("Không khoá được máy trước khi đọc — vẫn tiếp tục đọc.")
        try:
            records = conn.get_attendance() or []
            # Thiếu danh sách tên KHÔNG được làm hỏng cả lượt đồng bộ — log quẹt
            # mới là dữ liệu chính, tên chỉ để hiển thị cho dễ đọc.
            try:
                device_users = conn.get_users() or []
            except Exception as exc:  # noqa: BLE001
                logger.warning("Đọc danh sách nhân viên trên máy thất bại (bỏ qua tên): %s", exc)
                device_users = []
        finally:
            try:
                if lock:
                    conn.enable_device()
            except Exception:  # noqa: BLE001
                logger.warning("Không mở khoá lại được máy sau khi đọc.")
    except Exception as exc:
        raise AgentError(f"Đọc dữ liệu chấm công thất bại: {exc}") from exc
    finally:
        conn.disconnect()

    out: list[dict[str, Any]] = []
    for r in records:
        emp_code = str(getattr(r, "user_id", "") or "").strip()
        ts = getattr(r, "timestamp", None)
        if not emp_code or not isinstance(ts, datetime):
            continue
        status = getattr(r, "status", None)
        out.append({
            "emp_code": cfg["code_prefix"] + emp_code,
            "punch_time": ts.isoformat(),
            "punch_state": str(status) if status is not None else None,
            "verify_type": getattr(r, "punch", None),
        })

    users_out: list[dict[str, Any]] = []
    for u in device_users:
        emp_code = str(getattr(u, "user_id", "") or "").strip()
        if not emp_code:
            continue
        users_out.append({
            "emp_code": cfg["code_prefix"] + emp_code,
            "name": clean_device_name(getattr(u, "name", ""), emp_code),
        })

    unnamed = sum(1 for u in users_out if not u["name"])
    if users_out and unnamed > len(users_out) // 2:
        logger.warning(
            "%d/%d mã trên máy không đọc được tên — nhiều khả năng SAI BẢNG MÃ. "
            "Chạy `python zk_local_agent.py --probe-names` để dò rồi đặt \"device_encoding\" trong config.json.",
            unnamed, len(users_out),
        )

    return out, users_out


def probe_names(cfg: dict[str, Any], limit: int = 15) -> int:
    """In thử tên nhân viên đọc theo từng bảng mã để chọn cái đúng.

    Không đẩy gì lên server, không sửa gì trên máy — chỉ đọc danh sách user. Dùng
    khi bảng công trống tên: nhìn cột nào ra tiếng Việt có dấu đọc được thì đặt
    bảng mã đó vào ``device_encoding``.
    """
    try:
        from zk import ZK
    except ImportError as exc:
        raise AgentError("Thiếu thư viện pyzk — cài bằng: pip install -r requirements.txt") from exc

    by_encoding: dict[str, dict[str, str | None]] = {}
    codes: list[str] = []
    for enc in PROBE_ENCODINGS:
        try:
            conn = _make_zk(ZK, cfg, encoding=enc).connect()
        except Exception as exc:  # noqa: BLE001 — pyzk ném nhiều loại tuỳ lỗi mạng
            logger.warning("Bảng mã %s: không kết nối được (%s)", enc, exc)
            continue
        try:
            users = conn.get_users() or []
        except Exception as exc:  # noqa: BLE001
            logger.warning("Bảng mã %s: đọc danh sách nhân viên thất bại (%s)", enc, exc)
            users = []
        finally:
            with suppress(Exception):
                conn.disconnect()

        table = {}
        for u in users:
            code = str(getattr(u, "user_id", "") or "").strip()
            if code:
                table[code] = clean_device_name(getattr(u, "name", ""), code)
        by_encoding[enc] = table
        if not codes:
            codes = sorted(table, key=lambda c: (len(c), c))

    if not by_encoding:
        logger.error("Không đọc được danh sách nhân viên với bất kỳ bảng mã nào.")
        return 2

    print("\nSố mã đọc RA TÊN theo từng bảng mã (cao hơn = nhiều khả năng đúng hơn):")
    for enc, table in by_encoding.items():
        named = sum(1 for v in table.values() if v)
        print(f"  {enc:<10} {named:>4}/{len(table)}")

    print(f"\n{limit} mã đầu tiên:")
    header = f"  {'mã':>8}  " + "  ".join(f"{e:<24}" for e in by_encoding)
    print(header)
    print("  " + "-" * (len(header) - 2))
    for code in codes[:limit]:
        cells = "  ".join(f"{(by_encoding[e].get(code) or '—')[:24]:<24}" for e in by_encoding)
        print(f"  {code:>8}  {cells}")
    print('\nChọn cột đọc được tiếng Việt rồi thêm vào config.json:  "device_encoding": "UTF-16-LE"')
    return 0


def dry_run(cfg: dict[str, Any], limit: int = 20) -> int:
    """Đọc log và in ra để kiểm trước khi đấu vào CRM.

    Không gửi gì lên server và không khoá máy, nên chạy được cả trong giờ chấm công.
    """
    records, users = fetch_from_device(cfg, lock=False)
    records = _prioritize(records, 0, datetime.now())
    names = {u["emp_code"]: u["name"] for u in users}
    named = sum(1 for v in names.values() if v)
    print(f"Máy {cfg['device_ip']}: {len(records)} lượt quẹt, {len(users)} mã ({named} có tên)")
    print(f"{limit} lượt mới nhất (CHƯA gửi lên CRM):")
    for rec in records[:limit]:
        print(f"  {rec['punch_time']}  {rec['emp_code']:>10}  {names.get(rec['emp_code']) or '—'}")
    return 0


def _headers(cfg: dict[str, Any]) -> dict[str, str]:
    return {
        "Authorization": f"Bearer {cfg['push_secret']}",
        "Content-Type": "application/json",
    }


def _agent_info(cfg: dict[str, Any], device_error: str | None = None) -> dict[str, Any]:
    """Khối ``agent`` gửi kèm mỗi lượt đẩy — server dùng để tính trạng thái agent
    (còn chạy / chậm / đã ngắt / không đọc được máy). Server bản cũ bỏ qua khối này."""
    info: dict[str, Any] = {
        "interval_sec": cfg["interval_sec"],
        "version": AGENT_VERSION,
        "host": socket.gethostname(),
        # "once" = chạy qua Task Scheduler: chu kỳ THẬT là lịch của Task, agent không
        # tự biết — ``interval_sec`` phải được đặt bằng đúng lịch đó (README). Khai ra
        # để màn CRM nói rõ chu kỳ đang tính theo đâu, thay vì báo «không nhận dữ
        # liệu» giả khi Task chạy thưa hơn config.
        "mode": cfg.get("mode") or "loop",
    }
    if device_error:
        info["device_error"] = device_error
    return info


def send_heartbeat(cfg: dict[str, Any], device_error: str) -> None:
    """Báo lên server «agent vẫn chạy nhưng KHÔNG đọc được máy chấm công».

    Không có nhịp này thì server chỉ thấy im lặng — không phân biệt nổi agent chết
    (máy văn phòng tắt, script dừng) với máy chấm công mất mạng / đổi IP. Hai việc
    đó hai người khác nhau đi xử lý. Lỗi gửi nhịp chỉ ghi log, không làm hỏng lượt.
    """
    try:
        resp = requests.post(
            cfg["cloud_url"],
            headers=_headers(cfg),
            json={"records": [], "agent": _agent_info(cfg, device_error)},
            timeout=cfg["request_timeout_sec"],
        )
        if not resp.ok:
            logger.warning("Gửi nhịp báo lỗi máy chấm công bị từ chối (status %s)", resp.status_code)
    except requests.exceptions.RequestException as exc:
        logger.warning("Không gửi được nhịp báo lỗi máy chấm công lên server: %s", exc)


def push_to_cloud(
    cfg: dict[str, Any],
    records: list[dict[str, Any]],
    device_users: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Đẩy log lên server cloud, chia batch để tránh payload/timeout quá lớn
    khi máy tích log lâu ngày (hàng chục nghìn bản ghi).

    Một batch timeout ở tầng reverse-proxy (Caddy) KHÔNG có nghĩa là backend
    xử lý thất bại — server có thể vẫn lưu xong sau khi client đã bỏ cuộc chờ.
    Vì dedupe ở server là idempotent (ON CONFLICT DO NOTHING theo emp_code+
    punch_time), batch lỗi được LOG CẢNH BÁO rồi bỏ qua để chạy tiếp batch sau,
    thay vì huỷ cả lượt đồng bộ — lượt chạy kế tiếp (hoặc Task Scheduler 5 phút
    sau) sẽ tự bù batch còn thiếu, không mất dữ liệu, không tạo dữ liệu trùng.
    """
    headers = _headers(cfg)
    totals = {"fetched": 0, "saved": 0, "recomputed_pairs": 0, "device_users": 0}
    batch_size = cfg["batch_size"]
    batch_count = max(1, -(-len(records) // batch_size))
    failed_batches = 0

    with requests.Session() as session:
        for i, start in enumerate(range(0, len(records), batch_size) or [0], start=1):
            batch = records[start:start + batch_size]
            # Danh sách tên là của cả máy, không theo batch — gửi kèm batch đầu
            # để khỏi lặp lại hàng chục lần khi log nhiều.
            payload_body: dict[str, Any] = {"records": batch, "agent": _agent_info(cfg)}
            if i == 1 and device_users:
                payload_body["users"] = device_users
            try:
                resp = session.post(
                    cfg["cloud_url"],
                    headers=headers,
                    json=payload_body,
                    timeout=cfg["request_timeout_sec"],
                )
                payload = resp.json()
                if not resp.ok or not payload.get("ok"):
                    raise AgentError(f"Server từ chối (status {resp.status_code}): {payload.get('error') or payload}")
            except (requests.exceptions.RequestException, ValueError, AgentError) as exc:
                failed_batches += 1
                logger.warning(
                    "Batch %d/%d (%d bản ghi) lỗi — bỏ qua, sẽ tự bù ở lượt sau: %s",
                    i, batch_count, len(batch), exc,
                )
                continue

            for key in totals:
                totals[key] += int(payload.get(key) or 0)

    if failed_batches:
        logger.warning("%d/%d batch lỗi trong lượt này — %d bản ghi có thể chưa lưu, sẽ tự bù ở lượt sau.",
                        failed_batches, batch_count, failed_batches * batch_size)

    return totals


def run_once(cfg: dict[str, Any]) -> None:
    logger.info("Đọc log từ máy chấm công %s:%s ...", cfg["device_ip"], cfg["device_port"])
    try:
        records, device_users = fetch_from_device(cfg)
    except AgentError as exc:
        send_heartbeat(cfg, str(exc))
        raise
    named = sum(1 for u in device_users if u.get("name"))
    on_device = len(records)
    records = _prioritize(records, cfg["push_days"], datetime.now())
    logger.info(
        "Đọc được %d bản ghi + %d nhân viên (%d có tên) trên máy; đẩy %d bản ghi "
        "(mới nhất trước%s) lên %s ...",
        on_device, len(device_users), named, len(records),
        f", chỉ {cfg['push_days']} ngày gần nhất" if cfg["push_days"] else "",
        cfg["cloud_url"],
    )
    if records:
        logger.info("Lượt quẹt mới nhất trên máy: %s | cũ nhất trong lô: %s",
                    records[0].get("punch_time"), records[-1].get("punch_time"))
    if not records and not device_users:
        logger.info("Không có bản ghi nào — bỏ qua đẩy lên.")
        return
    result = push_to_cloud(cfg, records, device_users)
    logger.info(
        "Đồng bộ xong: máy có %d bản ghi, server lưu mới %d, cập nhật %d tên nhân viên, tính lại %d ngày công",
        result["fetched"], result["saved"], result["device_users"], result["recomputed_pairs"],
    )


def main() -> int:
    # Console Windows mặc định cp1252 KHÔNG in được tiếng Việt: mọi dòng log có dấu
    # ném UnicodeEncodeError, logging in ra một khối traceback thay cho nội dung thật.
    # Đó là lý do sự cố 15–17/08/2026 im lặng suốt 3 ngày — người vận hành mở log ra
    # chỉ thấy traceback encoding, không thấy được agent đang đẩy phần log nào.
    #
    # Phải đặt TRƯỚC parse_args(): `--help` in mô tả tiếng Việt rồi thoát ngay trong
    # parse_args, chuyển bảng mã sau đó là quá muộn (chính `--help` sẽ nổ traceback).
    with suppress(Exception):  # Python < 3.7 hoặc stdout đã bị thay thế
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, default=DEFAULT_CONFIG_FILE, help="Đường dẫn file config.json")
    parser.add_argument("--once", action="store_true", help="Chạy đúng 1 lần rồi thoát (khuyến nghị dùng với Task Scheduler)")
    parser.add_argument(
        "--days", type=int, default=None,
        help="Chỉ đẩy log N ngày gần nhất (đè push_days trong config). Dùng để lấy "
             "gấp dữ liệu mấy hôm nay khi log trên máy đã tích quá dài, vd --days 7",
    )
    parser.add_argument(
        "--probe-names", action="store_true",
        help="Chỉ ĐỌC và in thử tên nhân viên theo nhiều bảng mã rồi thoát (không đẩy "
             "gì lên server). Dùng khi bảng công bị trống cột Họ tên.",
    )
    parser.add_argument(
        "--dry-run", action="store_true",
        help="Chỉ ĐỌC log và in ra rồi thoát: không gửi lên server, không khoá máy.",
    )
    args = parser.parse_args()

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [zk-local-agent] %(levelname)s %(message)s",
        stream=sys.stdout,
    )

    try:
        cfg = load_config(args.config)
    except AgentConfigError as exc:
        logger.error("%s", exc)
        return 1

    if args.days is not None:
        cfg["push_days"] = max(0, args.days)

    if args.probe_names:
        try:
            return probe_names(cfg)
        except AgentError as exc:
            logger.error("%s", exc)
            return 1

    if args.dry_run:
        try:
            return dry_run(cfg)
        except AgentError as exc:
            logger.error("%s", exc)
            return 1

    if args.once:
        cfg["mode"] = "once"
        try:
            run_once(cfg)
        except AgentError as exc:
            logger.error("%s", exc)
            return 1
        return 0

    logger.info("ZK local agent khởi động (đồng bộ mỗi %ss, Ctrl+C để dừng)", cfg["interval_sec"])
    while True:
        try:
            run_once(cfg)
        except AgentError as exc:
            logger.error("%s", exc)
        except Exception:
            logger.exception("Lỗi không lường trước")
        time.sleep(cfg["interval_sec"])


if __name__ == "__main__":
    raise SystemExit(main())
