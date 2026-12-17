from datetime import date, datetime, time

import pytest
from sqlalchemy import select

from app.db import Base, SessionLocal, engine
from app.iptime import DhcpLog
from app.models import AttendanceDay, Consent, Device, Employee, WifiEvent
from app.service import PresenceTracker, consented_devices, rebuild_day, store_dhcp_logs

D = date(2026, 12, 17)


@pytest.fixture()
def s():
    Base.metadata.drop_all(engine)
    Base.metadata.create_all(engine)
    with SessionLocal() as session:
        emp = Employee(emp_no="1001", name="홍길동")
        session.add(emp)
        session.flush()
        c = Consent(employee_id=emp.id, consent_version="v1", agreed_at=datetime(2026, 12, 1))
        session.add(c)
        session.flush()
        session.add(Device(employee_id=emp.id, consent_id=c.id, mac="AA:BB:CC:DD:EE:01",
                           registered_at=datetime(2026, 12, 1)))
        session.commit()
        yield session


def at(h, m):
    return datetime.combine(D, time(h, m))


def test_poll_and_rebuild(s):
    devs = consented_devices(s)
    tr = PresenceTracker()
    stranger = "11:22:33:44:55:66"
    store_dhcp_logs(s, [DhcpLog(at(8, 49), "192.168.0.23", "AA:BB:CC:DD:EE:01", "raw")], devs)
    # 같은 줄을 다시 읽어도 중복 저장하지 않음
    assert store_dhcp_logs(s, [DhcpLog(at(8, 49), "192.168.0.23", "AA:BB:CC:DD:EE:01", "raw")], devs) == 0
    for h, m, macs in [(8, 50, {"AA:BB:CC:DD:EE:01", stranger}), (14, 0, {"AA:BB:CC:DD:EE:01"}),
                       (14, 1, set()), (15, 0, {"AA:BB:CC:DD:EE:01"}), (18, 5, {"AA:BB:CC:DD:EE:01"}),
                       (18, 6, set())]:
        tr.update(s, at(h, m), macs, devs)
    s.commit()
    unreg = s.scalars(select(WifiEvent).where(WifiEvent.device_id.is_(None))).all()
    assert unreg and all(e.mac.startswith("h:") for e in unreg)  # 미등록 MAC 원문 미보관

    emp = s.scalars(select(Employee)).one()
    r = rebuild_day(s, emp, D, datetime(2026, 12, 18, 6, 0))
    s.commit()
    assert r.check_in == at(8, 49) and r.check_out == at(18, 5)
    assert [(e.type, e.start.strftime("%H:%M")) for e in r.events if e.type == "외출"] == [("외출", "14:00")]
    day = s.scalars(select(AttendanceDay)).one()
    assert day.status == "정상"


def test_revoked_consent_stops_collection(s):
    s.scalars(select(Consent)).one().revoked_at = datetime(2026, 12, 10)
    s.commit()
    assert consented_devices(s) == {}


def test_manual_day_not_overwritten(s):
    emp = s.scalars(select(Employee)).one()
    s.add(AttendanceDay(employee_id=emp.id, work_date=D, status="휴가", manual=True,
                        updated_at=datetime(2026, 12, 17)))
    s.commit()
    rebuild_day(s, emp, D, datetime(2026, 12, 18, 6, 0))
    assert s.scalars(select(AttendanceDay)).one().status == "휴가"
