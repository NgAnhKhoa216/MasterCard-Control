"""Kiểm thử tạo/nâng cấp cấu trúc database trên PostgreSQL thật (cluster tạm)."""
import itertools
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from alembic import command
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from app import config, database, schema
from pg_cluster import TempCluster

APP_USER = "qlct_app"
APP_PASSWORD = "qlct-test-app"
cluster = None
tmpdir = None
env_patch = None
_db_counter = itertools.count(1)


def setUpModule():
    global cluster, tmpdir, env_patch
    cluster = TempCluster().start()
    cluster.admin(f"CREATE ROLE {APP_USER} LOGIN PASSWORD '{APP_PASSWORD}'")
    tmpdir = tempfile.TemporaryDirectory()
    pgpass = cluster.write_pgpass(APP_USER, APP_PASSWORD, Path(tmpdir.name) / "pgpass")
    env_patch = mock.patch.dict(os.environ, {"PGPASSFILE": str(pgpass)})
    env_patch.start()


def tearDownModule():
    env_patch.stop()
    cluster.stop()
    tmpdir.cleanup()


class SchemaTests(unittest.TestCase):
    def setUp(self):
        # Mỗi test một database trống riêng, chủ sở hữu là user của ứng dụng (không phải superuser)
        name = f"qlct_schema_{next(_db_counter)}"
        cluster.admin(f"CREATE DATABASE {name} OWNER {APP_USER} ENCODING 'UTF8'")
        self.engine = database.make_engine(config.DbSettings(port=cluster.port, dbname=name, user=APP_USER))

    def tearDown(self):
        self.engine.dispose()

    def scalar(self, sql, **params):
        with self.engine.connect() as c:
            return c.execute(text(sql), params).scalar()

    def columns(self, table):
        with self.engine.connect() as c:
            rows = c.execute(text(
                "SELECT column_name, data_type, is_identity, identity_generation "
                "FROM information_schema.columns WHERE table_name = :t"), {"t": table})
            return {r[0]: (r[1], r[2], r[3]) for r in rows}

    def test_empty_database_gets_schema(self):
        self.assertEqual(schema.schema_state(self.engine).code, schema.EMPTY)
        state = schema.ensure_schema(self.engine)
        self.assertEqual(state.code, schema.CURRENT)
        self.assertEqual(state.current, schema.head_revision())
        with self.engine.connect() as c:
            tables = {r[0] for r in c.execute(text(
                "SELECT tablename FROM pg_tables WHERE schemaname = 'public'"))}
        self.assertTrue(schema.APP_TABLES <= tables)

    def test_ensure_schema_is_idempotent(self):
        schema.ensure_schema(self.engine)
        self.assertEqual(schema.ensure_schema(self.engine).code, schema.CURRENT)
        self.assertEqual(self.scalar("SELECT count(*) FROM staff"), 3)

    def test_column_types(self):
        schema.ensure_schema(self.engine)
        tr = self.columns("transfers")
        self.assertEqual(tr["id"], ("bigint", "YES", "BY DEFAULT"))
        self.assertEqual(tr["ngay"][0], "date")
        self.assertEqual(tr["so_tien"][0], "bigint")
        self.assertEqual(tr["da_chuyen"][0], "boolean")
        self.assertEqual(self.columns("advances")["id"], ("bigint", "YES", "BY DEFAULT"))
        mc = self.columns("mastercard_days")
        for col in ("tong", "may_a", "may_g", "phi_phuc_vu"):
            self.assertEqual(mc[col][0], "bigint", col)
        self.assertEqual(mc["ngay"][0], "date")
        self.assertEqual(self.columns("daily_close")["doanh_thu"][0], "bigint")
        cc = self.columns("cash_counts")
        self.assertEqual((cc["ngay"][0], cc["menh_gia"][0], cc["so_luong"][0]), ("date", "bigint", "bigint"))

    def test_seeds_special_codes(self):
        schema.ensure_schema(self.engine)
        with self.engine.connect() as c:
            rows = set(c.execute(text("SELECT ma_key, ma, loai FROM staff")).all())
        self.assertEqual(rows, {
            ("chuyển vat", "Chuyển VAT", "vat"),
            ("trung sơn - cn10", "Trung Sơn - CN10", "coc"),
            ("cakhuya ts-cn10", "CaKhuya TS-CN10", "sau24h"),
        })

    def test_constraints(self):
        schema.ensure_schema(self.engine)
        with self.assertRaises(IntegrityError):
            with self.engine.begin() as c:
                c.execute(text("INSERT INTO transfers (ngay, so_tien) VALUES ('2026-12-01', 0)"))
        with self.assertRaises(IntegrityError):
            with self.engine.begin() as c:
                c.execute(text("INSERT INTO staff (ma_key, ma, loai) VALUES ('x', 'X', 'khac')"))

    def test_keeps_explicit_ids_and_defaults(self):
        # Cần cho bước chuyển dữ liệu: ghi được ID cũ, các cột mặc định đúng như SQLite
        schema.ensure_schema(self.engine)
        with self.engine.begin() as c:
            c.execute(text("INSERT INTO transfers (id, ngay, so_tien) VALUES (9964, '2026-12-01', 3000)"))
            row = c.execute(text("SELECT da_chuyen FROM transfers WHERE id = 9964")).one()
            c.execute(text("INSERT INTO mastercard_days (ngay) VALUES ('2026-12-01')"))
            mc = c.execute(text("SELECT tong, may_a, may_g, phi_phuc_vu FROM mastercard_days")).one()
        self.assertIs(row[0], False)
        self.assertEqual(tuple(mc), (0, 0, 0, 0))

    def test_staff_match_is_case_insensitive_with_vietnamese(self):
        # Cùng phép so khớp services.py đang dùng: staff.ma_key = lower(trim(transfers.nhan_vien))
        schema.ensure_schema(self.engine)
        with self.engine.begin() as c:
            c.execute(text("INSERT INTO transfers (ngay, so_tien, nhan_vien) "
                           "VALUES ('2026-12-01', 500, '  TRUNG SƠN - cn10 ')"))
            loai = c.execute(text("SELECT s.loai FROM transfers t "
                                  "LEFT JOIN staff s ON s.ma_key = lower(trim(t.nhan_vien))")).scalar()
        self.assertEqual(loai, "coc")

    def test_unmanaged_database_is_left_alone(self):
        with self.engine.begin() as c:
            c.execute(text("CREATE TABLE staff (ma_key text PRIMARY KEY)"))
        state = schema.ensure_schema(self.engine)
        self.assertEqual(state.code, schema.UNMANAGED)
        self.assertIsNone(self.scalar("SELECT to_regclass('public.alembic_version')"))
        self.assertIsNone(self.scalar("SELECT to_regclass('public.transfers')"))

    def test_newer_database_is_left_alone(self):
        schema.ensure_schema(self.engine)
        with self.engine.begin() as c:
            c.execute(text("UPDATE alembic_version SET version_num = '9999_tuong_lai'"))
        state = schema.ensure_schema(self.engine)
        self.assertEqual(state.code, schema.NEWER)
        self.assertEqual(self.scalar("SELECT version_num FROM alembic_version"), "9999_tuong_lai")

    def test_outdated_database_is_not_upgraded_automatically(self):
        schema.ensure_schema(self.engine)
        fake_script = mock.Mock()
        fake_script.get_current_head.return_value = "0002"
        fake_script.get_revision.return_value = object()
        with mock.patch.object(schema, "_script", return_value=fake_script), \
                mock.patch.object(schema, "upgrade_to_head") as upgrade:
            state = schema.ensure_schema(self.engine)
        self.assertEqual(state.code, schema.OUTDATED)
        upgrade.assert_not_called()

    def test_downgrade_is_refused_and_keeps_tables(self):
        schema.ensure_schema(self.engine)
        with self.assertRaises(NotImplementedError):
            with self.engine.begin() as c:
                command.downgrade(schema._config(c), "base")
        self.assertEqual(self.scalar("SELECT count(*) FROM staff"), 3)


if __name__ == "__main__":
    unittest.main()
