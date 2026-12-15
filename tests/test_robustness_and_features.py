"""Regression tests for CSV robustness fixes and the newer features:
time-left countdowns, filters, JSON/CSV output and the JSON API."""

import csv
import io
import json
from datetime import datetime, timedelta

import pytest

import app as dashboard_app
import sla_report
from sla import (
    evaluate,
    filter_tickets,
    format_duration,
    load_tickets,
    sort_tickets,
    summarise,
)

NOW = datetime(2026, 10, 28, 10, 30)
DEMO_NOW = datetime(2031, 3, 15, 12, 0)


def _fixed(moment):
    class FixedDatetime:
        @staticmethod
        def now():
            return moment
    return FixedDatetime


# --- Bug: Excel "CSV UTF-8" files start with a BOM ------------------------

def test_csv_with_utf8_bom_is_read(write_csv):
    path = write_csv(
        "1,A,P2,email,2026-10-26 09:00,2026-10-26 09:30,2026-10-26 12:00,"
        "resolved,X\n", encoding="utf-8-sig")
    rows = load_tickets(path)
    assert rows[0]["id"] == "1"


def test_cli_accepts_bom_csv(write_csv, capsys):
    path = write_csv(
        "1,A,P2,email,2026-10-26 09:00,2026-10-26 09:30,2026-10-26 12:00,"
        "resolved,X\n", encoding="utf-8-sig")
    assert sla_report.main([str(path), "--now", "2026-10-28 10:30"]) == 0
    assert "met: 1" in capsys.readouterr().out


def test_header_names_with_spaces_are_accepted(write_csv):
    header = ("id, title, priority, channel, created_at, first_response_at, "
              "resolved_at, status, owner\n")
    path = write_csv("1,A,P2,email,2026-10-26 09:00,,,open,X\n", header=header)
    assert load_tickets(path)[0]["owner"] == "X"


def test_non_utf8_file_is_clear_error(write_csv, capsys):
    path = write_csv("1,Café,P2,email,2026-10-26 09:00,,,open,X\n",
                     encoding="latin-1")
    assert sla_report.main([str(path)]) == 2
    assert "not valid UTF-8" in capsys.readouterr().err


# --- Bug: status matching was exact and case-sensitive --------------------

@pytest.mark.parametrize("status", ["resolved", "Resolved", " RESOLVED ",
                                    "closed", "Done", "solved"])
def test_closed_status_variants_count_as_closed(make_row, status):
    result = evaluate(make_row(status=status), NOW)
    assert result["closed"] is True
    assert result["overall"] == "met"
    summary = summarise([result])
    assert summary["closed"] == 1 and summary["open"] == 0
    assert summary["closed_sla_met_pct"] == 100.0


def test_closed_status_without_resolved_at_is_missing(make_row):
    result = evaluate(make_row(status="Closed", resolved_at=""), NOW)
    assert result["resolution_state"] == "missing"
    assert result["overall"] == "missing"


# --- Bug: evaluate() and summarise() disagreed on what "closed" means -----

def test_resolved_at_with_open_status_is_counted_closed(make_row):
    result = evaluate(make_row(status="open"), NOW)
    assert result["overall"] == "met"
    summary = summarise([result])
    assert summary["closed"] == 1 and summary["open"] == 0
    assert summary["closed_sla_met_pct"] == 100.0


# --- Bug: the bundled CSV path depended on the working directory ----------

def test_default_tickets_load_from_any_cwd(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    assert len(load_tickets()) == 8


def test_cli_default_path_from_any_cwd(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    assert sla_report.main(["--now", "2026-10-28 10:30"]) == 0
    assert "Tickets: 8" in capsys.readouterr().out


def test_dashboard_from_any_cwd(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("TICKETS_CSV", raising=False)
    monkeypatch.setattr(dashboard_app, "datetime", _fixed(NOW))
    response = dashboard_app.app.test_client().get("/")
    assert response.status_code == 200
    assert "8 tickets" in response.get_data(as_text=True)


# --- Smaller fixes --------------------------------------------------------

def test_duplicate_ids_are_rejected(write_csv, capsys):
    path = write_csv("1,A,P2,email,2026-10-26 09:00,,,open,X\n"
                     "1,B,P2,email,2026-10-26 09:00,,,open,X\n")
    with pytest.raises(ValueError, match="ticket 1: duplicate ticket id"):
        load_tickets(path)
    assert sla_report.main([str(path)]) == 2
    assert "duplicate ticket id" in capsys.readouterr().err


def test_cli_sorts_like_dashboard_missing_before_at_risk(capsys):
    assert sla_report.main(["--demo", "--now", "2031-03-15 12:00"]) == 0
    lines = capsys.readouterr().out.splitlines()
    table = lines[lines.index(next(line for line in lines
                                   if line.startswith("ID"))) + 1:]
    overall = [line.split()[2] for line in table]
    assert overall == ["breached", "breached", "missing", "at_risk",
                       "at_risk", "on_track", "on_track", "met"]


def test_long_ids_keep_table_aligned(write_csv, capsys):
    path = write_csv("123456,A,P2,email,2026-10-26 09:00,,,open,X\n"
                     "7,B,P2,email,2026-10-26 09:00,,,open,X\n")
    assert sla_report.main([str(path), "--now", "2026-10-26 09:10"]) == 0
    lines = [line for line in capsys.readouterr().out.splitlines()
             if line.startswith(("ID", "123456", "7 "))]
    columns = {line.index("P2") if "P2" in line else line.index("Priority")
               for line in lines}
    assert len(columns) == 1


def test_sort_uses_nearest_deadline_then_numeric_id(make_row):
    rows = [
        make_row(id="10", status="open", first_response_at="", resolved_at="",
                 created_at="2026-10-28 08:00"),
        make_row(id="2", status="open", first_response_at="", resolved_at="",
                 created_at="2026-10-28 09:00"),
        make_row(id="3", status="open", first_response_at="", resolved_at="",
                 created_at="2026-10-28 08:00"),
    ]
    now = datetime(2026, 10, 28, 8, 30)
    ordered = sort_tickets([evaluate(r, now) for r in rows])
    assert [t["id"] for t in ordered] == ["3", "10", "2"]


# --- Feature: time-left countdown -----------------------------------------

@pytest.mark.parametrize("delta, text", [
    (timedelta(minutes=45), "45m"),
    (timedelta(hours=2, minutes=15), "2h 15m"),
    (timedelta(days=3, hours=4, minutes=59), "3d 4h"),
    (timedelta(hours=-1, minutes=-5), "overdue 1h 5m"),
])
def test_format_duration(delta, text):
    assert format_duration(delta) == text


def test_time_left_points_at_next_pending_deadline(make_row):
    # P2 created 09:00: response due 13:00, resolution due next day 09:00.
    row = make_row(status="open", first_response_at="", resolved_at="")
    result = evaluate(row, datetime(2026, 10, 26, 11, 0))
    assert result["next_deadline"] == "2026-10-26 13:00"
    assert result["time_left"] == "2h 0m"

    responded = evaluate(make_row(status="open", resolved_at=""),
                         datetime(2026, 10, 26, 11, 0))
    assert responded["next_deadline"] == "2026-10-27 09:00"
    assert responded["time_left"] == "22h 0m"


def test_time_left_overdue_and_closed(make_row):
    overdue = evaluate(make_row(status="open", resolved_at=""),
                       datetime(2026, 10, 27, 10, 0))
    assert overdue["time_left"] == "overdue 1h 0m"
    closed = evaluate(make_row(), NOW)
    assert closed["next_deadline"] is None and closed["time_left"] is None


# --- Feature: filters -----------------------------------------------------

def _sample():
    return [evaluate(r, NOW) for r in load_tickets()]


def test_filter_tickets_is_case_insensitive_and_combines():
    tickets = _sample()
    assert len(filter_tickets(tickets, owner="bassam")) == 4
    both = filter_tickets(tickets, owner="Bassam", priority="p2")
    assert {t["id"] for t in both} == {"2", "3", "7"}
    assert filter_tickets(tickets, owner="", overall=None) == tickets
    with pytest.raises(ValueError, match="unknown filter"):
        filter_tickets(tickets, colour="red")


def test_cli_filters(capsys):
    assert sla_report.main(["--now", "2026-10-28 10:30",
                            "--owner", "ayesha", "--overall", "met"]) == 0
    out = capsys.readouterr().out
    assert "Tickets: 1" in out
    assert "Weekly report email" in out and "Payment gateway" not in out


def test_dashboard_filters_and_options(monkeypatch):
    monkeypatch.setattr(dashboard_app, "datetime", _fixed(NOW))
    client = dashboard_app.app.test_client()
    content = client.get("/?owner=Ayesha&overall=breached").get_data(as_text=True)
    assert "Showing 3 of 8 tickets." in content
    assert "Bulk import fails" in content
    assert "Login page slow" not in content
    assert '<option value="Ayesha" selected>' in content

    empty = client.get("/?owner=nobody").get_data(as_text=True)
    assert "No tickets match these filters." in empty


def test_dashboard_shows_time_left(monkeypatch):
    monkeypatch.setattr(dashboard_app, "datetime", _fixed(DEMO_NOW))
    content = dashboard_app.app.test_client().get("/?demo=1").get_data(as_text=True)
    assert "Time left" in content
    assert 'class="overdue"' in content


def test_dashboard_error_page_escapes_and_returns_400(write_csv, monkeypatch):
    path = write_csv("<b>1</b>,A,P9,email,2026-10-26 09:00,,,open,X\n")
    monkeypatch.setenv("TICKETS_CSV", str(path))
    response = dashboard_app.app.test_client().get("/")
    assert response.status_code == 400
    body = response.get_data(as_text=True)
    assert "unknown priority" in body and "<b>1</b>" not in body


# --- Feature: JSON API and CLI output formats -----------------------------

def test_api_tickets_json(monkeypatch):
    monkeypatch.setattr(dashboard_app, "datetime", _fixed(NOW))
    data = dashboard_app.app.test_client().get("/api/tickets").get_json()
    assert data["as_of"] == "2026-10-28 10:30"
    assert data["summary"]["by_overall"]["breached"] == 6
    assert len(data["tickets"]) == 8
    assert data["tickets"][0]["overall"] == "breached"


def test_api_tickets_filters_and_demo(monkeypatch):
    monkeypatch.setattr(dashboard_app, "datetime", _fixed(DEMO_NOW))
    data = dashboard_app.app.test_client().get(
        "/api/tickets?demo=1&overall=at_risk").get_json()
    assert data["demo"] is True
    assert [t["overall"] for t in data["tickets"]] == ["at_risk", "at_risk"]


def test_api_error_is_json(write_csv, monkeypatch):
    monkeypatch.setenv("TICKETS_CSV", str(write_csv("", header="id\n")))
    response = dashboard_app.app.test_client().get("/api/tickets")
    assert response.status_code == 400
    assert "missing required column" in response.get_json()["error"]


def test_cli_json_output(capsys):
    assert sla_report.main(["--format", "json", "--now", "2026-10-28 10:30"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["summary"]["total"] == 8
    assert {"id", "overall", "time_left", "closed"} <= set(data["tickets"][0])


def test_cli_csv_output(capsys):
    assert sla_report.main(["--format", "csv", "--now", "2026-10-28 10:30",
                            "--priority", "p1"]) == 0
    rows = list(csv.DictReader(io.StringIO(capsys.readouterr().out)))
    assert [r["id"] for r in rows] == ["5", "1"]
    assert rows[0]["priority"] == "P1"
