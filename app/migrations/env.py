"""Môi trường Alembic.

Ứng dụng gọi migration qua app.schema (truyền sẵn kết nối vào config.attributes["connection"]).
Khi dùng lệnh `alembic` thủ công, kết nối lấy từ config.ini/biến môi trường như ứng dụng
(mật khẩu đọc từ pgpass.conf), không bao giờ lấy từ alembic.ini.
"""
from alembic import context

config = context.config


def run_migrations(connection):
    context.configure(connection=connection, target_metadata=None, transaction_per_migration=True)
    with context.begin_transaction():
        context.run_migrations()


connection = config.attributes.get("connection")
if connection is not None:
    run_migrations(connection)
else:
    from app import config as app_config
    from app import database

    engine = database.make_engine(app_config.load_db_settings())
    try:
        with engine.connect() as conn:
            run_migrations(conn)
            conn.commit()
    finally:
        engine.dispose()
