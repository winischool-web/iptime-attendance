import httpx

from app.iptime import (RouterClient, RouterConfig, is_random_mac, normalize_mac,
                        parse_dhcp_logs, parse_station_macs)

SYSLOG = """<tr><td>2026-12-17 08:51:02</td><td>DHCP 서버가 IP 할당함: 192.168.0.23 (MAC : AA-BB-CC-DD-EE-01)</td></tr>
<tr><td>2026-12-17 08:52:10</td><td>관리자가 시스템을 재시작함</td></tr>
<tr><td>2026/12/17 09:01:00</td><td>DHCP 서버가 IP 할당함: 192.168.0.24 (MAC : 3a-bb-cc-dd-ee-02)</td></tr>"""


def test_parse_dhcp_logs():
    logs = parse_dhcp_logs(SYSLOG)
    assert [(lg.ip, lg.mac, lg.occurred_at.strftime("%H:%M")) for lg in logs] == [
        ("192.168.0.23", "AA:BB:CC:DD:EE:01", "08:51"), ("192.168.0.24", "3A:BB:CC:DD:EE:02", "09:01")]


def test_parse_station_macs_excludes_router():
    text = '{"list":[{"mac":"aa:bb:cc:dd:ee:01"},{"mac":"11-22-33-44-55-66"}]} 00:11:22:33:44:55'
    assert parse_station_macs(text, {"00:11:22:33:44:55"}) == {"AA:BB:CC:DD:EE:01", "11:22:33:44:55:66"}


def test_random_mac():
    assert is_random_mac("3A:BB:CC:DD:EE:02") and not is_random_mac("AA:BB:CC:DD:EE:01".replace("AA", "A8"))
    assert normalize_mac("aa-bb-cc-dd-ee-ff") == "AA:BB:CC:DD:EE:FF"


def test_client_relogs_in_and_fetches():
    calls = []

    def handler(req: httpx.Request):
        calls.append(req.url.path)
        if req.url.path == "/cgi/service.cgi":
            return httpx.Response(200, json={"result": "done"})
        if "syslog" in str(req.url):
            return httpx.Response(200, text=SYSLOG)
        return httpx.Response(200, text="AA:BB:CC:DD:EE:01")

    c = RouterClient(RouterConfig("http://router", "admin", "pw"), transport=httpx.MockTransport(handler))
    assert len(c.fetch_syslog()) == 2
    assert c.fetch_station_macs() == {"AA:BB:CC:DD:EE:01"}
    assert calls.count("/cgi/service.cgi") == 1
