"""관리 웹: 동의·MAC 등록, 별도 접속 로그 화면, 근태 조회·정정, 외근 신청, 지문기 CSV 업로드.

실행: uvicorn app.web:app --host 0.0.0.0 --port 8000  (사내망에서만 접속)
"""
from __future__ import annotations

import csv
import io
import json
import re
import secrets
import subprocess
from datetime import date, datetime, time, timedelta
from pathlib import Path

from fastapi import Depends, FastAPI, Form, HTTPException, Request, UploadFile
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from fastapi.templating import Jinja2Templates
from sqlalchemy import func, select
from sqlalchemy.orm import Session
from starlette.middleware.sessions import SessionMiddleware

from . import config
from .auth import hash_password, verify_password
from .db import get_session
from .fingerprint import import_csv
from .iptime import RouterClient, is_random_mac, normalize_mac
from .models import (AccessLog, AttendanceDay, AttendanceEvent, Consent, Correction, Device,
                     Employee, FieldWorkRequest, RegistrationCode, WifiEvent)
from .engine import work_date_of
from .service import current_work_date, rebuild_day

app = FastAPI(title="출퇴근 자동 기록")
app.add_middleware(SessionMiddleware, secret_key=config.SECRET_KEY, max_age=8 * 3600,
                   same_site="strict")
templates = Jinja2Templates(directory=str(Path(__file__).parent / "templates"))
templates.env.globals.update(company=config.COMPANY_NAME, consent_version=config.CONSENT_VERSION,
                             retention_days=config.RAW_LOG_RETENTION_DAYS)
templates.env.filters["hm"] = lambda d: d.strftime("%H:%M") if d else ""
templates.env.filters["flags"] = lambda s: json.loads(s) if s else []

STAFF = ("admin", "hr")


# ---------- 공통 ----------

class Login(Exception):
    pass


@app.exception_handler(Login)
def _to_login(request: Request, exc: Login):
    return RedirectResponse("/login", status_code=303)


def current_user(request: Request, s: Session = Depends(get_session)) -> Employee:
    uid = request.session.get("uid")
    user = s.get(Employee, uid) if uid else None
    if user is None or not user.active:
        raise Login()
    return user


def staff_user(user: Employee = Depends(current_user)) -> Employee:
    if user.role not in STAFF:
        raise HTTPException(403, "관리자·인사 담당자만 볼 수 있습니다")
    return user


def audit(s: Session, request: Request, user: Employee | None, action: str, target: str = "") -> None:
    s.add(AccessLog(user_id=user.id if user else None, action=action, target=target[:255],
                    ip=client_ip(request), at=datetime.now()))


def client_ip(request: Request) -> str:
    return request.client.host if request.client else ""


def render(request: Request, name: str, user: Employee | None = None, **ctx) -> HTMLResponse:
    return templates.TemplateResponse(request, name, {"user": user, **ctx})


# ---------- 로그인 ----------

@app.get("/", include_in_schema=False)
def index(request: Request):
    return RedirectResponse("/attendance" if request.session.get("uid") else "/login", 303)


@app.get("/login", response_class=HTMLResponse)
def login_form(request: Request):
    return render(request, "login.html")


@app.post("/login")
def login(request: Request, emp_no: str = Form(...), password: str = Form(...),
          s: Session = Depends(get_session)):
    emp = s.scalars(select(Employee).where(Employee.emp_no == emp_no, Employee.active)).first()
    if emp is None or not verify_password(password, emp.password_hash):
        audit(s, request, None, "login_fail", emp_no)
        s.commit()
        return render(request, "login.html", error="사번 또는 비밀번호가 맞지 않습니다")
    request.session["uid"] = emp.id
    audit(s, request, emp, "login")
    s.commit()
    return RedirectResponse("/attendance", 303)


@app.post("/logout")
def logout(request: Request):
    request.session.clear()
    return RedirectResponse("/login", 303)


# ---------- 동의·MAC 등록 ----------

def detect_mac(ip: str) -> str | None:
    """등록 페이지에 접속한 휴대폰의 MAC: 서버 ARP 표 → 공유기 시스템 로그 순으로 찾는다."""
    if not re.fullmatch(r"\d{1,3}(\.\d{1,3}){3}", ip):
        return None
    try:
        subprocess.run(["ping", "-c", "1", "-W", "1", ip], capture_output=True, timeout=3)
        out = subprocess.run(["ip", "neigh", "show", ip], capture_output=True, text=True,
                             timeout=3).stdout
        m = re.search(r"lladdr ([0-9a-fA-F:]{17})", out)
        if m:
            return normalize_mac(m.group(1))
    except (OSError, subprocess.SubprocessError):
        pass
    try:
        client = RouterClient(config.ROUTER)
        logs = [lg for lg in client.fetch_syslog() if lg.ip == ip and lg.occurred_at]
        client.close()
        if logs:
            return max(logs, key=lambda lg: lg.occurred_at).mac
    except Exception:
        pass
    return None


@app.get("/register", response_class=HTMLResponse)
def register_form(request: Request):
    return render(request, "register.html")


def _valid_code(s: Session, emp_no: str, code: str) -> tuple[Employee, RegistrationCode] | None:
    emp = s.scalars(select(Employee).where(Employee.emp_no == emp_no, Employee.active)).first()
    if emp is None:
        return None
    rc = s.scalars(select(RegistrationCode).where(
        RegistrationCode.employee_id == emp.id, RegistrationCode.code == code.strip().upper(),
        RegistrationCode.used_at.is_(None), RegistrationCode.expires_at > datetime.now())).first()
    return (emp, rc) if rc else None


@app.post("/register", response_class=HTMLResponse)
def register_check(request: Request, emp_no: str = Form(...), code: str = Form(...),
                   s: Session = Depends(get_session)):
    found = _valid_code(s, emp_no, code)
    if not found:
        return render(request, "register.html", error="사번 또는 등록 코드가 맞지 않거나 만료되었습니다")
    mac = detect_mac(client_ip(request))
    return render(request, "consent.html", emp=found[0], code=code, mac=mac,
                  random_mac=is_random_mac(mac) if mac else False)


@app.post("/register/confirm", response_class=HTMLResponse)
def register_confirm(request: Request, emp_no: str = Form(...), code: str = Form(...),
                     mac: str = Form(...), label: str = Form("휴대폰"), password: str = Form(""),
                     agree_collect: str = Form(""), agree_items: str = Form(""),
                     s: Session = Depends(get_session)):
    found = _valid_code(s, emp_no, code)
    if not found:
        return render(request, "register.html", error="등록 코드가 만료되었습니다. 다시 받아 주세요")
    emp, rc = found
    mac = normalize_mac(mac)
    # 화면에 보여 준 MAC과 지금 접속한 기기가 같은지 다시 확인 (다른 사람 MAC 등록 방지)
    if detect_mac(client_ip(request)) != mac:
        return render(request, "register.html", error="이 휴대폰의 MAC을 확인하지 못했습니다. 회사 Wi-Fi에 연결한 휴대폰으로 다시 시도해 주세요")
    if not (agree_collect and agree_items):
        return render(request, "done.html", message="동의하지 않으셨습니다. 지문기로 출퇴근을 기록하시면 되며 불이익은 없습니다.")
    now = datetime.now()
    consent = Consent(employee_id=emp.id, consent_version=config.CONSENT_VERSION, agreed_at=now,
                      ip=client_ip(request))
    s.add(consent)
    s.flush()
    dev = s.scalars(select(Device).where(Device.mac == mac)).first()
    if dev and dev.employee_id != emp.id and dev.active:
        return render(request, "register.html", error="이미 다른 직원에게 등록된 기기입니다. 관리자에게 문의해 주세요")
    if dev is None:
        dev = Device(mac=mac, employee_id=emp.id, registered_at=now)
        s.add(dev)
    dev.employee_id, dev.consent_id, dev.active = emp.id, consent.id, True
    dev.label, dev.is_random_mac = label[:64] or "휴대폰", is_random_mac(mac)
    rc.used_at = now
    if password and emp.password_hash is None:
        emp.password_hash = hash_password(password)
    audit(s, request, emp, "device_register", mac)
    s.commit()
    return render(request, "done.html", message=f"{emp.name}님의 {dev.label}({mac})이 등록되었습니다.")


@app.get("/me", response_class=HTMLResponse)
def me(request: Request, user: Employee = Depends(current_user), s: Session = Depends(get_session)):
    consents = s.scalars(select(Consent).where(Consent.employee_id == user.id)
                         .order_by(Consent.agreed_at.desc())).all()
    return render(request, "me.html", user, devices=user.devices, consents=consents)


@app.post("/me/revoke")
def revoke(request: Request, user: Employee = Depends(current_user), s: Session = Depends(get_session)):
    """동의 철회: 이 시점부터 내 기기의 기록을 수집하지 않는다."""
    now = datetime.now()
    for c in s.scalars(select(Consent).where(Consent.employee_id == user.id,
                                             Consent.revoked_at.is_(None))):
        c.revoked_at = now
    for d in user.devices:
        d.active = False
    audit(s, request, user, "consent_revoke")
    s.commit()
    return RedirectResponse("/me", 303)


# ---------- 직원 관리 ----------

@app.get("/admin/employees", response_class=HTMLResponse)
def employees(request: Request, user: Employee = Depends(staff_user), s: Session = Depends(get_session)):
    emps = s.scalars(select(Employee).order_by(Employee.emp_no)).all()
    codes = {c.employee_id: c for c in s.scalars(select(RegistrationCode).where(
        RegistrationCode.used_at.is_(None), RegistrationCode.expires_at > datetime.now()))}
    return render(request, "employees.html", user, emps=emps, codes=codes)


@app.post("/admin/employees")
def add_employee(request: Request, emp_no: str = Form(...), name: str = Form(...),
                 dept: str = Form(""), work_start: str = Form(""), work_end: str = Form(""),
                 role: str = Form("employee"), user: Employee = Depends(staff_user),
                 s: Session = Depends(get_session)):
    if role == "admin" and user.role != "admin":
        raise HTTPException(403)
    emp = s.scalars(select(Employee).where(Employee.emp_no == emp_no)).first() or Employee(emp_no=emp_no)
    emp.name, emp.dept, emp.role = name, dept, role
    emp.work_start = time.fromisoformat(work_start) if work_start else None
    emp.work_end = time.fromisoformat(work_end) if work_end else None
    s.add(emp)
    audit(s, request, user, "employee_save", emp_no)
    s.commit()
    return RedirectResponse("/admin/employees", 303)


@app.post("/admin/employees/{emp_id}/code")
def issue_code(request: Request, emp_id: int, user: Employee = Depends(staff_user),
               s: Session = Depends(get_session)):
    code = "".join(secrets.choice("ABCDEFGHJKLMNPQRSTUVWXYZ23456789") for _ in range(6))
    s.add(RegistrationCode(employee_id=emp_id, code=code,
                           expires_at=datetime.now() + timedelta(hours=24)))
    audit(s, request, user, "code_issue", str(emp_id))
    s.commit()
    return RedirectResponse("/admin/employees", 303)


@app.post("/admin/employees/{emp_id}/password")
def reset_password(request: Request, emp_id: int, password: str = Form(...),
                   user: Employee = Depends(staff_user), s: Session = Depends(get_session)):
    emp = s.get(Employee, emp_id)
    if emp is None or (emp.role == "admin" and user.role != "admin"):
        raise HTTPException(403)
    emp.password_hash = hash_password(password)
    audit(s, request, user, "password_reset", emp.emp_no)
    s.commit()
    return RedirectResponse("/admin/employees", 303)


@app.post("/admin/devices/{dev_id}/deactivate")
def deactivate_device(request: Request, dev_id: int, user: Employee = Depends(staff_user),
                      s: Session = Depends(get_session)):
    dev = s.get(Device, dev_id)
    if dev:
        dev.active = False
        audit(s, request, user, "device_deactivate", dev.mac)
        s.commit()
    return RedirectResponse("/admin/employees", 303)


# ---------- 별도 접속 로그 화면 ----------

@app.get("/logs", response_class=HTMLResponse)
def logs(request: Request, day: str = "", emp_id: int | None = None, show_unregistered: int = 0,
         user: Employee = Depends(current_user), s: Session = Depends(get_session)):
    d = date.fromisoformat(day) if day else date.today()
    start = datetime.combine(d, time(0))
    q = (select(WifiEvent, Device, Employee)
         .outerjoin(Device, Device.id == WifiEvent.device_id)
         .outerjoin(Employee, Employee.id == Device.employee_id)
         .where(WifiEvent.occurred_at >= start, WifiEvent.occurred_at < start + timedelta(days=1))
         .order_by(WifiEvent.occurred_at.desc()).limit(2000))
    if user.role not in STAFF:
        q = q.where(Employee.id == user.id)
    elif emp_id:
        q = q.where(Employee.id == emp_id)
    elif not show_unregistered:
        q = q.where(WifiEvent.device_id.is_not(None))
    rows = s.execute(q).all()
    present = []
    if user.role in STAFF:
        # 현재 사내: 마지막 poll 이벤트가 join인 등록 기기
        last = (select(WifiEvent.device_id, func.max(WifiEvent.occurred_at).label("t"))
                .where(WifiEvent.source == "poll", WifiEvent.device_id.is_not(None))
                .group_by(WifiEvent.device_id).subquery())
        present = s.execute(
            select(Employee, Device).join(Device, Device.employee_id == Employee.id)
            .join(last, last.c.device_id == Device.id)
            .join(WifiEvent, (WifiEvent.device_id == last.c.device_id) & (WifiEvent.occurred_at == last.c.t))
            .where(WifiEvent.event == "join", Device.active).order_by(Employee.name)).all()
    emps = s.scalars(select(Employee).order_by(Employee.name)).all() if user.role in STAFF else []
    audit(s, request, user, "logs_view", f"{d} emp={emp_id}")
    s.commit()
    return render(request, "logs.html", user, rows=rows, day=d, emp_id=emp_id, emps=emps,
                  present=present, show_unregistered=show_unregistered)


# ---------- 근태 ----------

@app.get("/attendance", response_class=HTMLResponse)
def attendance(request: Request, day: str = "", user: Employee = Depends(current_user),
               s: Session = Depends(get_session)):
    d = date.fromisoformat(day) if day else current_work_date(datetime.now())
    if user.role in STAFF:
        emps = s.scalars(select(Employee).where(Employee.active).order_by(Employee.dept, Employee.name)).all()
        days = {a.employee_id: a for a in s.scalars(select(AttendanceDay).where(AttendanceDay.work_date == d))}
        events = {}
        for e in s.scalars(select(AttendanceEvent).where(AttendanceEvent.work_date == d,
                                                          AttendanceEvent.type.in_(("외출", "외근")))
                           .order_by(AttendanceEvent.started_at)):
            events.setdefault(e.employee_id, []).append(e)
        audit(s, request, user, "attendance_view", str(d))
        s.commit()
        return render(request, "attendance.html", user, day=d, emps=emps, days=days, events=events)
    month_start = d.replace(day=1)
    rows = s.scalars(select(AttendanceDay).where(
        AttendanceDay.employee_id == user.id, AttendanceDay.work_date >= month_start,
        AttendanceDay.work_date < (month_start + timedelta(days=32)).replace(day=1))
        .order_by(AttendanceDay.work_date)).all()
    return render(request, "my_attendance.html", user, day=d, rows=rows)


@app.post("/attendance/{emp_id}/{day}/correct")
def correct(request: Request, emp_id: int, day: str, check_in: str = Form(""), check_out: str = Form(""),
            status: str = Form(...), reason: str = Form(...), user: Employee = Depends(staff_user),
            s: Session = Depends(get_session)):
    d = date.fromisoformat(day)
    a = s.scalars(select(AttendanceDay).where(AttendanceDay.employee_id == emp_id,
                                              AttendanceDay.work_date == d)).first()
    if a is None:
        a = AttendanceDay(employee_id=emp_id, work_date=d, updated_at=datetime.now())
        s.add(a)
        s.flush()
    before = json.dumps({"in": str(a.check_in), "out": str(a.check_out), "status": a.status},
                        ensure_ascii=False)
    a.check_in = datetime.combine(d, time.fromisoformat(check_in)) if check_in else None
    a.check_out = datetime.combine(d, time.fromisoformat(check_out)) if check_out else None
    if a.check_out and a.check_in and a.check_out < a.check_in:
        a.check_out += timedelta(days=1)  # 자정 넘긴 퇴근
    a.status, a.manual, a.updated_at = status, True, datetime.now()
    after = json.dumps({"in": str(a.check_in), "out": str(a.check_out), "status": a.status},
                       ensure_ascii=False)
    s.add(Correction(attendance_day_id=a.id, before=before, after=after, reason=reason,
                     edited_by=user.id, edited_at=datetime.now()))
    audit(s, request, user, "attendance_correct", f"{emp_id} {d}")
    s.commit()
    return RedirectResponse(f"/attendance?day={d}", 303)


@app.post("/attendance/{emp_id}/{day}/auto")
def back_to_auto(request: Request, emp_id: int, day: str, user: Employee = Depends(staff_user),
                 s: Session = Depends(get_session)):
    """수동 정정을 풀고 자동 판정으로 되돌린다."""
    d = date.fromisoformat(day)
    a = s.scalars(select(AttendanceDay).where(AttendanceDay.employee_id == emp_id,
                                              AttendanceDay.work_date == d)).first()
    emp = s.get(Employee, emp_id)
    if a and emp:
        a.manual = False
        rebuild_day(s, emp, d, datetime.now())
        audit(s, request, user, "attendance_auto", f"{emp_id} {d}")
        s.commit()
    return RedirectResponse(f"/attendance?day={d}", 303)


@app.get("/export.csv")
def export(request: Request, start: str, end: str, user: Employee = Depends(staff_user),
           s: Session = Depends(get_session)):
    d0, d1 = date.fromisoformat(start), date.fromisoformat(end)
    rows = s.execute(select(AttendanceDay, Employee).join(Employee)
                     .where(AttendanceDay.work_date.between(d0, d1))
                     .order_by(AttendanceDay.work_date, Employee.emp_no)).all()
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["근무일", "사번", "이름", "부서", "출근", "퇴근", "상태", "Wi-Fi 출근", "Wi-Fi 퇴근",
                "지문 출근", "지문 퇴근", "수동정정", "확인 필요"])
    f = lambda t: t.strftime("%Y-%m-%d %H:%M") if t else ""
    for a, e in rows:
        w.writerow([a.work_date, e.emp_no, e.name, e.dept, f(a.check_in), f(a.check_out), a.status,
                    f(a.wifi_check_in), f(a.wifi_check_out), f(a.fp_check_in), f(a.fp_check_out),
                    "Y" if a.manual else "", " / ".join(json.loads(a.flags or "[]"))])
    audit(s, request, user, "export", f"{d0}~{d1}")
    s.commit()
    return Response(("\ufeff" + buf.getvalue()).encode("utf-8"), media_type="text/csv",
                    headers={"Content-Disposition": f"attachment; filename=attendance_{d0}_{d1}.csv"})


# ---------- 외근 ----------

@app.get("/fieldwork", response_class=HTMLResponse)
def fieldwork(request: Request, user: Employee = Depends(current_user), s: Session = Depends(get_session)):
    q = (select(FieldWorkRequest, Employee).join(Employee, Employee.id == FieldWorkRequest.employee_id)
         .where(FieldWorkRequest.work_date >= date.today() - timedelta(days=30))
         .order_by(FieldWorkRequest.work_date.desc()))
    if user.role not in STAFF:
        q = q.where(FieldWorkRequest.employee_id == user.id)
    return render(request, "fieldwork.html", user, rows=s.execute(q).all(), today=date.today())


@app.post("/fieldwork")
def fieldwork_request(request: Request, work_date: str = Form(...), from_time: str = Form(...),
                      to_time: str = Form(...), place: str = Form(""),
                      user: Employee = Depends(current_user), s: Session = Depends(get_session)):
    s.add(FieldWorkRequest(employee_id=user.id, work_date=date.fromisoformat(work_date),
                           from_time=time.fromisoformat(from_time), to_time=time.fromisoformat(to_time),
                           place=place[:128], created_at=datetime.now()))
    s.commit()
    return RedirectResponse("/fieldwork", 303)


@app.post("/fieldwork/{req_id}/{decision}")
def fieldwork_decide(request: Request, req_id: int, decision: str, user: Employee = Depends(staff_user),
                     s: Session = Depends(get_session)):
    r = s.get(FieldWorkRequest, req_id)
    if r is None or decision not in ("승인", "반려"):
        raise HTTPException(404)
    r.status, r.approved_by = decision, user.id
    emp = s.get(Employee, r.employee_id)
    rebuild_day(s, emp, r.work_date, datetime.now())
    audit(s, request, user, "fieldwork_" + decision, str(req_id))
    s.commit()
    return RedirectResponse("/fieldwork", 303)


# ---------- 지문기 CSV ----------

@app.post("/fingerprint/upload", response_class=HTMLResponse)
async def fingerprint_upload(request: Request, file: UploadFile, user: Employee = Depends(staff_user),
                             s: Session = Depends(get_session)):
    try:
        added, skipped, times = import_csv(s, await file.read())
    except ValueError as e:
        return render(request, "done.html", user, message=str(e))
    now = datetime.now()
    dates = {work_date_of(t, config.RULES) for t in times}
    for emp in s.scalars(select(Employee).where(Employee.active)):
        for d in dates:
            rebuild_day(s, emp, d, now)
    audit(s, request, user, "fingerprint_upload", file.filename or "")
    s.commit()
    return render(request, "done.html", user,
                  message=f"지문 기록 {added}건을 가져왔습니다 ({skipped}건 건너뜀). {len(dates)}일치 근태를 다시 계산했습니다.")
