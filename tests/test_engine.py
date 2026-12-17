from datetime import date, datetime, timedelta

from app.engine import Interval, Rules, judge_day, merge_presence, work_date_of

D = date(2026, 12, 17)
R = Rules()


def t(hm: str, day: date = D) -> datetime:
    h, m = map(int, hm.split(":"))
    return datetime(day.year, day.month, day.day, h, m)


def iv(a: str, b: str) -> Interval:
    return Interval(t(a), t(b))


def types(res):
    return [(e.type, e.start.strftime("%H:%M"), e.end.strftime("%H:%M") if e.end else None) for e in res.events]


def test_merge_absorbs_short_sleep_gaps():
    m = merge_presence([iv("08:50", "10:00"), iv("10:10", "12:00")], timedelta(minutes=15))
    assert m == [iv("08:50", "12:00")]


def test_normal_day():
    r = judge_day(D, [iv("08:50", "18:10")])
    assert r.check_in == t("08:50") and r.check_out == t("18:10")
    assert r.status == "정상"
    assert types(r) == [("출근", "08:50", None), ("퇴근", "18:10", None)]


def test_late_and_early_leave():
    r = judge_day(D, [iv("09:20", "17:00")])
    assert r.status == "지각·조퇴"


def test_lunch_absence_is_not_outing():
    r = judge_day(D, [iv("08:50", "12:05"), iv("12:55", "18:05")])
    assert [e.type for e in r.events] == ["출근", "퇴근"]


def test_outing_detected():
    r = judge_day(D, [iv("08:50", "14:00"), iv("15:00", "18:05")])
    assert ("외출", "14:00", "15:00") in types(r)
    assert r.flags == []


def test_long_absence_without_request_is_flagged():
    r = judge_day(D, [iv("08:50", "13:30"), iv("16:00", "18:05")])
    assert any(e.type == "외출" and "미확인" in e.note for e in r.events)
    assert any("미확인 부재" in f for f in r.flags)


def test_absence_with_approved_field_work():
    r = judge_day(D, [iv("08:50", "13:30"), iv("16:00", "18:05")], field_work=[iv("13:30", "16:00")])
    assert ("외근", "13:30", "16:00") in types(r)
    assert r.flags == []


def test_field_work_then_direct_leave():
    r = judge_day(D, [iv("08:50", "14:00")], field_work=[iv("14:00", "18:00")])
    assert ("외근", "14:00", "18:00") in types(r)
    assert r.status == "정상"


def test_checkout_not_final_while_recent():
    r = judge_day(D, [iv("08:50", "15:00")], now=t("16:00"))
    assert r.check_out is None and r.status == "근무중"
    r2 = judge_day(D, [iv("08:50", "15:00")], now=t("17:30"))
    assert r2.check_out == t("15:00") and r2.status == "조퇴"


def test_fingerprint_takes_priority_and_mismatch_flagged():
    r = judge_day(D, [iv("08:10", "18:10")], fp_punches=[(t("08:55"), "출근"), (t("18:12"), "퇴근")])
    assert r.check_in == t("08:55") and r.wifi_check_in == t("08:10")
    assert any("출근 시각 차이" in f for f in r.flags)


def test_missing_fingerprint_filled_by_wifi():
    r = judge_day(D, [iv("08:50", "18:10")], fp_punches=[(t("08:52"), "출근")])
    assert r.check_out == t("18:10")
    assert any("퇴근 지문 누락" in f for f in r.flags)


def test_no_records():
    r = judge_day(D, [])
    assert r.status == "기록없음" and r.events == []


def test_night_belongs_to_previous_work_day():
    assert work_date_of(datetime(2026, 12, 18, 2, 0), R) == D
    nxt = D + timedelta(days=1)
    r = judge_day(D, [Interval(t("20:00"), datetime(2026, 12, 18, 1, 30))])
    assert r.check_out == datetime(2026, 12, 18, 1, 30)
    assert judge_day(nxt, [Interval(t("20:00"), datetime(2026, 12, 18, 1, 30))]).check_in is None


def test_dhcp_points_count_as_presence():
    r = judge_day(D, [iv("08:47", "08:47"), iv("08:55", "18:00")])
    assert r.check_in == t("08:47")
