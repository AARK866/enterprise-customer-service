"""Optional non-destructive demo: add three SLA tickets to TENANT-DEMO."""
from datetime import timedelta

from app.core.config import settings
from app.db.database import connect
from app.db.schema import init_schema
from app.services.sla_service import utc_now


def add_sla_demo():
    if not settings.mock_mode:
        raise RuntimeError("This script is only for MOCK_MODE=true.")
    init_schema()
    with connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        if not conn.execute(
            "SELECT 1 FROM customers WHERE id=? AND tenant_id=?", ("U1001", "TENANT-DEMO")
        ).fetchone():
            raise RuntimeError("Demo customer U1001 not found. Use an initialized demo database.")
        now = utc_now()
        created = 0
        for suffix, minutes, priority, description in [
            ("OVERDUE", -5, "P3", "SLA 演示：已经超时的工单"),
            ("WARNING", 5, "P2", "SLA 演示：即将超时的工单"),
            ("NORMAL", 60, "P1", "SLA 演示：正常工单"),
        ]:
            cur = conn.execute(
                """INSERT INTO tickets
                   (id,tenant_id,user_id,category,priority,status,description,assigned_group,sla_due_at,source)
                   VALUES(?,?,?,?,?,?,?,?,?,?) ON CONFLICT(id) DO NOTHING""",
                ("SLA-DEMO-" + suffix, "TENANT-DEMO", "U1001", "after_sales", priority, "open",
                 description, "customer_service", (now + timedelta(minutes=minutes)).astimezone()
                 .replace(tzinfo=None).isoformat(timespec="seconds"), "sla_demo"),
            )
            created += cur.rowcount
    print(f"Created {created} SLA demo tickets; existing tickets were unchanged.")
    return created


if __name__ == "__main__":
    add_sla_demo()
