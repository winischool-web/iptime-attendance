"""ipTIME 공유기 관리페이지에서 시스템 로그와 접속 단말 목록을 읽는다.

AX2004T에는 원격 syslog 메뉴가 없으므로 관리페이지를 주기적으로 읽는다.
펌웨어마다 주소와 응답 형식이 다를 수 있어, 로그인 방식과 페이지 주소는
설정(.env)으로 바꿀 수 있게 하고, 응답에서는 MAC 주소 패턴만 뽑아 쓴다.
`python -m app.cli probe` 로 실제 응답을 저장해 설정을 맞춘다.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime

import httpx

MAC_RE = re.compile(r"(?<![0-9A-Fa-f])((?:[0-9A-Fa-f]{2}[:-]){5}[0-9A-Fa-f]{2})(?![0-9A-Fa-f])")
# 예: "2026-12-17 08:51:02 DHCP 서버가 IP 할당함: 192.168.0.23 (MAC : AA-BB-CC-DD-EE-FF)"
DHCP_RE = re.compile(
    r"DHCP 서버가 IP 할당함\s*:\s*(?P<ip>\d{1,3}(?:\.\d{1,3}){3})\s*\(MAC\s*:\s*(?P<mac>[0-9A-Fa-f:-]{17})\)"
)
TS_RE = re.compile(r"(?P<ts>\d{4}[-./]\d{2}[-./]\d{2}[ T]\d{2}:\d{2}:\d{2})")


def normalize_mac(mac: str) -> str:
    """'aa-bb-cc-dd-ee-ff' → 'AA:BB:CC:DD:EE:FF'"""
    return mac.replace("-", ":").upper()


def is_random_mac(mac: str) -> bool:
    """로컬 관리(랜덤) MAC인지: 첫 바이트의 두 번째 비트가 1 (두 번째 글자가 2, 6, A, E)."""
    return bool(int(normalize_mac(mac)[0:2], 16) & 0x02)


@dataclass(frozen=True)
class DhcpLog:
    occurred_at: datetime | None
    ip: str
    mac: str
    raw: str


def parse_dhcp_logs(text: str) -> list[DhcpLog]:
    """시스템 로그 텍스트(HTML이어도 됨)에서 DHCP 할당 줄을 뽑는다."""
    text = re.sub(r"<br\s*/?>|</tr>|</li>|\\n", "\n", text, flags=re.I)
    text = re.sub(r"<[^>]+>", " ", text)
    out = []
    for line in text.splitlines():
        m = DHCP_RE.search(line)
        if not m:
            continue
        ts = None
        t = TS_RE.search(line)
        if t:
            raw_ts = re.sub(r"[./]", "-", t.group("ts")).replace("T", " ")
            ts = datetime.strptime(raw_ts, "%Y-%m-%d %H:%M:%S")
        out.append(DhcpLog(ts, m.group("ip"), normalize_mac(m.group("mac")), " ".join(line.split())))
    return out


def parse_station_macs(text: str, exclude: set[str] = frozenset()) -> set[str]:
    """접속 단말 목록 응답에서 MAC 주소를 모두 뽑는다 (공유기 자신의 MAC은 exclude)."""
    found = {normalize_mac(m) for m in MAC_RE.findall(text)}
    return found - {normalize_mac(m) for m in exclude}


@dataclass
class RouterConfig:
    base_url: str  # 예: http://192.168.0.1
    username: str
    password: str
    login_mode: str = "json"  # json: /cgi/service.cgi 세션 로그인, form: 구형 login_handler.cgi
    syslog_path: str = "/sess-bin/timepro.cgi?tmenu=sysconf&smenu=syslog"
    stations_path: str = "/sess-bin/timepro.cgi?tmenu=netconf&smenu=lan_pcinfo"
    exclude_macs: tuple[str, ...] = ()
    timeout: float = 10.0


class RouterClient:
    def __init__(self, cfg: RouterConfig, transport: httpx.BaseTransport | None = None):
        self.cfg = cfg
        self.http = httpx.Client(base_url=cfg.base_url, timeout=cfg.timeout,
                                 transport=transport, follow_redirects=True,
                                 headers={"Referer": cfg.base_url + "/"})
        self.logged_in = False

    def login(self) -> None:
        c = self.cfg
        if c.login_mode == "json":
            r = self.http.post("/cgi/service.cgi", json={
                "method": "session/login",
                "params": {"id": c.username, "pw": c.password},
            })
        else:
            r = self.http.post("/sess-bin/login_handler.cgi", data={
                "init_status": "1", "captcha_on": "0",
                "username": c.username, "passwd": c.password,
            })
            # 구형 펌웨어는 응답 스크립트 안에 세션 ID를 넣어 준다
            m = re.search(r"setCookie\('([^']+)'\)", r.text)
            if m:
                self.http.cookies.set("efm_session_id", m.group(1))
        r.raise_for_status()
        if "error" in r.text.lower() and "session" not in r.text.lower():
            raise RuntimeError(f"공유기 로그인 실패: {r.text[:200]}")
        self.logged_in = True

    def _get(self, path: str) -> str:
        if not self.logged_in:
            self.login()
        r = self.http.get(path)
        if r.status_code in (401, 403) or "login" in str(r.url).lower():
            self.login()
            r = self.http.get(path)
        r.raise_for_status()
        return r.text

    def fetch_syslog(self) -> list[DhcpLog]:
        return parse_dhcp_logs(self._get(self.cfg.syslog_path))

    def fetch_station_macs(self) -> set[str]:
        return parse_station_macs(self._get(self.cfg.stations_path), set(self.cfg.exclude_macs))

    def raw(self, path: str) -> str:
        return self._get(path)

    def close(self) -> None:
        self.http.close()
