"""공유기 관리페이지를 주기적으로 읽어 기록하고 오늘 근태를 다시 계산하는 상주 프로그램.

실행: python -m app.collector   (systemd 서비스 deploy/attendance-collector.service)
"""
from __future__ import annotations

import logging
import time
from datetime import datetime, timedelta

from . import config
from .db import SessionLocal, init_db
from .iptime import RouterClient
from .service import (PresenceTracker, consented_devices, current_work_date, purge_old,
                      rebuild_all, store_dhcp_logs)

log = logging.getLogger("collector")


def poll_once(client: RouterClient, tracker: PresenceTracker, now: datetime) -> None:
    with SessionLocal() as s:
        devices = consented_devices(s)
        try:
            n_dhcp = store_dhcp_logs(s, client.fetch_syslog(), devices)
        except Exception:
            log.exception("시스템 로그 읽기 실패")
            n_dhcp = 0
        macs = client.fetch_station_macs()  # 실패하면 예외: 이번 주기는 접속 변화를 기록하지 않음
        joined, left = tracker.update(s, now, macs, devices)
        s.commit()
        log.info("접속 %d대, 새 DHCP %d줄, 들어옴 %d, 나감 %d", len(macs), n_dhcp, joined, left)


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    init_db()
    client = RouterClient(config.ROUTER)
    tracker = PresenceTracker()
    with SessionLocal() as s:
        tracker.restore(s)
    last_rebuild = last_purge = datetime.min
    while True:
        now = datetime.now().replace(microsecond=0)
        try:
            poll_once(client, tracker, now)
        except Exception:
            log.exception("공유기 읽기 실패, 다음 주기에 다시 시도")
            client.logged_in = False
        try:
            if now - last_rebuild >= timedelta(minutes=5):
                with SessionLocal() as s:
                    wd = current_work_date(now)
                    rebuild_all(s, wd, now)
                    # 새벽에 전날 퇴근 확정
                    if now - datetime.combine(wd, config.RULES.day_boundary) < timedelta(hours=1):
                        rebuild_all(s, wd - timedelta(days=1), now)
                    s.commit()
                last_rebuild = now
            if now - last_purge >= timedelta(hours=24):
                with SessionLocal() as s:
                    purge_old(s, now)
                    s.commit()
                last_purge = now
        except Exception:
            log.exception("근태 재계산 실패")
        time.sleep(config.POLL_SECONDS)


if __name__ == "__main__":
    main()
