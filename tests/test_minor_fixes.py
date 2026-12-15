"""Regression tests: CSV formula injection, error statuses, weekday names."""

import csv
import io

import pytest

import app as dashboard_app
import sla_report
from business_hours import parse_workdays


@pytest.mark.parametrize("title", ["=2+5", "+2+5", "-2+5", "@SUM(A1)", "  =cmd"])
def test_csv_export_neutralises_formula_titles(write_csv, capsys, title):
    path = write_csv(
        f'1,"{title}",P2,email,2026-10-26 09:00,,,open,X\n')
    assert sla_report.main(
        ["--format", "csv", "--now", "2026-10-28 10:30", str(path)]) == 0
    rows = list(csv.DictReader(io.StringIO(capsys.readouterr().out)))
    assert rows[0]["title"] == "'" + title


def test_missing_tickets_file_is_503_without_path(monkeypatch):
    monkeypatch.setenv("TICKETS_CSV", "/nonexistent/secret-dir/tickets.csv")
    client = dashboard_app.app.test_client()
    response = client.get("/")
    assert response.status_code == 503
    assert "secret-dir" not in response.get_data(as_text=True)
    api = client.get("/api/tickets")
    assert api.status_code == 503
    assert "secret-dir" not in api.get_json()["error"]


@pytest.mark.parametrize("bad", ["monx", "mondayx", "tues", "funday"])
def test_weekday_names_must_be_exact(bad):
    with pytest.raises(ValueError, match="invalid weekday"):
        parse_workdays(bad)


def test_weekday_full_names_accepted():
    assert parse_workdays("monday-friday") == {0, 1, 2, 3, 4}
    assert parse_workdays("mon,wednesday,fri") == {0, 2, 4}
