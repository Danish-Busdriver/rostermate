from pathlib import Path

import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import app as app_module
from app import build_event_from_shift, list_driver_ids, navigate_selfservice_month, open_selfservice_calendar, parse_selfservice_calendar_pages, perform_background_selfservice_login, select_next_calendar_events, selfservice_login_form_visible, software_info, sync_schedule, write_outputs
from sync import fetch_status_is_error, run_initial_sync


def test_background_fetch_uses_offscreen_headed_browser(monkeypatch):
    calls = []

    def fake_fetch(days_ahead, driver_id, **kwargs):
        calls.append((days_ahead, driver_id, kwargs))
        return [{"id": "shift"}], "ok"

    monkeypatch.setattr(app_module, "fetch_selfservice_schedule", fake_fetch)

    events, status = app_module.fetch_schedule_with_retry(30, "1234")

    assert events == [{"id": "shift"}]
    assert status == "ok"
    assert calls == [(30, "1234", {"headless": True})]


def test_build_event_from_shift_handles_regular_and_all_day_shifts():
    regular = build_event_from_shift({"id": "DO_afløs", "from": "05:15", "to": "13:02"}, "2026-07-08")
    assert regular["title"] == "DO_afløs"
    assert regular["all_day"] is False
    assert regular["start"].startswith("2026-07-08T05:15")

    holiday = build_event_from_shift({"id": "Fri", "from": "", "to": ""}, "2026-07-10")
    assert holiday["all_day"] is True
    assert holiday["start"].startswith("2026-07-10")
    assert regular["id"] != build_event_from_shift(
        {"id": "DO_afløs", "from": "05:15", "to": "13:02"}, "2026-07-09"
    )["id"]


def test_selfservice_parser_combines_months_and_uses_exact_workday_dates():
    july_html = """
    <div data-workday-date="20260731">
      <div class="AssignmentsView"><table><tr><td>ID: DO_afløs</td></tr><tr><td>Fra: 5:00</td><td>Til: 13:00</td></tr></table></div>
    </div>
    """
    august_html = """
    <div data-workday-date="20260801">
      <div class="AssignmentsView"><table><tr><td>ID: DO_afløs</td></tr><tr><td>Fra: 6:00</td><td>Til: 14:00</td></tr></table></div>
    </div>
    <div data-workday-date="20260802">
      <div class="AssignmentsView"><table><tr><td>Fri</td></tr></table></div>
    </div>
    """

    events = parse_selfservice_calendar_pages(
        [july_html, august_html],
        app_module.date(2026, 7, 31),
        app_module.date(2026, 8, 2),
    )

    assert [event["date"] for event in events] == ["2026-07-31", "2026-08-01", "2026-08-02"]
    assert events[1]["start"] == "2026-08-01T06:00:00"
    assert events[2]["all_day"] is True


def test_selfservice_month_navigation_reads_actual_month_and_uses_next_button():
    class CalendarLocator:
        def __init__(self, page):
            self.page = page

        def get_attribute(self, name):
            return str(self.page.year if name == "data-year" else self.page.month)

    class NavigationLocator:
        def __init__(self, page, selector):
            self.page = page
            self.selector = selector
            self.first = self

        def click(self, **_kwargs):
            self.page.clicked.append(self.selector)
            if "Next" in self.selector:
                self.page.month += 1
            else:
                self.page.month -= 1

    class Page:
        year = 2026
        month = 7

        def __init__(self):
            self.clicked = []

        def wait_for_selector(self, *_args, **_kwargs):
            pass

        def locator(self, selector):
            if selector == "#Calendar":
                return CalendarLocator(self)
            return NavigationLocator(self, selector)

        def wait_for_function(self, *_args, **_kwargs):
            pass

        def evaluate(self, *_args, **_kwargs):
            raise AssertionError("Dropdown fallback should not be needed")

    page = Page()
    navigate_selfservice_month(page, 2026, 8)

    assert (page.year, page.month) == (2026, 8)
    assert page.clicked == ["#NextMonth:visible"]


def test_selfservice_month_navigation_uses_dropdown_when_windows_layout_has_no_button():
    class Locator:
        first = None

        def __init__(self, page, calendar=False):
            self.page = page
            self.calendar = calendar
            self.first = self

        def get_attribute(self, name):
            return str(self.page.year if name == "data-year" else self.page.month)

        def click(self, **_kwargs):
            raise TimeoutError("#NextMonth is not available")

    class Page:
        year = 2026
        month = 7

        def wait_for_selector(self, *_args, **_kwargs):
            pass

        def locator(self, selector):
            return Locator(self, calendar=selector == "#Calendar")

        def evaluate(self, _script, target):
            self.year = target["year"]
            self.month = target["month"]
            return True

        def wait_for_function(self, *_args, **_kwargs):
            pass

    page = Page()
    navigate_selfservice_month(page, 2026, 8)

    assert (page.year, page.month) == (2026, 8)


def test_selfservice_calendar_opens_assignments_when_login_lands_on_home_page():
    class Locator:
        def count(self):
            return 0

    class Page:
        def __init__(self):
            self.calendar_ready = False
            self.visited = []

        def wait_for_selector(self, selector, **_kwargs):
            if selector == "#Calendar" and not self.calendar_ready:
                raise TimeoutError("calendar is not on the home page")

        def locator(self, _selector):
            return Locator()

        def goto(self, url, **_kwargs):
            self.visited.append(url)
            self.calendar_ready = True

    page = Page()
    open_selfservice_calendar(page, "https://selfservice.example.test")

    assert page.visited == ["https://selfservice.example.test/Assignments"]


def test_selfservice_calendar_reports_expired_session_before_navigation():
    class Locator:
        def count(self):
            return 1

    class Page:
        def wait_for_selector(self, *_args, **_kwargs):
            raise TimeoutError("calendar is missing")

        def locator(self, _selector):
            return Locator()

    try:
        open_selfservice_calendar(Page(), "https://selfservice.example.test")
    except RuntimeError as exc:
        assert "sessionen er udløbet" in str(exc)
    else:
        raise AssertionError("An expired SelfService session should be reported")


def test_selfservice_calendar_ignores_hidden_login_fields_after_successful_login():
    class Locator:
        def __init__(self, selector):
            self.selector = selector

        def count(self):
            return 0 if ":visible" in self.selector else 2

    class Page:
        def __init__(self):
            self.calendar_ready = False

        def wait_for_selector(self, selector, **_kwargs):
            if selector == "#Calendar" and not self.calendar_ready:
                raise TimeoutError("calendar is not ready")

        def locator(self, selector):
            return Locator(selector)

        def goto(self, _url, **_kwargs):
            self.calendar_ready = True

    open_selfservice_calendar(Page(), "https://selfservice.example.test")


def test_background_login_uses_fields_and_waits_for_authenticated_marker():
    class Locator:
        first = None

        def __init__(self, page, selector):
            self.page = page
            self.selector = selector
            self.first = self

        def count(self):
            return 0 if self.page.authenticated else 2

        def fill(self, value):
            self.page.filled[self.selector] = value

        def press_sequentially(self, value, **_kwargs):
            self.page.filled[self.selector] = value

        def press(self, key):
            assert key == "Enter"
            self.page.submissions += 1
            self.page.authenticated = True

        def click(self, **_kwargs):
            self.page.submissions += 1
            self.page.authenticated = True

    class Page:
        def __init__(self):
            self.authenticated = False
            self.filled = {}
            self.submissions = 0

        def locator(self, selector):
            return Locator(self, selector)

        def wait_for_function(self, *_args, **_kwargs):
            pass

    page = Page()
    perform_background_selfservice_login(page, {"user": "tester", "pass": "secret"})

    assert page.filled == {"input#Username": "tester", "input#Password": "secret"}
    assert page.authenticated is True
    assert page.submissions == 1


def test_background_login_reports_rejected_credentials():
    class Locator:
        first = None

        def __init__(self, selector):
            self.selector = selector
            self.first = self

        def count(self):
            if "#Calendar:visible" in self.selector:
                return 0
            return 2

        def fill(self, _value):
            pass

        def press_sequentially(self, _value, **_kwargs):
            pass

        def press(self, _key):
            pass

        def click(self, **_kwargs):
            pass

    class Page:
        def locator(self, selector):
            return Locator(selector)

        def wait_for_function(self, *_args, **_kwargs):
            pass

    try:
        perform_background_selfservice_login(Page(), {"user": "tester", "pass": "wrong"})
    except RuntimeError as exc:
        assert "afviste login" in str(exc)
    else:
        raise AssertionError("Rejected credentials should produce an actionable error")


def test_hidden_login_fields_are_not_treated_as_an_expired_session():
    class Locator:
        def __init__(self, selector):
            self.selector = selector

        def count(self):
            return 0 if ":visible" in self.selector else 2

    class Page:
        def locator(self, selector):
            return Locator(selector)

    assert selfservice_login_form_visible(Page()) is False


def test_background_login_accepts_calendar_marker_even_if_login_dom_remains():
    class Locator:
        first = None

        def __init__(self, selector):
            self.selector = selector
            self.first = self

        def count(self):
            if "#Calendar:visible" in self.selector:
                return 1
            return 2

        def fill(self, _value):
            pass

        def press_sequentially(self, _value, **_kwargs):
            pass

        def press(self, _key):
            pass

        def click(self, **_kwargs):
            pass

    class Page:
        def locator(self, selector):
            return Locator(selector)

        def wait_for_function(self, *_args, **_kwargs):
            pass

    perform_background_selfservice_login(Page(), {"user": "tester", "pass": "secret"})


def test_write_outputs_creates_rfc5545_calendar(tmp_path):
    write_outputs(
        [
            {
                "id": "timed",
                "title": "DO_afløs",
                "date": "2026-07-21",
                "start": "2026-07-21T06:00:00+02:00",
                "end": "2026-07-21T14:00:00+02:00",
                "all_day": False,
            },
            {
                "id": "day-off",
                "title": "Fri",
                "date": "2026-07-22",
                "start": "2026-07-22",
                "end": "2026-07-23",
                "all_day": True,
            },
        ],
        [],
        tmp_path,
    )

    calendar = (tmp_path / "vagter.ics").read_bytes()
    assert b"DTSTART:20260721T040000Z\r\n" in calendar
    assert b"DTEND:20260721T120000Z\r\n" in calendar
    assert b"DTSTART;VALUE=DATE:20260722\r\n" in calendar
    assert b"DTEND;VALUE=DATE:20260723\r\n" in calendar
    assert b"+0200" not in calendar


def test_lan_access_only_exposes_token_protected_calendar(tmp_path, monkeypatch):
    monkeypatch.setattr(app_module, "DATA_DIR", tmp_path / "data")
    monkeypatch.setattr(app_module, "BACKUP_DIR", tmp_path / "backups")
    monkeypatch.setattr(app_module, "OUTPUT_DIR", tmp_path / "output")
    paths = app_module.ensure_storage("12345")
    assert paths is not None
    app_module.save_driver_settings("12345", {"calendar_access_token": "private-token", "wizard_completed": True})
    paths["ics_path"].write_text("BEGIN:VCALENDAR\r\nEND:VCALENDAR\r\n", encoding="utf-8")

    app_module.app.config["TESTING"] = True
    with app_module.app.test_client() as client:
        blocked_dashboard = client.get("/12345/", environ_base={"REMOTE_ADDR": "192.168.1.20"})
        blocked_calendar = client.get("/12345/calendar.ics", environ_base={"REMOTE_ADDR": "192.168.1.20"})
        calendar = client.get(
            "/12345/calendar.ics?token=private-token",
            environ_base={"REMOTE_ADDR": "192.168.1.20"},
        )
        proxied_without_token = client.get(
            "/12345/calendar.ics",
            headers={"X-Forwarded-For": "203.0.113.10"},
            environ_base={"REMOTE_ADDR": "127.0.0.1"},
        )

    assert blocked_dashboard.status_code == 403
    assert blocked_calendar.status_code == 403
    assert calendar.status_code == 200
    assert proxied_without_token.status_code == 403


def test_calendar_subscription_address_can_use_configured_lan_host(monkeypatch):
    monkeypatch.setenv("ROSTERMATE_LAN_HOST", "192.168.1.42")

    address = app_module.calendar_subscription_address("12345", "private-token")

    assert address == "http://192.168.1.42:8080/12345/calendar.ics?token=private-token"


def test_calendar_subscription_address_prefers_public_https_url():
    address = app_module.calendar_subscription_address(
        "12345",
        "private-token",
        "https://calendar.example.dk/",
    )

    assert address == "https://calendar.example.dk/12345/calendar.ics?token=private-token"


def test_settings_save_public_calendar_address(tmp_path, monkeypatch):
    monkeypatch.setenv("ROSTERMATE_HOME", str(tmp_path))
    monkeypatch.setattr(app_module, "DATA_DIR", tmp_path / "data")
    monkeypatch.setattr(app_module, "BACKUP_DIR", tmp_path / "backups")
    monkeypatch.setattr(app_module, "OUTPUT_DIR", tmp_path / "output")
    app_module.app.config["TESTING"] = True

    with app_module.app.test_client() as client:
        response = client.post(
            "/12345/settings",
            data={"calendar_public_base_url": "https://calendar.example.dk/"},
        )

    assert response.status_code == 200
    assert app_module.load_settings("12345")["calendar_public_base_url"] == "https://calendar.example.dk"


def test_sync_schedule_preserves_events_outside_selected_window(tmp_path):
    existing_events = [
        {
            "id": "old-event",
            "title": "Eksisterende vagter",
            "date": "2026-07-01",
            "start": "2026-07-01T00:00:00",
            "end": "2026-07-01T23:59:59",
            "all_day": True,
        }
    ]

    new_events = [
        {
            "id": "new-event",
            "title": "Ny vagt",
            "date": "2026-07-08",
            "start": "2026-07-08T05:15:00",
            "end": "2026-07-08T13:02:00",
            "all_day": False,
        }
    ]

    updated_events, changes = sync_schedule(
        existing_events=existing_events,
        new_events=new_events,
        window_start="2026-07-08",
        window_end="2026-07-14",
        remove_old_shifts=False,
        output_dir=tmp_path,
    )

    assert any(event["id"] == "old-event" for event in updated_events)
    assert any(event["id"] == "new-event" for event in updated_events)
    assert [(change["type"], change["item"]["id"]) for change in changes] == [("added", "new-event")]


def test_sync_schedule_can_remove_events_outside_selected_window(tmp_path):
    existing_events = [
        {
            "id": "old-event",
            "title": "Eksisterende vagt",
            "date": "2026-07-01",
            "start": "2026-07-01T00:00:00",
            "end": "2026-07-01T23:59:59",
            "all_day": True,
        }
    ]

    updated_events, changes = sync_schedule(
        existing_events=existing_events,
        new_events=[],
        window_start="2026-07-08",
        window_end="2026-07-14",
        remove_old_shifts=True,
        output_dir=tmp_path,
    )

    assert all(event["id"] != "old-event" for event in updated_events)
    assert changes == []


def test_sync_schedule_does_not_duplicate_existing_events(tmp_path):
    existing_events = [
        {
            "id": "same-event",
            "title": "Samme vagt",
            "date": "2026-07-08",
            "start": "2026-07-08T05:15:00",
            "end": "2026-07-08T13:02:00",
            "all_day": False,
        }
    ]
    new_events = [
        {
            "id": "same-event",
            "title": "Samme vagt",
            "date": "2026-07-08",
            "start": "2026-07-08T05:15:00",
            "end": "2026-07-08T13:02:00",
            "all_day": False,
        }
    ]

    updated_events, changes = sync_schedule(
        existing_events=existing_events,
        new_events=new_events,
        window_start="2026-07-08",
        window_end="2026-07-14",
        remove_old_shifts=False,
        output_dir=tmp_path,
    )

    assert len(updated_events) == 1
    assert updated_events[0]["id"] == "same-event"
    assert changes == []


def test_sync_schedule_registers_changed_shift_time(tmp_path):
    old_event = build_event_from_shift({"id": "Ops3", "from": "09:05", "to": "16:54"}, "2026-08-05")
    new_event = build_event_from_shift({"id": "Ops3", "from": "10:05", "to": "17:54"}, "2026-08-05")

    updated_events, changes = sync_schedule(
        [old_event], [new_event], "2026-08-01", "2026-08-31", False, tmp_path
    )

    assert updated_events == [new_event]
    assert len(changes) == 1
    assert changes[0]["type"] == "changed"
    assert changes[0]["old"]["start"] == "2026-08-05T09:05:00"
    assert changes[0]["new"]["start"] == "2026-08-05T10:05:00"


def test_sync_schedule_registers_removed_shift_in_window(tmp_path):
    old_event = build_event_from_shift({"id": "Ops3", "from": "09:05", "to": "16:54"}, "2026-08-05")

    updated_events, changes = sync_schedule(
        [old_event], [], "2026-08-01", "2026-08-31", False, tmp_path
    )

    assert updated_events == []
    assert [(change["type"], change["item"]["id"]) for change in changes] == [("removed", old_event["id"])]


def test_sync_schedule_replaces_stale_events_inside_next_month_window(tmp_path):
    existing_events = [
        {
            "id": "old-vacation",
            "title": "Vacation",
            "date": "2026-08-05",
            "start": "2026-08-05T00:00:00",
            "end": "2026-08-05T23:59:59",
            "all_day": True,
        }
    ]
    new_events = [
        build_event_from_shift({"id": "Ops3", "from": "09:05", "to": "16:54"}, "2026-08-05")
    ]

    updated_events, _changes = sync_schedule(
        existing_events,
        new_events,
        "2026-07-27",
        "2026-08-26",
        False,
        tmp_path,
    )

    assert [(event["date"], event["title"]) for event in updated_events] == [("2026-08-05", "Ops3")]


def test_sync_schedule_keeps_same_shift_name_on_different_dates(tmp_path):
    new_events = [
        build_event_from_shift({"id": "Ops2", "from": "04:00", "to": "11:49"}, "2026-08-06"),
        build_event_from_shift({"id": "Ops2", "from": "04:00", "to": "11:49"}, "2026-08-07"),
    ]

    updated_events, _changes = sync_schedule([], new_events, "2026-08-01", "2026-08-31", False, tmp_path)

    assert [event["date"] for event in updated_events] == ["2026-08-06", "2026-08-07"]
    assert len({event["id"] for event in updated_events}) == 2


def test_select_next_calendar_events_excludes_past_and_limits_to_seven():
    events = [
        {"id": "past", "date": "2026-07-19", "start": "2026-07-19T08:00:00"},
        {"id": "invalid", "date": "not-a-date", "start": ""},
        *[
            {
                "id": f"future-{index}",
                "date": f"2026-07-{20 + index:02d}",
                "start": f"2026-07-{20 + index:02d}T08:00:00",
            }
            for index in range(9)
        ],
    ]

    selected = select_next_calendar_events(events, today=app_module.date(2026, 7, 20))

    assert [event["id"] for event in selected] == [f"future-{index}" for index in range(7)]


def test_select_next_calendar_events_sorts_same_day_by_start_time():
    events = [
        {"id": "late", "date": "2026-07-20", "start": "2026-07-20T14:00:00"},
        {"id": "early", "date": "2026-07-20", "start": "2026-07-20T06:00:00"},
    ]

    selected = select_next_calendar_events(events, today=app_module.date(2026, 7, 20))

    assert [event["id"] for event in selected] == ["early", "late"]


def test_select_next_calendar_events_limits_distinct_dates_not_event_count():
    events = [
        {"id": "duplicate-a", "date": "2026-07-20", "start": "2026-07-20T06:00:00"},
        {"id": "duplicate-b", "date": "2026-07-20", "start": "2026-07-20T06:00:00+02:00"},
        *[
            {
                "id": f"future-{index}",
                "date": f"2026-07-{21 + index:02d}",
                "start": f"2026-07-{21 + index:02d}T08:00:00",
            }
            for index in range(7)
        ],
    ]

    selected = select_next_calendar_events(events, today=app_module.date(2026, 7, 20))

    assert len({event["date"] for event in selected}) == 7
    assert {event["date"] for event in selected} == {f"2026-07-{day:02d}" for day in range(20, 27)}


def test_software_info_exposes_version_and_survives_missing_git(tmp_path):
    info = software_info(tmp_path)

    assert info["version"] == app_module.APP_VERSION
    assert info["commit"] == "ukendt"
    assert info["updated_at"] == "ukendt"


def test_software_info_runs_git_once_per_directory(tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(app_module.subprocess, "run", lambda *a, **k: calls.append(a) or type("R", (), {"returncode": 1, "stdout": ""})())
    app_module._SOFTWARE_INFO_CACHE.clear()

    software_info(tmp_path)
    software_info(tmp_path)

    assert len(calls) == 2


def test_close_browser_quietly_closes_both_and_ignores_errors():
    closed = []

    class Target:
        def __init__(self, name, fail=False):
            self.name, self.fail = name, fail

        def close(self):
            closed.append(self.name)
            if self.fail:
                raise RuntimeError("already closed")

    app_module.close_browser_quietly(Target("browser"), Target("context", fail=True))
    app_module.close_browser_quietly(None, None)

    assert closed == ["context", "browser"]


def test_fetch_closes_browser_when_calendar_fails(tmp_path, monkeypatch):
    closed = []

    class Closable:
        def __init__(self, name):
            self.name = name

        def close(self):
            closed.append(self.name)

        def new_page(self):
            raise RuntimeError("boom")

    class Playwright:
        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

    monkeypatch.setattr(app_module, "DATA_DIR", tmp_path / "data")
    monkeypatch.setattr(app_module, "BACKUP_DIR", tmp_path / "backups")
    monkeypatch.setattr(app_module, "OUTPUT_DIR", tmp_path / "output")
    monkeypatch.setattr(app_module, "ERROR_LOG_PATH", tmp_path / "errors.jsonl")
    monkeypatch.setattr(
        app_module,
        "launch_authenticated_context",
        lambda *_a, **_k: (Closable("browser"), Closable("context")),
    )
    monkeypatch.setattr("playwright.sync_api.sync_playwright", lambda: Playwright())
    app_module.save_driver_settings("1234", {"url": "https://example.test"})

    events, message = app_module.fetch_selfservice_schedule(7, "1234")

    assert events == []
    assert message.startswith("Fejl ved henting")
    assert closed == ["context", "browser"]


def test_list_driver_ids_only_returns_configured_numeric_profiles(tmp_path, monkeypatch):
    monkeypatch.setattr(app_module, "DATA_DIR", tmp_path)
    (tmp_path / "12345").mkdir()
    (tmp_path / "12345" / "settings.json").write_text("{}", encoding="utf-8")
    (tmp_path / "empty").mkdir()
    (tmp_path / "empty" / "settings.json").write_text("{}", encoding="utf-8")
    (tmp_path / "999").mkdir()
    (tmp_path / "999" / "settings.json").touch()

    assert list_driver_ids() == ["12345"]


def test_fetch_status_distinguishes_errors_from_empty_schedule():
    assert fetch_status_is_error("SelfService-sessionen er udløbet") is True
    assert fetch_status_is_error("Login mislykkedes - tjek login") is True
    assert fetch_status_is_error("Ingen vagter fundet i kalenderen - muligvis ingen vagter planlagt") is True


def test_initial_sync_does_not_report_old_events_as_new_when_fetch_fails(tmp_path):
    paths = {
        "events_store_path": tmp_path / "events.json",
        "history_path": tmp_path / "history.json",
        "output_dir": tmp_path,
    }

    try:
        run_initial_sync(
            "12345",
            {"days_ahead": 7},
            paths,
            lambda _days, _driver: ([], "SelfService-sessionen er udløbet"),
            lambda *args: (args[0], []),
            lambda *_args: None,
            lambda _path, _default: [{"id": "old"}],
            lambda _path: [],
            lambda *_args: None,
        )
    except RuntimeError as exc:
        assert str(exc) == "SelfService-sessionen er udløbet"
    else:
        raise AssertionError("Expected the failed fetch to stop the initial sync")


def test_initial_sync_never_replaces_existing_events_with_empty_fetch(tmp_path):
    paths = {
        "events_store_path": tmp_path / "events.json",
        "history_path": tmp_path / "history.json",
        "output_dir": tmp_path,
    }
    write_calls = []

    try:
        run_initial_sync(
            "12345",
            {"days_ahead": 7},
            paths,
            lambda _days, _driver: ([], "Ingen vagter fundet i kalenderen"),
            lambda *args: (args[0], []),
            lambda *_args: write_calls.append(True),
            lambda _path, _default: [{"id": "old"}],
            lambda _path: [],
            lambda *_args: None,
        )
    except RuntimeError as exc:
        assert str(exc) == "Ingen vagter fundet i kalenderen"
    else:
        raise AssertionError("Expected an empty fetch to stop the sync")

    assert write_calls == []


def test_settings_route_persists_selfservice_credentials(tmp_path, monkeypatch):
    monkeypatch.setenv("ROSTERMATE_HOME", str(tmp_path))
    monkeypatch.setattr(app_module, "BASE_DIR", tmp_path)
    monkeypatch.setattr(app_module, "DATA_DIR", tmp_path / "data")
    monkeypatch.setattr(app_module, "BACKUP_DIR", tmp_path / "backups")
    monkeypatch.setattr(app_module, "OUTPUT_DIR", tmp_path / "output")
    passwords = {}
    monkeypatch.setattr(app_module, "set_password", lambda driver_id, password: passwords.__setitem__(driver_id, password))
    monkeypatch.setattr(app_module, "get_password", lambda driver_id: passwords.get(driver_id, ""))

    app_module.app.config["TESTING"] = True

    with app_module.app.test_client() as client:
        response = client.post(
            "/1234/settings",
            data={
                "url": "https://selfservice.example",
                "user": "tester",
                "pass": "secret",
                "remove_old_shifts": "false",
            },
        )

        second_response = client.post(
            "/5678/settings",
            data={
                "url": "https://selfservice.other",
                "user": "other",
                "pass": "secret-2",
                "remove_old_shifts": "false",
            },
        )

    assert response.status_code == 200
    assert second_response.status_code == 200

    first_settings = app_module.load_settings("1234")
    second_settings = app_module.load_settings("5678")

    assert first_settings["url"] == "https://selfservice.example"
    assert first_settings["user"] == "tester"
    assert first_settings["pass"] == "secret"
    assert second_settings["url"] == "https://selfservice.other"
    assert second_settings["user"] == "other"
    assert second_settings["pass"] == "secret-2"
    assert "pass" not in app_module.load_json(tmp_path / "data" / "1234" / "settings.json", {})


def test_load_settings_migrates_env_password_to_secure_store(tmp_path, monkeypatch):
    monkeypatch.setattr(app_module, "BASE_DIR", tmp_path)
    monkeypatch.setattr(app_module, "DATA_DIR", tmp_path / "data")
    monkeypatch.setattr(app_module, "BACKUP_DIR", tmp_path / "backups")
    monkeypatch.setattr(app_module, "OUTPUT_DIR", tmp_path / "output")
    (tmp_path / ".env").write_text(
        "SELFSERVICE_USER=tester\nSELFSERVICE_PASS=legacy-secret\nDAYS_AHEAD=30\n",
        encoding="utf-8",
    )
    passwords = {}
    monkeypatch.setattr(app_module, "set_password", lambda driver_id, password: passwords.__setitem__(driver_id, password))
    monkeypatch.setattr(app_module, "get_password", lambda driver_id: passwords.get(driver_id, ""))

    settings = app_module.load_settings("1234")

    assert settings["pass"] == "legacy-secret"
    assert passwords == {"1234": "legacy-secret"}
    assert "SELFSERVICE_PASS" not in (tmp_path / ".env").read_text(encoding="utf-8")


def test_load_settings_ignores_and_removes_example_username(tmp_path, monkeypatch):
    monkeypatch.setattr(app_module, "BASE_DIR", tmp_path)
    monkeypatch.setattr(app_module, "DATA_DIR", tmp_path / "data")
    monkeypatch.setattr(app_module, "BACKUP_DIR", tmp_path / "backups")
    monkeypatch.setattr(app_module, "OUTPUT_DIR", tmp_path / "output")
    (tmp_path / ".env").write_text("SELFSERVICE_USER=dit-brugernavn\n", encoding="utf-8")
    monkeypatch.setattr(app_module, "get_password", lambda _driver_id: "")

    app_module.save_driver_settings("1234", {"user": "stored-driver"})
    settings = app_module.load_settings("1234")

    assert settings["user"] == "stored-driver"
    assert "SELFSERVICE_USER" not in (tmp_path / ".env").read_text(encoding="utf-8")


def test_saved_gui_preferences_override_env_defaults(tmp_path, monkeypatch):
    monkeypatch.setattr(app_module, "BASE_DIR", tmp_path)
    monkeypatch.setattr(app_module, "DATA_DIR", tmp_path / "data")
    monkeypatch.setattr(app_module, "BACKUP_DIR", tmp_path / "backups")
    monkeypatch.setattr(app_module, "OUTPUT_DIR", tmp_path / "output")
    (tmp_path / ".env").write_text(
        "DAYS_AHEAD=7\nREMOVE_OLD_SHIFTS=false\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(app_module, "get_password", lambda _driver_id: "")
    app_module.save_driver_settings(
        "1234",
        {
            "days_ahead": 21,
            "remove_old_shifts": True,
        },
    )

    settings = app_module.load_settings("1234")

    assert settings["days_ahead"] == 21
    assert settings["remove_old_shifts"] is True


def test_new_driver_redirects_to_wizard(tmp_path, monkeypatch):
    monkeypatch.setattr(app_module, "BASE_DIR", tmp_path)
    monkeypatch.setattr(app_module, "DATA_DIR", tmp_path / "data")
    monkeypatch.setattr(app_module, "BACKUP_DIR", tmp_path / "backups")
    monkeypatch.setattr(app_module, "OUTPUT_DIR", tmp_path / "output")

    app_module.app.config["TESTING"] = True

    with app_module.app.test_client() as client:
        response = client.post("/", data={"driver_id": "1234"}, follow_redirects=False)

    assert response.status_code == 302
    assert response.headers["Location"].endswith("/1234/wizard")


def test_wizard_complete_persists_preferences_and_redirects(tmp_path, monkeypatch):
    monkeypatch.setattr(app_module, "BASE_DIR", tmp_path)
    monkeypatch.setattr(app_module, "DATA_DIR", tmp_path / "data")
    monkeypatch.setattr(app_module, "BACKUP_DIR", tmp_path / "backups")
    monkeypatch.setattr(app_module, "OUTPUT_DIR", tmp_path / "output")
    monkeypatch.setattr(app_module, "sync_launch_agent_preference", lambda *args, **kwargs: None)

    app_module.app.config["TESTING"] = True

    with app_module.app.test_client() as client:
        response = client.post(
            "/1234/wizard/complete",
            data={
                "calendar_name": "Min Vagtplan",
                "days_ahead": "14",
                "keep_old_shifts": "true",
                "launch_at_login": "true",
                "show_menu_bar_icon": "true",
                "notify_on_changes": "true",
            },
            follow_redirects=False,
        )

    assert response.status_code == 302
    assert response.headers["Location"].endswith("/1234/")

    settings = app_module.load_settings("1234")
    assert settings["calendar_name"] == "Min Vagtplan"
    assert settings["days_ahead"] == 14
    assert settings["keep_old_shifts"] is True
    assert settings["remove_old_shifts"] is False
    assert settings["wizard_completed"] is True


def test_wizard_preferences_renders_shift_preview():
    template = app_module.app.jinja_env.from_string(app_module.WIZARD_PREFERENCES_TEMPLATE)

    rendered = template.render(
        settings=app_module.with_setup_defaults({}),
        preview=[
            {
                "weekday": "Mandag",
                "items": [{"title": "Vagt 42", "time_label": "08:00–16:00"}],
            }
        ],
        preview_count=1,
        urls={
            "wizard_complete_url": "/1234/wizard/complete",
            "wizard_url": "/1234/wizard",
            "wizard_test_connection_url": "/1234/wizard/test-connection",
        },
        platform_labels=app_module.ui_platform_labels("win32"),
    )

    assert "Vagt 42" in rendered
    assert "08:00–16:00" in rendered


def test_vacation_is_shown_and_exported_as_ferie_without_changing_identity(tmp_path):
    from app import _ics_event_lines, extract_shift_name

    vacation = build_event_from_shift({"id": "Vacation", "from": "00:00", "to": "00:00"}, "2026-07-10")
    assert vacation["title"] == "Vacation"
    assert vacation["id"] == "2026-07-10:Vacation:2026-07-10T00:00:00:2026-07-10T23:59:59"
    assert extract_shift_name(vacation["title"]) == "Ferie"
    assert "SUMMARY:Ferie" in _ics_event_lines(vacation, "20260701T000000Z")

    # Samme vagt fra næste sync må ikke give en (falsk) ændring.
    _, changes = sync_schedule([vacation], [dict(vacation)], "2026-07-01", "2026-07-31", True, output_dir=tmp_path)
    assert changes == []
