"""관리 명령.

  python -m app.cli init-db
  python -m app.cli create-admin 사번 이름 비밀번호
  python -m app.cli probe               # 공유기 응답을 probe/ 폴더에 저장해 설정 확인
  python -m app.cli rebuild 2026-12-17  # 특정 근무일 다시 계산
  python -m app.cli import-fingerprint 파일.csv
"""
from __future__ import annotations

import sys
from datetime import date, datetime
from pathlib import Path

from sqlalchemy import select

from . import config
from .auth import hash_password
from .db import SessionLocal, init_db
from .fingerprint import import_csv
from .iptime import RouterClient
from .models import Employee
from .service import rebuild_all


def main(argv: list[str]) -> None:
    if not argv:
        print(__doc__)
        return
    cmd, args = argv[0], argv[1:]
    if cmd == "init-db":
        init_db()
        print("테이블 생성 완료")
    elif cmd == "create-admin":
        emp_no, name, pw = args
        init_db()
        with SessionLocal() as s:
            emp = s.scalars(select(Employee).where(Employee.emp_no == emp_no)).first()
            if emp is None:
                emp = Employee(emp_no=emp_no, name=name)
                s.add(emp)
            emp.role, emp.password_hash = "admin", hash_password(pw)
            s.commit()
        print(f"관리자 {name}({emp_no}) 준비 완료")
    elif cmd == "probe":
        out = Path("probe")
        out.mkdir(exist_ok=True)
        c = RouterClient(config.ROUTER)
        c.login()
        print("로그인 성공")
        for name, path in (("syslog", config.ROUTER.syslog_path),
                           ("stations", config.ROUTER.stations_path), *[("extra", p) for p in args]):
            text = c.raw(path)
            f = out / f"{name}-{len(list(out.iterdir()))}.html"
            f.write_text(text, encoding="utf-8")
            print(f"{path} → {f} ({len(text)}자)")
        print("DHCP 줄:", len(c.fetch_syslog()), "/ 접속 MAC:", len(c.fetch_station_macs()))
    elif cmd == "rebuild":
        wd = date.fromisoformat(args[0])
        with SessionLocal() as s:
            n = rebuild_all(s, wd, datetime.now())
            s.commit()
        print(f"{wd} {n}명 재계산")
    elif cmd == "import-fingerprint":
        with SessionLocal() as s:
            n, skipped, _ = import_csv(s, Path(args[0]).read_bytes())
            s.commit()
        print(f"{n}건 가져옴, {skipped}건 건너뜀. rebuild 명령으로 해당 날짜를 다시 계산하세요")
    else:
        print(__doc__)


if __name__ == "__main__":
    main(sys.argv[1:])
