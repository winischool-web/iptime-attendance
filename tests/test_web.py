import re
from datetime import datetime

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app import web
from app.auth import hash_password
from app.db import Base, SessionLocal, engine
from app.models import Device, Employee


@pytest.fixture()
def client(monkeypatch):
    Base.metadata.drop_all(engine)
    Base.metadata.create_all(engine)
    with SessionLocal() as s:
        s.add(Employee(emp_no="0001", name="관리자", role="admin", password_hash=hash_password("adminpass")))
        s.commit()
    monkeypatch.setattr(web, "detect_mac", lambda ip: "3A:BB:CC:DD:EE:02")
    return TestClient(web.app)


def test_admin_flow_and_registration(client):
    assert client.get("/attendance", follow_redirects=False).status_code == 303
    r = client.post("/login", data={"emp_no": "0001", "password": "adminpass"})
    assert r.status_code == 200 and "근태" in r.text
    client.post("/admin/employees", data={"emp_no": "1001", "name": "홍길동", "dept": "영업"})
    with SessionLocal() as s:
        emp_id = s.scalars(select(Employee).where(Employee.emp_no == "1001")).one().id
    page = client.post(f"/admin/employees/{emp_id}/code").text
    code = re.search(r"<b>([A-Z0-9]{6})</b>", page).group(1)
    for path in ("/logs", "/attendance", "/fieldwork", "/me", "/export.csv?start=2026-12-01&end=2026-12-31"):
        assert client.get(path).status_code == 200, path

    phone = TestClient(web.app)
    r = phone.post("/register", data={"emp_no": "1001", "code": code})
    assert "3A:BB:CC:DD:EE:02" in r.text and "비공개(랜덤)" in r.text
    r = phone.post("/register/confirm", data={"emp_no": "1001", "code": code, "mac": "3A:BB:CC:DD:EE:02",
                                              "agree_collect": "1", "agree_items": "1", "password": "phonepass1"})
    assert "등록되었습니다" in r.text
    with SessionLocal() as s:
        d = s.scalars(select(Device)).one()
        assert d.is_random_mac and d.consent_id
    # 코드는 한 번만 쓸 수 있다
    assert "만료" in phone.post("/register", data={"emp_no": "1001", "code": code}).text
    # 직원은 본인 화면만, 관리 화면은 403
    phone.post("/login", data={"emp_no": "1001", "password": "phonepass1"})
    assert phone.get("/admin/employees").status_code == 403
    assert phone.get("/attendance").status_code == 200
    phone.post("/me/revoke")
    with SessionLocal() as s:
        assert not s.scalars(select(Device)).one().active


def test_declining_consent_stores_nothing(client):
    client.post("/login", data={"emp_no": "0001", "password": "adminpass"})
    client.post("/admin/employees", data={"emp_no": "1002", "name": "김철수"})
    with SessionLocal() as s:
        emp_id = s.scalars(select(Employee).where(Employee.emp_no == "1002")).one().id
    code = re.search(r"<b>([A-Z0-9]{6})</b>", client.post(f"/admin/employees/{emp_id}/code").text).group(1)
    r = TestClient(web.app).post("/register/confirm", data={"emp_no": "1002", "code": code,
                                                            "mac": "3A:BB:CC:DD:EE:02"})
    assert "불이익은 없습니다" in r.text
    with SessionLocal() as s:
        assert s.scalars(select(Device)).all() == []
