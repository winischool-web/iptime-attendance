"""DB 테이블 (MariaDB, utf8mb4)."""
from __future__ import annotations

from datetime import date, datetime, time

from sqlalchemy import (Boolean, Date, DateTime, ForeignKey, Index, Integer, String,
                        Text, Time, UniqueConstraint)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from .db import Base


class Employee(Base):
    __tablename__ = "employees"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    emp_no: Mapped[str] = mapped_column(String(32), unique=True)  # 지문기 사번과 맞춘다
    name: Mapped[str] = mapped_column(String(64))
    dept: Mapped[str] = mapped_column(String(64), default="")
    work_start: Mapped[time | None] = mapped_column(Time, nullable=True)  # 비우면 기본값
    work_end: Mapped[time | None] = mapped_column(Time, nullable=True)
    role: Mapped[str] = mapped_column(String(16), default="employee")  # employee / hr / admin
    password_hash: Mapped[str | None] = mapped_column(String(255), nullable=True)
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    devices: Mapped[list[Device]] = relationship(back_populates="employee")


class RegistrationCode(Base):
    """MAC 등록 때 본인 확인용 1회용 코드. 관리자가 발급한다."""
    __tablename__ = "registration_codes"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    employee_id: Mapped[int] = mapped_column(ForeignKey("employees.id"))
    code: Mapped[str] = mapped_column(String(16), unique=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime)
    used_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


class Consent(Base):
    """동의·철회 이력. 지우지 않고 쌓는다."""
    __tablename__ = "consents"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    employee_id: Mapped[int] = mapped_column(ForeignKey("employees.id"), index=True)
    consent_version: Mapped[str] = mapped_column(String(32))
    agreed_at: Mapped[datetime] = mapped_column(DateTime)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    ip: Mapped[str] = mapped_column(String(45), default="")


class Device(Base):
    __tablename__ = "devices"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    employee_id: Mapped[int] = mapped_column(ForeignKey("employees.id"), index=True)
    consent_id: Mapped[int | None] = mapped_column(ForeignKey("consents.id"), nullable=True)
    mac: Mapped[str] = mapped_column(String(17), unique=True)
    label: Mapped[str] = mapped_column(String(64), default="휴대폰")
    is_random_mac: Mapped[bool] = mapped_column(Boolean, default=False)
    registered_at: Mapped[datetime] = mapped_column(DateTime)
    last_seen_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    employee: Mapped[Employee] = relationship(back_populates="devices")


class WifiEvent(Base):
    """수집한 원본 기록. event: dhcp(시스템 로그) / join(접속 목록에 나타남) / leave(사라짐)."""
    __tablename__ = "wifi_events"
    __table_args__ = (
        Index("ix_wifi_events_time", "occurred_at"),
        Index("ix_wifi_events_device_time", "device_id", "occurred_at"),
        UniqueConstraint("source", "event", "mac", "occurred_at", name="uq_wifi_event"),
    )
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    occurred_at: Mapped[datetime] = mapped_column(DateTime)
    source: Mapped[str] = mapped_column(String(16))  # syslog / poll
    event: Mapped[str] = mapped_column(String(8))
    mac: Mapped[str] = mapped_column(String(64))  # 미등록 기기는 해시로 저장
    ip: Mapped[str] = mapped_column(String(45), default="")
    device_id: Mapped[int | None] = mapped_column(ForeignKey("devices.id"), nullable=True)
    raw_line: Mapped[str] = mapped_column(Text, default="")


class FingerprintEvent(Base):
    __tablename__ = "fingerprint_events"
    __table_args__ = (UniqueConstraint("emp_no", "occurred_at", "type", name="uq_fp_event"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    occurred_at: Mapped[datetime] = mapped_column(DateTime, index=True)
    emp_no: Mapped[str] = mapped_column(String(32))
    employee_id: Mapped[int | None] = mapped_column(ForeignKey("employees.id"), nullable=True)
    terminal_id: Mapped[str] = mapped_column(String(32), default="")
    type: Mapped[str] = mapped_column(String(8))  # 출근 / 퇴근 / 외출 / 복귀
    raw: Mapped[str] = mapped_column(Text, default="")


class FieldWorkRequest(Base):
    __tablename__ = "field_work_requests"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    employee_id: Mapped[int] = mapped_column(ForeignKey("employees.id"), index=True)
    work_date: Mapped[date] = mapped_column(Date, index=True)
    from_time: Mapped[time] = mapped_column(Time)
    to_time: Mapped[time] = mapped_column(Time)
    place: Mapped[str] = mapped_column(String(128), default="")
    status: Mapped[str] = mapped_column(String(16), default="신청")  # 신청 / 승인 / 반려
    approved_by: Mapped[int | None] = mapped_column(ForeignKey("employees.id"), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime)


class AttendanceDay(Base):
    __tablename__ = "attendance_days"
    __table_args__ = (UniqueConstraint("employee_id", "work_date", name="uq_att_day"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    employee_id: Mapped[int] = mapped_column(ForeignKey("employees.id"))
    work_date: Mapped[date] = mapped_column(Date, index=True)
    check_in: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    check_out: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    wifi_check_in: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    wifi_check_out: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    fp_check_in: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    fp_check_out: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    status: Mapped[str] = mapped_column(String(32), default="기록없음")
    flags: Mapped[str] = mapped_column(Text, default="")
    manual: Mapped[bool] = mapped_column(Boolean, default=False)  # 사람이 고친 날은 자동 판정이 덮어쓰지 않음
    note: Mapped[str] = mapped_column(Text, default="")
    updated_at: Mapped[datetime] = mapped_column(DateTime)


class AttendanceEvent(Base):
    __tablename__ = "attendance_events"
    __table_args__ = (Index("ix_att_events_emp_date", "employee_id", "work_date"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    employee_id: Mapped[int] = mapped_column(ForeignKey("employees.id"))
    work_date: Mapped[date] = mapped_column(Date)
    type: Mapped[str] = mapped_column(String(8))  # 출근 / 퇴근 / 외출 / 외근
    started_at: Mapped[datetime] = mapped_column(DateTime)
    ended_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    origin: Mapped[str] = mapped_column(String(16), default="auto")  # auto / manual
    note: Mapped[str] = mapped_column(String(255), default="")


class Correction(Base):
    __tablename__ = "corrections"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    attendance_day_id: Mapped[int] = mapped_column(ForeignKey("attendance_days.id"), index=True)
    before: Mapped[str] = mapped_column(Text)
    after: Mapped[str] = mapped_column(Text)
    reason: Mapped[str] = mapped_column(Text)
    edited_by: Mapped[int] = mapped_column(ForeignKey("employees.id"))
    edited_at: Mapped[datetime] = mapped_column(DateTime)


class AccessLog(Base):
    """누가 어떤 기록을 조회·수정했는지 (개인정보 안전조치)."""
    __tablename__ = "access_logs"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int | None] = mapped_column(ForeignKey("employees.id"), nullable=True)
    action: Mapped[str] = mapped_column(String(32))
    target: Mapped[str] = mapped_column(String(255), default="")
    ip: Mapped[str] = mapped_column(String(45), default="")
    at: Mapped[datetime] = mapped_column(DateTime, index=True)
