import logging
import time

from app.db.schema import init_schema
from app.services.sla_service import scan_all_tenants
from app.services.tasking import claim_next_task, update_task
from app.workflow.service_graph import process_task, resume_after_approval

SLA_SCAN_INTERVAL_SECONDS = 60
logger = logging.getLogger(__name__)


def run_once():
    task=claim_next_task()
    if not task:return False
    try:
        if task['status']=='running' and task['current_step']=='approval_resume': resume_after_approval(task)
        else: process_task(task)
    except Exception as e:
        update_task(task['id'],status='failed',current_step='failed',error=str(e)); print('task failed',task['id'],e)
    return True


def run_forever():
    """Scan at startup and every 60 seconds between normal task executions."""
    init_schema()
    next_scan = time.monotonic()
    print('worker started')
    while True:
        if time.monotonic() >= next_scan:
            try:
                scan_all_tenants()
            except Exception:
                logger.exception("SLA scan failed; retry at next interval")
            finally:
                next_scan = time.monotonic() + SLA_SCAN_INTERVAL_SECONDS
        if not run_once():
            time.sleep(0.6)


if __name__ == '__main__':
    run_forever()
