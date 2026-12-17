"""지문기 기록 가져오기 (선택 기능).

지문기 모델을 아직 모르므로, 우선 지문기 프로그램에서 내보낸 CSV(엑셀에서 CSV로 저장)를
받는다. 필요한 열: 사번, 일시, 구분(출근/퇴근/외출/복귀). 열 이름은 아래 후보 중 하나면 된다.
모델이 확인되면 이 모듈에 자동 연동을 추가한다.
"""
from __future__ import annotations

import csv
import io
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from .models import Employee, FingerprintEvent

EMP_COLS = ("사번", "사원번호", "emp_no", "ID", "사용자ID")
TIME_COLS = ("일시", "출입시각", "시각", "datetime", "인증시간")
TYPE_COLS = ("구분", "모드", "type", "근태구분")
TYPE_MAP = {"출근": "출근", "퇴근": "퇴근", "외출": "외출", "복귀": "복귀",
            "in": "출근", "out": "퇴근", "IN": "출근", "OUT": "퇴근"}
TIME_FORMATS = ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y/%m/%d %H:%M:%S", "%Y/%m/%d %H:%M",
                "%Y.%m.%d %H:%M:%S", "%Y.%m.%d %H:%M")


def _decode(data: bytes) -> str:
    for enc in ("utf-8-sig", "cp949"):
        try:
            return data.decode(enc)
        except UnicodeDecodeError:
            continue
    raise ValueError("CSV 인코딩을 알 수 없습니다 (UTF-8 또는 CP949로 저장해 주세요)")


def _pick(row: dict, names: tuple[str, ...]) -> str:
    for n in names:
        if n in row and row[n]:
            return row[n].strip()
    return ""


def _parse_time(s: str) -> datetime:
    for fmt in TIME_FORMATS:
        try:
            return datetime.strptime(s, fmt)
        except ValueError:
            continue
    raise ValueError(f"시각 형식을 읽을 수 없음: {s}")


def import_csv(s: Session, data: bytes) -> tuple[int, int, set[datetime]]:
    """반환: (가져온 건수, 건너뛴 건수, 가져온 기록의 시각들)"""
    reader = csv.DictReader(io.StringIO(_decode(data)))
    emps = {e.emp_no: e.id for e in s.scalars(select(Employee))}
    added = skipped = 0
    times: set[datetime] = set()
    for row in reader:
        row = {(k or "").strip(): v for k, v in row.items()}
        try:
            emp_no = _pick(row, EMP_COLS)
            ts = _parse_time(_pick(row, TIME_COLS))
            kind = TYPE_MAP.get(_pick(row, TYPE_COLS), "")
        except ValueError:
            skipped += 1
            continue
        if not emp_no or not kind:
            skipped += 1
            continue
        try:
            with s.begin_nested():
                s.add(FingerprintEvent(occurred_at=ts, emp_no=emp_no, employee_id=emps.get(emp_no),
                                       type=kind, raw=",".join(f"{v}" for v in row.values())))
            added += 1
            times.add(ts)
        except IntegrityError:
            skipped += 1  # 이미 가져온 기록
    return added, skipped, times
