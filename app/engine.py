"""출퇴근·외출·외근 판정 엔진.

DB나 네트워크에 의존하지 않는 순수 함수만 둔다. 입력은 한 직원의 하루(근무일)
동안의 Wi-Fi 접속 구간, 승인된 외근 구간, 지문기 기록이고 출력은 DayResult다.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta


@dataclass(frozen=True)
class Rules:
    """판정 기준. 관리 화면에서 바꿀 수 있는 값들."""

    grace: timedelta = timedelta(minutes=15)  # 이만큼 안 보여도 같은 사내 구간으로 본다
    day_boundary: time = time(5, 0)  # 근무일이 바뀌는 시각
    work_start: time = time(9, 0)
    work_end: time = time(18, 0)
    outing_min: timedelta = timedelta(minutes=30)  # 이보다 짧은 부재는 무시
    lunch_start: time = time(12, 0)
    lunch_end: time = time(13, 0)
    unconfirmed_min: timedelta = timedelta(hours=2)  # 신청 없는 긴 부재 → 미확인
    checkout_confirm_after: timedelta = timedelta(hours=2)  # 이탈 후 이만큼 지나면 퇴근 확정
    mismatch_alert: timedelta = timedelta(minutes=30)  # 지문기와 Wi-Fi 시각 차이 경고


@dataclass(frozen=True)
class Interval:
    start: datetime
    end: datetime

    @property
    def length(self) -> timedelta:
        return self.end - self.start


@dataclass
class Event:
    type: str  # 출근 / 퇴근 / 외출 / 외근
    start: datetime
    end: datetime | None = None
    note: str = ""


@dataclass
class DayResult:
    work_date: date
    check_in: datetime | None = None
    check_out: datetime | None = None
    check_out_final: bool = False
    wifi_check_in: datetime | None = None
    wifi_check_out: datetime | None = None
    fp_check_in: datetime | None = None
    fp_check_out: datetime | None = None
    status: str = "기록없음"
    events: list[Event] = field(default_factory=list)
    flags: list[str] = field(default_factory=list)


def work_window(work_date: date, rules: Rules) -> Interval:
    start = datetime.combine(work_date, rules.day_boundary)
    return Interval(start, start + timedelta(days=1))


def work_date_of(ts: datetime, rules: Rules) -> date:
    """시각이 속한 근무일. 새벽 05:00 이전은 전날 근무일."""
    if ts.time() < rules.day_boundary:
        return (ts - timedelta(days=1)).date()
    return ts.date()


def merge_presence(intervals: list[Interval], grace: timedelta) -> list[Interval]:
    """겹치거나 grace 이내로 떨어진 접속 구간을 하나로 합친다."""
    merged: list[Interval] = []
    for iv in sorted(intervals, key=lambda i: i.start):
        if merged and iv.start - merged[-1].end <= grace:
            last = merged[-1]
            merged[-1] = Interval(last.start, max(last.end, iv.end))
        else:
            merged.append(iv)
    return merged


def _overlap(a: Interval, b: Interval) -> timedelta:
    s, e = max(a.start, b.start), min(a.end, b.end)
    return max(e - s, timedelta(0))


def _clip(intervals: list[Interval], window: Interval) -> list[Interval]:
    out = []
    for iv in intervals:
        s, e = max(iv.start, window.start), min(iv.end, window.end)
        if s <= e:
            out.append(Interval(s, e))
    return out


def judge_day(
    work_date: date,
    presence: list[Interval],
    rules: Rules = Rules(),
    field_work: list[Interval] = (),
    fp_punches: list[tuple[datetime, str]] = (),
    now: datetime | None = None,
) -> DayResult:
    """한 직원의 하루 근태를 판정한다.

    presence: Wi-Fi 접속 구간(DHCP 기록은 길이 0인 구간). 겹쳐도 된다.
    field_work: 승인된 외근 구간.
    fp_punches: 지문기 기록 (시각, '출근'|'퇴근'|기타).
    now: 판정 시각. None이면 하루가 끝난 것으로 보고 모두 확정한다.
    """
    window = work_window(work_date, rules)
    now = now or window.end
    res = DayResult(work_date)
    sessions = merge_presence(_clip(presence, window), rules.grace)
    field_work = _clip(list(field_work), window)

    fp_in = [t for t, k in fp_punches if k == "출근" and window.start <= t < window.end]
    fp_out = [t for t, k in fp_punches if k == "퇴근" and window.start <= t < window.end]
    res.fp_check_in = min(fp_in) if fp_in else None
    res.fp_check_out = max(fp_out) if fp_out else None

    if sessions:
        res.wifi_check_in = sessions[0].start
        last_end = sessions[-1].end
        # 마지막으로 보인 뒤 충분히 지났거나 근무일이 끝났으면 퇴근 확정
        if now >= last_end + rules.checkout_confirm_after or now >= window.end:
            res.wifi_check_out = last_end

    # 지문기 우선, 없으면 Wi-Fi로 보완
    res.check_in = res.fp_check_in or res.wifi_check_in
    if res.fp_check_in is None and res.wifi_check_in is not None and fp_punches:
        res.flags.append("출근 지문 누락: Wi-Fi로 자동 보완")
    res.check_out = res.fp_check_out or res.wifi_check_out
    if res.fp_check_out is None and res.wifi_check_out is not None and fp_punches:
        res.flags.append("퇴근 지문 누락: Wi-Fi로 자동 보완")
    res.check_out_final = res.check_out is not None

    for label, fp, wifi in (("출근", res.fp_check_in, res.wifi_check_in),
                            ("퇴근", res.fp_check_out, res.wifi_check_out)):
        if fp and wifi and abs(fp - wifi) >= rules.mismatch_alert:
            res.flags.append(f"{label} 시각 차이: 지문 {fp:%H:%M}, Wi-Fi {wifi:%H:%M}")

    if res.check_in is None:
        if field_work:
            res.status = "외근"
            res.events = [Event("외근", fw.start, fw.end, "종일 외근") for fw in field_work]
        return res

    res.events.append(Event("출근", res.check_in))

    # 사내 구간 사이의 부재를 외출/외근으로 분류
    lunch = Interval(datetime.combine(work_date, rules.lunch_start),
                     datetime.combine(work_date, rules.lunch_end))
    for prev, nxt in zip(sessions, sessions[1:]):
        gap = Interval(prev.end, nxt.start)
        _classify_gap(gap, res, rules, field_work, lunch)

    # 마지막 이탈 뒤 외근 신청이 있으면 외근 후 직퇴
    if sessions and res.wifi_check_out is not None:
        tail = Interval(sessions[-1].end, window.end)
        for fw in field_work:
            if _overlap(tail, fw) > timedelta(0):
                res.events.append(Event("외근", max(fw.start, tail.start), fw.end, "외근 후 직퇴"))

    if res.check_out is not None:
        res.events.append(Event("퇴근", res.check_out))

    res.status = _status(res, rules, work_date, field_work)
    return res


def _classify_gap(gap: Interval, res: DayResult, rules: Rules,
                  field_work: list[Interval], lunch: Interval) -> None:
    fw_overlap = sum((_overlap(gap, fw) for fw in field_work), timedelta(0))
    if fw_overlap > timedelta(0):
        res.events.append(Event("외근", gap.start, gap.end, "승인된 외근"))
        return
    effective = gap.length - _overlap(gap, lunch)
    if effective < rules.outing_min:
        return
    if effective >= rules.unconfirmed_min:
        res.events.append(Event("외출", gap.start, gap.end, "미확인 부재: 외근 신청 없음"))
        res.flags.append(f"미확인 부재 {gap.start:%H:%M}~{gap.end:%H:%M}")
    else:
        res.events.append(Event("외출", gap.start, gap.end))


def _status(res: DayResult, rules: Rules, work_date: date,
            field_work: list[Interval]) -> str:
    parts = []
    start = datetime.combine(work_date, rules.work_start)
    end = datetime.combine(work_date, rules.work_end)
    covered_start = any(fw.start <= start < fw.end for fw in field_work)
    if res.check_in and res.check_in > start and not covered_start:
        parts.append("지각")
    if res.check_out is None:
        return "·".join(parts) if parts else "근무중"
    direct_leave = any(e.type == "외근" and e.note == "외근 후 직퇴" for e in res.events)
    if res.check_out < end and not direct_leave:
        parts.append("조퇴")
    return "·".join(parts) if parts else "정상"
