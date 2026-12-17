# ipTIME 출퇴근 자동 기록

정문 ipTIME 공유기(AX2004T)의 접속 기록으로 출근·퇴근·외출·외근을 자동 판정해 MariaDB에 저장합니다.
직원 휴대폰 MAC은 **직원 동의를 받은 경우에만** 등록·수집합니다. 설계 배경은 프로젝트의 설계안 문서를 참고하세요.

## 구성

| 구성 | 파일 | 하는 일 |
| --- | --- | --- |
| 수집기 | `app/collector.py` | 1분마다 공유기 관리페이지에서 시스템 로그(DHCP 할당)와 접속 단말 목록을 읽어 `wifi_events`에 저장, 5분마다 오늘 근태 재계산 |
| 판정 엔진 | `app/engine.py` | 접속 구간 → 출근/퇴근/외출/외근 판정 (DB와 무관한 순수 함수) |
| 관리 웹 | `app/web.py` | 동의·MAC 등록, 별도 접속 로그 화면, 근태 조회·정정·CSV 내려받기, 외근 신청·승인, 지문기 CSV 올리기 |
| 공유기 연동 | `app/iptime.py` | 관리페이지 로그인과 응답 해석 |

AX2004T에는 원격 syslog 메뉴가 없어서, 관리페이지를 주기적으로 읽는 방식입니다.

## 서버 설치 (Ubuntu 24.04)

```bash
sudo apt install -y python3-venv mariadb-server git iputils-ping
sudo useradd -r -m -d /opt/iptime-attendance attendance
sudo -u attendance git clone <저장소 주소> /opt/iptime-attendance
cd /opt/iptime-attendance
sudo -u attendance python3 -m venv .venv
sudo -u attendance .venv/bin/pip install -r requirements.txt

# DB
sudo mariadb -e "CREATE DATABASE attendance CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;
  CREATE USER 'attendance'@'localhost' IDENTIFIED BY 'DB비밀번호';
  GRANT ALL ON attendance.* TO 'attendance'@'localhost';"

# 설정
sudo -u attendance cp .env.example .env && sudo chmod 600 .env   # 값 채우기
sudo -u attendance .venv/bin/python -m app.cli init-db
sudo -u attendance .venv/bin/python -m app.cli create-admin 0001 관리자 '관리자비밀번호'
```

### 공유기 주소 맞추기 (처음 한 번)

ipTIME 펌웨어마다 관리페이지 주소가 달라 실제 응답을 보고 맞춰야 합니다.

```bash
sudo -u attendance .venv/bin/python -m app.cli probe
```

`probe/` 폴더에 저장된 응답에 `DHCP 서버가 IP 할당함` 줄과 휴대폰 MAC 목록이 들어 있으면 됩니다.
로그인이 실패하거나 내용이 비어 있으면 `.env`의 `ROUTER_LOGIN_MODE`, `ROUTER_SYSLOG_PATH`,
`ROUTER_STATIONS_PATH`를 바꿔 다시 실행합니다. 브라우저 개발자 도구(F12 → 네트워크)에서 관리페이지의
'시스템 로그'와 '접속 단말 정보' 화면을 열 때 호출되는 주소를 보면 찾을 수 있습니다.
공유기 자신의 MAC이 목록에 섞이면 `ROUTER_EXCLUDE_MACS`에 넣습니다.

### 서비스 등록

```bash
sudo cp deploy/*.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now attendance-collector attendance-web
journalctl -u attendance-collector -f    # "접속 N대 …" 로그가 1분마다 나오면 정상
```

관리 웹: `http://서버IP:8000` (사내망에서만 열리도록 방화벽 설정: `sudo ufw allow from 192.168.0.0/24 to any port 8000`)

## 직원 등록 흐름

1. 관리자가 '직원·기기' 화면에서 직원을 추가하고 **코드 발급**을 누릅니다 (24시간 유효, 1회용).
2. 직원은 회사 Wi-Fi에 연결한 휴대폰으로 `http://서버IP:8000/register`를 열고 사번과 코드를 입력합니다.
3. 동의 화면에서 서버가 그 휴대폰의 MAC을 자동으로 찾아 보여 주고, 직원이 동의하면 저장합니다.
   동의하지 않으면 아무것도 저장하지 않고 지문기로 기록하면 된다고 안내합니다.
4. 아이폰은 회사 Wi-Fi의 '비공개 Wi-Fi 주소'를 **고정**으로 두도록 안내합니다.
5. 직원은 '내 정보'에서 언제든 동의를 철회할 수 있고, 철회 즉시 수집이 멈춥니다.

## 판정 규칙 (기본값, `.env`에서 변경)

- 마지막으로 보인 뒤 15분 안에 다시 보이면 계속 사내에 있던 것으로 봄 (휴대폰 절전 대응)
- 근무일은 05:00에 바뀜. 출근 = 그날 첫 접속, 09:00 이후면 지각
- 30분 이상 자리를 비우고 돌아오면 외출. 점심시간(12~13시) 부재는 제외
- 승인된 외근 시간과 겹치는 부재는 외근. 신청 없이 2시간 넘게 비우면 '미확인 부재'로 표시
- 마지막 이탈 후 2시간이 지나거나 근무일이 끝나면 퇴근 확정
- 지문기 기록이 있으면 지문 시각을 우선하고, 30분 넘게 차이 나면 '확인 필요'로 표시
- 관리자가 정정한 날은 자동 판정이 덮어쓰지 않음 (정정 이력은 `corrections`에 남음)

## 지문기 연동 (선택)

지문기 모델이 확인되기 전까지는 지문기 프로그램에서 내보낸 CSV를 '직원·기기' 화면에서 올립니다.
열 이름: `사번`, `일시`(2026-12-17 08:55), `구분`(출근/퇴근/외출/복귀). UTF-8 또는 CP949 모두 됩니다.

## 개인정보 보호

- 미등록 기기의 MAC은 원래 값을 저장하지 않고 해시로만 남기며 7일 뒤 지웁니다.
- 원본 접속 기록은 90일 뒤 지웁니다 (동의서 문구와 같게 유지).
- 로그인, 조회, 정정, 내려받기는 모두 `access_logs`에 남습니다.
- 직원은 본인 기록만 볼 수 있고, 전체 조회는 관리자·인사 역할만 가능합니다.
- 도입 전 노사협의회 협의(상시 30명 이상)와 동의서 문안의 노무사 검토를 권장합니다.

## 개발

```bash
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt pytest httpx2
.venv/bin/python -m pytest              # SQLite로 실행
TEST_DATABASE_URL='mysql+pymysql://…' .venv/bin/python -m pytest   # MariaDB로 실행
```
