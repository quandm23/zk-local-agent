import json
import sys
import tempfile
import types
import unittest
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import zk_local_agent as agent


class FakeConn:
    def __init__(self):
        self.calls = []

    def disable_device(self):
        self.calls.append("disable")

    def enable_device(self):
        self.calls.append("enable")

    def disconnect(self):
        self.calls.append("disconnect")

    def get_attendance(self):
        return [SimpleNamespace(user_id="15", timestamp=datetime(2026, 12, 8, 8, 30), status=1, punch=0)]

    def get_users(self):
        return [SimpleNamespace(user_id="15", name="An"), SimpleNamespace(user_id="16", name="NN-16")]


def fake_zk_module(conn):
    """Thay thư viện pyzk — test không được chạm máy chấm công thật."""
    module = types.ModuleType("zk")
    module.ZK = lambda *a, **k: SimpleNamespace(connect=lambda: conn)
    return mock.patch.dict(sys.modules, {"zk": module})


def config(**extra):
    data = {"device_ip": "10.0.0.5", "cloud_url": "https://example.invalid/push", "push_secret": "test"}
    data.update(extra)
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder) / "config.json"
        path.write_text(json.dumps(data), encoding="utf-8")
        return agent.load_config(path)


class CodePrefixTest(unittest.TestCase):
    def test_prefix_is_added_to_punches_and_users(self):
        with fake_zk_module(FakeConn()):
            records, users = agent.fetch_from_device(config(code_prefix="M2-"))
        self.assertEqual([r["emp_code"] for r in records], ["M2-15"])
        self.assertEqual([u["emp_code"] for u in users], ["M2-15", "M2-16"])
        # Tên giả "NN-<mã gốc>" vẫn phải bị lọc sau khi thêm tiền tố.
        self.assertEqual([u["name"] for u in users], ["An", None])

    def test_codes_are_unchanged_without_prefix(self):
        with fake_zk_module(FakeConn()):
            records, _ = agent.fetch_from_device(config())
        self.assertEqual(records[0]["emp_code"], "15")


class DryRunTest(unittest.TestCase):
    def test_dry_run_neither_locks_device_nor_calls_server(self):
        conn = FakeConn()
        with fake_zk_module(conn), mock.patch.object(agent.requests, "post") as post, \
                mock.patch.object(agent.requests, "Session") as session, \
                mock.patch("builtins.print") as printed:
            agent.dry_run(config(code_prefix="M2-"))
        self.assertEqual(conn.calls, ["disconnect"])
        post.assert_not_called()
        session.assert_not_called()
        output = "\n".join(str(c.args[0]) for c in printed.call_args_list if c.args)
        self.assertIn("M2-15", output)
        self.assertIn("2026-12-08T08:30:00", output)

    def test_normal_read_still_locks_and_unlocks_device(self):
        conn = FakeConn()
        with fake_zk_module(conn):
            agent.fetch_from_device(config())
        self.assertEqual(conn.calls, ["disable", "enable", "disconnect"])


if __name__ == "__main__":
    unittest.main()
