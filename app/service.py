"""DB와 판정 엔진을 잇는 처리: 원본 기록 저장, 근태 재계산, 보존 기간 정리."""
from __future__ import annotations

import hashlib
import json
import logging
from datetime import date, datetime, timedelta

from sqlalchemy import delete, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from . import config
from .engine import DayResult, Interval, Rules, judge_day, work_date_of, work_window
from .iptime import DhcpLog, normalize_mac
from .models import (AttendanceDay, AttendanceEvent, Consent, Device, Employee,
                     FieldWorkRequest, FingerprintEvent, WifiEvent)

log = logging.getLogger(__name__)


def hash_mac(mac: str) -> str:
    """미등록 기기 MAC은 원래 값을 남기지 않는다."""
    digest = hashlib.sha256((config.SECRET_KEY + normalize_mac(mac)).encode()).hexdigest()
    return "h:" + digest[:16]


def consented_devices(s: Session) -> dict[str, Device]:
    """동의가 유효한 직원의 활성 기기만 MAC → Device."""
    rows = s.scalars(
        select(Device).join(Employee).join(Consent, Consent.id == Device.consent_id)
        .where(Device.active, Employee.active, Consent.revoked_at.is_(None))
    ).all()
    return {d.mac: d for d in rows}


def _add_event(s: Session, ev: WifiEvent) -> bool:
    try:
        with s.begin_nested():
            s.add(ev)
        return True
    except IntegrityError:
        return False  # 이미 저장된 줄


def store_dhcp_logs(s: Session, logs: list[DhcpLog], devices: dict[str, Device]) -> int:
    n = 0
    for lg in logs:
        if lg.occurred_at is None:
            log.warning("시각이 없는 로그 줄은 건너뜀: %s", lg.raw)
            continue
        dev = devices.get(lg.mac)
        ev = WifiEvent(occurred_at=lg.occurred_at, source="syslog", event="dhcp",
                       mac=lg.mac if dev else hash_mac(lg.mac), ip=lg.ip,
                       device_id=dev.id if dev else None,
                       raw_line=lg.raw if dev else "")
        if _add_event(s, ev):
            n += 1
            if dev and (dev.last_seen_at is None or dev.last_seen_at < lg.occurred_at):
                dev.last_seen_at = lg.occurred_at
    return n


class PresenceTracker:
    """접속 단말 목록을 주기적으로 받아 나타남(join)·사라짐(leave)을 기록한다."""

    def __init__(self) -> None:
        self.last_seen: dict[str, datetime] = {}  # 현재 접속 중으로 보는 MAC → 마지막으로 본 시각

    def restore(self, s: Session) -> None:
        """재시작 시: 마지막 이벤트가 join인 기기는 접속 중이었던 것으로 복원."""
        for dev in s.scalars(select(Device).where(Device.active)):
            last = s.scalars(select(WifiEvent).where(WifiEvent.device_id == dev.id,
                                                     WifiEvent.source == "poll")
                             .order_by(WifiEvent.occurred_at.desc()).limit(1)).first()
            if last and last.event == "join":
                self.last_seen[dev.mac] = dev.last_seen_at or last.occurred_at

    def update(self, s: Session, now: datetime, macs: set[str],
               devices: dict[str, Device], unregistered: bool = True) -> tuple[int, int]:
        joined = left = 0
        for mac in macs:
            dev = devices.get(mac)
            if mac not in self.last_seen:
                if dev:
                    _add_event(s, WifiEvent(occurred_at=now, source="poll", event="join",
                                            mac=mac, device_id=dev.id))
                    joined += 1
                elif unregistered:
                    _add_event(s, WifiEvent(occurred_at=now, source="poll", event="join",
                                            mac=hash_mac(mac)))
            self.last_seen[mac] = now
            if dev:
                dev.last_seen_at = now
        for mac in list(self.last_seen):
            if mac in macs:
                continue
            seen = self.last_seen.pop(mac)
            dev = devices.get(mac)
            if dev:
                _add_event(s, WifiEvent(occurred_at=seen, source="poll", event="leave",
                                        mac=mac, device_id=dev.id))
                left += 1
            elif unregistered:
                _add_event(s, WifiEvent(occurred_at=seen, source="poll", event="leave",
                                        mac=hash_mac(mac)))
        return joined, left


def presence_intervals(events: list[WifiEvent], until: datetime) -> list[Interval]:
    """한 직원의 원본 기록(시간순)을 접속 구간으로 바꾼다. 열린 구간은 until까지."""
    out: list[Interval] = []
    open_since: dict[int | None, datetime] = {}
    for ev in sorted(events, key=lambda e: e.occurred_at):
        if ev.event == "dhcp":
            out.append(Interval(ev.occurred_at, ev.occurred_at))
        elif ev.event == "join":
            open_since.setdefault(ev.device_id, ev.occurred_at)
        elif ev.event == "leave":
            start = open_since.pop(ev.device_id, None)
            # join이 조회 범위 밖이면 leave 시점만 점으로 남긴다
            out.append(Interval(start or ev.occurred_at, ev.occurred_at))
    for start in open_since.values():
        out.append(Interval(start, max(start, until)))
    return out


def rules_for(emp: Employee, base: Rules) -> Rules:
    from dataclasses import replace
    return replace(base, work_start=emp.work_start or base.work_start,
                   work_end=emp.work_end or base.work_end)


def rebuild_day(s: Session, emp: Employee, work_date: date, now: datetime,
                base_rules: Rules = config.RULES) -> DayResult:
    rules = rules_for(emp, base_rules)
    window = work_window(work_date, rules)
    # 경계에 걸친 구간을 위해 앞뒤로 조금 더 읽는다
    q_start, q_end = window.start - timedelta(hours=12), min(window.end, now)
    dev_ids = [d.id for d in emp.devices]
    events = list(s.scalars(select(WifiEvent).where(
        WifiEvent.device_id.in_(dev_ids), WifiEvent.occurred_at >= q_start,
        WifiEvent.occurred_at < window.end))) if dev_ids else []
    presence = presence_intervals(events, q_end)
    fws = s.scalars(select(FieldWorkRequest).where(
        FieldWorkRequest.employee_id == emp.id, FieldWorkRequest.work_date == work_date,
        FieldWorkRequest.status == "승인")).all()
    field = [Interval(datetime.combine(work_date, f.from_time), datetime.combine(work_date, f.to_time))
             for f in fws]
    fps = s.scalars(select(FingerprintEvent).where(
        FingerprintEvent.employee_id == emp.id, FingerprintEvent.occurred_at >= window.start,
        FingerprintEvent.occurred_at < window.end)).all()
    result = judge_day(work_date, presence, rules, field, [(f.occurred_at, f.type) for f in fps],
                       now=None if now >= window.end else now)
    _save(s, emp, result, now)
    return result


def _save(s: Session, emp: Employee, r: DayResult, now: datetime) -> None:
    day = s.scalars(select(AttendanceDay).where(AttendanceDay.employee_id == emp.id,
                                                AttendanceDay.work_date == r.work_date)).first()
    if day is None:
        day = AttendanceDay(employee_id=emp.id, work_date=r.work_date)
        s.add(day)
    # 참고값(Wi-Fi·지문 원시 시각)은 항상 갱신
    day.wifi_check_in, day.wifi_check_out = r.wifi_check_in, r.wifi_check_out
    day.fp_check_in, day.fp_check_out = r.fp_check_in, r.fp_check_out
    day.updated_at = now
    if day.manual:
        return  # 사람이 고친 날은 판정 결과를 덮어쓰지 않는다
    day.check_in, day.check_out = r.check_in, r.check_out
    day.status = r.status
    day.flags = json.dumps(r.flags, ensure_ascii=False)
    s.execute(delete(AttendanceEvent).where(AttendanceEvent.employee_id == emp.id,
                                            AttendanceEvent.work_date == r.work_date,
                                            AttendanceEvent.origin == "auto"))
    for e in r.events:
        s.add(AttendanceEvent(employee_id=emp.id, work_date=r.work_date, type=e.type,
                              started_at=e.start, ended_at=e.end, origin="auto", note=e.note))


def rebuild_all(s: Session, work_date: date, now: datetime) -> int:
    emps = s.scalars(select(Employee).where(Employee.active)).all()
    for emp in emps:
        rebuild_day(s, emp, work_date, now)
    return len(emps)


def purge_old(s: Session, now: datetime) -> None:
    """보존 기간이 지난 원본 기록 삭제 (동의서에 적은 기간과 맞출 것)."""
    s.execute(delete(WifiEvent).where(
        WifiEvent.device_id.is_(None),
        WifiEvent.occurred_at < now - timedelta(days=config.UNREGISTERED_RETENTION_DAYS)))
    s.execute(delete(WifiEvent).where(
        WifiEvent.occurred_at < now - timedelta(days=config.RAW_LOG_RETENTION_DAYS)))


def current_work_date(now: datetime) -> date:
    return work_date_of(now, config.RULES)
