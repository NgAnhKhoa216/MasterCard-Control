"""Phase 8: test không bao giờ chạm cấu hình, mật khẩu, sao lưu hay database thật của máy."""
import os
import unittest
from pathlib import Path

import pg_cluster  # noqa: F401 - import là tách môi trường
from app import config


def inside(path, root):
    return Path(path).resolve().is_relative_to(root.resolve())


class IsolationTests(unittest.TestCase):
    def test_paths_point_into_sandbox(self):
        root = pg_cluster.SANDBOX
        self.assertTrue(inside(config.config_dir(), root))
        self.assertTrue(inside(config.config_path(), root))
        self.assertTrue(inside(config.pgpass_path(), root))
        self.assertTrue(inside(config.backup_dir(), root))
        from app import embedded_pg
        self.assertTrue(inside(embedded_pg.data_root(), root))   # dữ liệu PostgreSQL tích hợp

    def test_no_libpq_or_app_overrides(self):
        for key in pg_cluster.LIBPQ_VARS:
            if key == "PGPASSFILE":
                self.assertTrue(inside(os.environ[key], pg_cluster.SANDBOX))
            else:
                self.assertNotIn(key, os.environ)
        self.assertFalse([k for k in os.environ if k.startswith("QLCT_DB_")])

    def test_every_test_module_isolates_first(self):
        # Cách ly chỉ có tác dụng khi pg_cluster được import trước mọi I/O. Bắt buộc mọi file test import nó
        # (trực tiếp, hoặc qua test_app — module này import pg_cluster) để file test mới không quên.
        here = Path(__file__).resolve().parent
        self.assertIn("from pg_cluster import", (here / "test_app.py").read_text(encoding="utf-8"))
        missing = []
        for f in sorted(here.glob("test_*.py")):
            src = f.read_text(encoding="utf-8")
            if not ("import pg_cluster" in src or "from pg_cluster import" in src
                    or "import test_app" in src or "from test_app import" in src):
                missing.append(f.name)
        self.assertEqual(missing, [])

    def test_missing_postgres_fails_instead_of_skipping_when_required(self):
        from unittest import mock
        with mock.patch.object(pg_cluster, "find_bindir", return_value=None):
            with mock.patch.dict(os.environ, {"QLCT_REQUIRE_PG": "1"}):
                with self.assertRaisesRegex(RuntimeError, "QLCT_REQUIRE_PG"):
                    pg_cluster.TempCluster()
            with mock.patch.dict(os.environ, {"QLCT_REQUIRE_PG": "0"}):
                with self.assertRaises(unittest.SkipTest):
                    pg_cluster.TempCluster()

    def test_require_flag_survives_isolation(self):
        from unittest import mock
        with mock.patch.dict(os.environ, {"QLCT_REQUIRE_PG": "1", "QLCT_DB_HOST": "may-that"}):
            pg_cluster.isolate_environment()
            self.assertEqual(os.environ.get("QLCT_REQUIRE_PG"), "1")
            self.assertNotIn("QLCT_DB_HOST", os.environ)

    def test_failed_start_leaves_no_temp_dir(self):
        # Trước đây: initdb/pg_ctl lỗi (ví dụ không mở được cổng, thiếu quyền) -> thư mục tạm bị bỏ lại
        from unittest import mock
        if pg_cluster.find_bindir() is None:
            self.skipTest("không có PostgreSQL")
        cluster = pg_cluster.TempCluster()
        real_run = cluster._run

        def failing_run(*args):
            if args[0] == "pg_ctl":
                raise RuntimeError("pg_ctl lỗi: giả lập")
            return real_run(*args)

        with mock.patch.object(cluster, "_run", side_effect=failing_run):
            with self.assertRaisesRegex(RuntimeError, "giả lập"):
                cluster.start()
        self.assertFalse(cluster.root.exists())

    def test_cluster_never_uses_default_port(self):
        # Cổng 5432 (PostgreSQL thật) bị bỏ qua kể cả khi hệ điều hành cấp đúng cổng đó
        from unittest import mock
        real_socket = pg_cluster.socket.socket
        ports = iter([5432, 5432, 40000])

        class FakeSocket:
            def __init__(self, *a):
                self.port = next(ports)

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def bind(self, addr):
                pass

            def getsockname(self):
                return ("127.0.0.1", self.port)

        with mock.patch.object(pg_cluster.socket, "socket", FakeSocket):
            self.assertEqual(pg_cluster.free_port(), 40000)
        self.assertIs(pg_cluster.socket.socket, real_socket)


if __name__ == "__main__":
    unittest.main()
