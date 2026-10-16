"""Lightweight schema patches for existing deployments."""

from sqlalchemy import text
from sqlalchemy.engine import Engine


def apply_patches(engine: Engine) -> None:
    patches = [
        "ALTER TABLE broker_orders ADD COLUMN IF NOT EXISTS execution_mode VARCHAR(16) DEFAULT 'live'",
        "CREATE INDEX IF NOT EXISTS ix_broker_orders_execution_mode ON broker_orders (execution_mode)",
        "ALTER TABLE users ADD COLUMN IF NOT EXISTS allowed_pages TEXT",
        "ALTER TABLE broker_credentials ADD COLUMN IF NOT EXISTS encrypted_extras TEXT",
    ]
    # Avoid hanging service startup forever when another session holds a relation lock
    # (idle-in-transaction can block ALTER TABLE and take auth offline).
    for statement in patches:
        try:
            with engine.begin() as conn:
                conn.execute(text("SET LOCAL lock_timeout = '5s'"))
                conn.execute(text(statement))
        except Exception:
            # Patch can retry on next boot; do not block login/API.
            continue
