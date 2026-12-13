"""Kiểm thử đọc cấu hình kết nối PostgreSQL."""
import tempfile
import unittest
from pathlib import Path

import pg_cluster  # noqa: F401 - tách môi trường (không đọc cấu hình/pgpass thật)
from app import config


class DbSettingsTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.ini = Path(self.tmp.name) / "config.ini"

    def tearDown(self):
        self.tmp.cleanup()

    def write(self, text):
        self.ini.write_text(text, encoding="utf-8")

    def test_defaults_without_file(self):
        s = config.load_db_settings(self.ini, env={})
        self.assertEqual(s, config.DbSettings("127.0.0.1", 5432, "quan_ly_chuyen_tien", "qlct_app"))

    def test_reads_ini(self):
        self.write("[database]\nhost = localhost\nport = 5433\ndbname = ql_test\nuser = nv\n")
        s = config.load_db_settings(self.ini, env={})
        self.assertEqual((s.host, s.port, s.dbname, s.user), ("localhost", 5433, "ql_test", "nv"))

    def test_reads_ini_with_bom(self):
        self.ini.write_bytes("\ufeff[database]\nport = 5433\n".encode("utf-8"))
        self.assertEqual(config.load_db_settings(self.ini, env={}).port, 5433)

    def test_default_path_uses_given_env(self):
        key = "APPDATA" if config.os.name == "nt" else "XDG_CONFIG_HOME"
        (Path(self.tmp.name) / config.APP_NAME).mkdir()
        (Path(self.tmp.name) / config.APP_NAME / "config.ini").write_text("[database]\nport = 5999\n")
        self.assertEqual(config.load_db_settings(env={key: self.tmp.name}).port, 5999)

    def test_env_overrides_ini(self):
        self.write("[database]\nport = 5433\n")
        s = config.load_db_settings(self.ini, env={"QLCT_DB_PORT": "6000", "QLCT_DB_USER": "x"})
        self.assertEqual((s.port, s.user), (6000, "x"))

    def test_rejects_remote_host(self):
        self.write("[database]\nhost = 10.0.0.5\n")
        with self.assertRaises(config.ConfigError):
            config.load_db_settings(self.ini, env={})
        with self.assertRaises(config.ConfigError):
            config.load_db_settings(self.ini, env={"QLCT_DB_HOST": "db.example.com"})

    def test_rejects_password_in_ini(self):
        self.write("[database]\npassword = secret\n")
        with self.assertRaises(config.ConfigError) as ctx:
            config.load_db_settings(self.ini, env={})
        self.assertNotIn("secret", str(ctx.exception))

    def test_rejects_bad_port(self):
        for port in ("abc", "0", "70000"):
            with self.assertRaises(config.ConfigError):
                config.load_db_settings(self.ini, env={"QLCT_DB_PORT": port})

    def test_pgpass_path_env(self):
        self.assertEqual(config.pgpass_path({"PGPASSFILE": "/x/p"}), Path("/x/p"))



class ToolAndBackupDirTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.ini = Path(self.tmp.name) / "config.ini"
        self.env = {"APPDATA": self.tmp.name, "XDG_CONFIG_HOME": self.tmp.name}

    def tearDown(self):
        self.tmp.cleanup()

    def test_defaults(self):
        self.assertIsNone(config.pg_bin_dir(self.ini, self.env))
        self.assertEqual(config.backup_dir(self.ini, self.env), config.config_dir(self.env) / "backups")

    def test_ini_then_env(self):
        self.ini.write_text("\ufeff[tools]\npg_bin = C:\\PostgreSQL\\18\\bin\n[backup]\ndir = D:\\Backup\n",
                            encoding="utf-8")
        self.assertEqual(config.pg_bin_dir(self.ini, self.env), Path("C:\\PostgreSQL\\18\\bin"))
        self.assertEqual(config.backup_dir(self.ini, self.env), Path("D:\\Backup"))
        env = dict(self.env, QLCT_PG_BIN="/opt/pg/bin", QLCT_BACKUP_DIR="/srv/bk")
        self.assertEqual(config.pg_bin_dir(self.ini, env), Path("/opt/pg/bin"))
        self.assertEqual(config.backup_dir(self.ini, env), Path("/srv/bk"))


if __name__ == "__main__":
    unittest.main()
