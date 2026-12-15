"""Business-hours SLA clock: calendar arithmetic, parsing, and its use in
evaluate(), the CLI, the dashboard and the JSON API.

Dates used: 2026-10-26 Mon, 2026-10-30 Fri, 2026-10-31 Sat,
2026-11-01 Sun, 2026-11-02 Mon.
"""

import json
from datetime import date, datetime, time

import pytest

import app as dashboard_app
import sla_report
from business_hours import (
    ALWAYS_ON,
    BusinessCalendar,
    calendar_from_options,
    parse_holidays,
    parse_hours,
    parse_workdays,
)
from sla import evaluate, load_tickets

CAL = BusinessCalendar()  # Mon-Fri 09:00-17:00


def dt(text):
    return datetime.strptime(text, "%Y-%m-%d %H:%M")


# --- add_hours ------------------------------------------------------------

@pytest.mark.parametrize("start, hours, expected", [
    # inside one working day
    ("2026-10-26 10:00", 4, "2026-10-26 14:00"),
    # lands exactly on closing time: stays there, does not roll over
    ("2026-10-26 13:00", 4, "2026-10-26 17:00"),
    # spills into the next morning
    ("2026-10-26 15:00", 4, "2026-10-27 11:00"),
    # Friday afternoon -> over the weekend -> Monday
    ("2026-10-30 16:00", 4, "2026-11-02 12:00"),
    # created before opening: clock starts at 09:00
    ("2026-10-26 07:30", 1, "2026-10-26 10:00"),
    # created after closing: clock starts next working morning
    ("2026-10-26 18:00", 1, "2026-10-27 10:00"),
    # created on Saturday: clock starts Monday 09:00
    ("2026-10-31 12:00", 8, "2026-11-02 17:00"),
    # 24 business hours = three 8-hour days
    ("2026-10-26 09:00", 24, "2026-10-28 17:00"),
    # fractional hours (at-risk thresholds use these)
    ("2026-10-26 09:00", 0.75, "2026-10-26 09:45"),
    # zero hours: unchanged
    ("2026-10-31 12:00", 0, "2026-10-31 12:00"),
])
def test_add_hours(start, hours, expected):
    assert CAL.add_hours(dt(start), hours) == dt(expected)


def test_add_hours_skips_holidays():
    cal = BusinessCalendar(holidays={date(2026, 11, 2)})  # Monday off
    assert cal.add_hours(dt("2026-10-30 16:00"), 4) == dt("2026-11-03 12:00")


def test_add_hours_custom_week_and_hours():
    # Sun-Thu, 08:00-16:00: Thursday 15:00 + 2h -> Sunday 09:00
    cal = BusinessCalendar.from_strings("08:00-16:00", "sun-thu")
    assert cal.add_hours(dt("2026-10-29 15:00"), 2) == dt("2026-11-01 09:00")


def test_always_on_is_plain_hours():
    assert ALWAYS_ON.add_hours(dt("2026-10-31 12:00"), 4) == dt("2026-10-31 16:00")
    assert ALWAYS_ON.describe().startswith("24/7")


# --- parsing and validation -----------------------------------------------

def test_parse_hours():
    assert parse_hours("09:00-17:00") == (time(9), time(17))
    assert parse_hours(" 8:30 - 16:45 ") == (time(8, 30), time(16, 45))
    with pytest.raises(ValueError, match="expected 'HH:MM-HH:MM'"):
        parse_hours("9 to 5")


@pytest.mark.parametrize("text, days", [
    ("mon-fri", {0, 1, 2, 3, 4}),
    ("Sun-Thu", {6, 0, 1, 2, 3}),          # wraps around the week
    ("mon,wed,fri", {0, 2, 4}),
    ("monday-wednesday,sat", {0, 1, 2, 5}),
])
def test_parse_workdays(text, days):
    assert parse_workdays(text) == days


def test_parse_workdays_rejects_bad_names():
    with pytest.raises(ValueError, match="invalid weekday 'funday'"):
        parse_workdays("mon,funday")
    with pytest.raises(ValueError, match="invalid workdays"):
        parse_workdays(" , ")


def test_parse_holidays():
    assert parse_holidays("") == set()
    assert parse_holidays("2026-12-25, 2026-12-26") == {
        date(2026, 12, 25), date(2026, 12, 26)}
    with pytest.raises(ValueError, match="invalid holiday '25/12/2026'"):
        parse_holidays("25/12/2026")


def test_calendar_rejects_impossible_settings():
    with pytest.raises(ValueError, match="start before they end"):
        BusinessCalendar(time(17), time(9))
    with pytest.raises(ValueError, match="at least one working day"):
        BusinessCalendar(workdays=set())


def test_calendar_from_options():
    assert calendar_from_options() is ALWAYS_ON
    assert calendar_from_options("", "", "") is ALWAYS_ON
    cal = calendar_from_options("09:00-17:00")
    assert cal.workdays == {0, 1, 2, 3, 4}
    with pytest.raises(ValueError, match="only apply with business hours"):
        calendar_from_options(None, "mon-fri")
    with pytest.raises(ValueError, match="only apply with business hours"):
        calendar_from_options(None, None, "2026-12-25")


def test_describe():
    assert CAL.describe() == "business hours Mon-Fri 09:00-17:00"
    cal = BusinessCalendar.from_strings("08:00-12:00", "mon,wed,fri",
                                        "2026-12-25,2026-12-26")
    assert cal.describe() == ("business hours Mon, Wed, Fri 08:00-12:00, "
                              "2 holidays excluded")


# --- evaluate() on the business clock -------------------------------------

def _open(make_row, **kw):
    return make_row(first_response_at="", resolved_at="", status="open", **kw)


def test_weekend_does_not_breach_on_business_clock(make_row):
    # P1 created Friday 16:30: 1h response target.
    row = _open(make_row, priority="P1", created_at="2026-10-30 16:30")
    saturday = dt("2026-10-31 12:00")

    assert evaluate(row, saturday)["response_state"] == "breached"  # 24/7

    result = evaluate(row, saturday, CAL)
    assert result["response_deadline"] == "2026-11-02 09:30"
    assert result["resolution_deadline"] == "2026-11-02 12:30"
    assert result["response_state"] == "on_track"
    assert result["overall"] == "on_track"


def test_at_risk_uses_business_clock(make_row):
    # P1 response window: 1 business hour from Fri 16:30 -> Mon 09:30.
    # Last 25% = the final 15 business minutes, from Mon 09:15.
    row = _open(make_row, priority="P1", created_at="2026-10-30 16:30")
    assert evaluate(row, dt("2026-11-02 09:10"), CAL)["response_state"] == "on_track"
    assert evaluate(row, dt("2026-11-02 09:20"), CAL)["response_state"] == "at_risk"
    assert evaluate(row, dt("2026-11-02 09:31"), CAL)["response_state"] == "breached"


def test_met_vs_breached_on_business_clock(make_row):
    # P2 (4h response) created Mon 15:00 -> due Tue 11:00 on business clock.
    row = make_row(created_at="2026-10-26 15:00",
                   first_response_at="2026-10-27 10:30",
                   resolved_at="2026-10-27 12:00")
    now = dt("2026-10-28 12:00")
    assert evaluate(row, now)["response_state"] == "breached"        # 24/7: due 19:00
    assert evaluate(row, now, CAL)["response_state"] == "met"
    assert evaluate(row, now, CAL)["overall"] == "met"


def test_time_left_is_wall_clock_to_business_deadline(make_row):
    row = _open(make_row, priority="P1", created_at="2026-10-30 16:30")
    result = evaluate(row, dt("2026-10-31 09:30"), CAL)   # Saturday
    assert result["next_deadline"] == "2026-11-02 09:30"
    assert result["time_left"] == "2d 0h"


def test_default_clock_unchanged_for_sample_data():
    now = dt("2026-10-28 10:30")
    rows = load_tickets()
    assert [evaluate(r, now) for r in rows] == \
        [evaluate(r, now, ALWAYS_ON) for r in rows]


# --- CLI ------------------------------------------------------------------

def test_cli_business_hours_changes_result(capsys):
    args = ["--now", "2026-10-28 10:30"]
    assert sla_report.main(args) == 0
    plain = capsys.readouterr().out
    assert "SLA clock: 24/7" in plain and "breached: 6" in plain

    assert sla_report.main(args + ["--business-hours", "09:00-17:00",
                                   "--holidays", "2026-10-27"]) == 0
    out = capsys.readouterr().out
    assert "SLA clock: business hours Mon-Fri 09:00-17:00, 1 holiday excluded" in out
    assert "breached: 1" in out


def test_cli_json_reports_clock(capsys):
    assert sla_report.main(["--format", "json", "--now", "2026-10-28 10:30",
                            "--business-hours", "08:00-18:00",
                            "--workdays", "mon-sat"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["sla_clock"] == "business hours Mon-Sat 08:00-18:00"


@pytest.mark.parametrize("extra, message", [
    (["--business-hours", "nine-five"], "invalid business hours"),
    (["--business-hours", "17:00-09:00"], "start before they end"),
    (["--business-hours", "09:00-17:00", "--workdays", "funday"], "invalid weekday"),
    (["--workdays", "mon-fri"], "only apply with business hours"),
])
def test_cli_rejects_bad_clock_settings(capsys, extra, message):
    with pytest.raises(SystemExit) as exc:
        sla_report.main(["--now", "2026-10-28 10:30"] + extra)
    assert exc.value.code == 2
    assert message in capsys.readouterr().err


# --- dashboard and API ----------------------------------------------------

def _fixed(moment):
    class FixedDatetime:
        @staticmethod
        def now():
            return moment
    return FixedDatetime


@pytest.fixture
def at_snapshot(monkeypatch):
    monkeypatch.setattr(dashboard_app, "datetime", _fixed(dt("2026-10-28 10:30")))
    for var in ("SLA_BUSINESS_HOURS", "SLA_WORKDAYS", "SLA_HOLIDAYS", "TICKETS_CSV"):
        monkeypatch.delenv(var, raising=False)
    return monkeypatch


def test_dashboard_default_clock(at_snapshot):
    content = dashboard_app.app.test_client().get("/").get_data(as_text=True)
    assert "SLA clock: 24/7" in content
    assert "breached: 6" in content


def test_dashboard_and_api_use_env_business_hours(at_snapshot):
    at_snapshot.setenv("SLA_BUSINESS_HOURS", "09:00-17:00")
    at_snapshot.setenv("SLA_HOLIDAYS", "2026-10-27")
    client = dashboard_app.app.test_client()

    content = client.get("/").get_data(as_text=True)
    assert "SLA clock: business hours Mon-Fri 09:00-17:00, 1 holiday excluded" in content
    assert "breached: 1" in content

    data = client.get("/api/tickets").get_json()
    assert data["sla_clock"].startswith("business hours")
    assert data["summary"]["by_overall"]["breached"] == 1


def test_dashboard_bad_env_is_clear_error(at_snapshot):
    at_snapshot.setenv("SLA_BUSINESS_HOURS", "whenever")
    client = dashboard_app.app.test_client()
    response = client.get("/")
    assert response.status_code == 503
    assert "invalid SLA clock settings" in response.get_data(as_text=True)
    api = client.get("/api/tickets")
    assert api.status_code == 503
    assert "invalid business hours" in api.get_json()["error"]
