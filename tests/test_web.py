"""The local page's API and the schedule, over real HTTP on a spare port."""

import http.client
import json
import os
import plistlib
import shutil
import stat
import threading
from pathlib import Path

import pytest

from deal_finder import schedule
from deal_finder.config import load_config
from deal_finder.lock import hold_lock
from deal_finder.sites.base import Listing
from deal_finder.store import Store
from deal_finder.web import State, make_server

PROJECT = Path(__file__).resolve().parent.parent


@pytest.fixture
def cfg(tmp_path, monkeypatch):
    (tmp_path / "config.yaml").write_text(
        "searches:\n  - {name: Roubaix, query: roubaix, max_price: 2000, exclude_any: [wanted]}\n"
    )
    monkeypatch.setattr(schedule, "PLIST", tmp_path / "job.plist")
    return load_config(tmp_path / "config.yaml")


@pytest.fixture
def request_(cfg):
    server = make_server(cfg.path, 0)
    threading.Thread(target=server.serve_forever, args=(0.01,), daemon=True).start()
    port = server.server_address[1]

    def send(method, path, body=None, **headers):
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        conn.request(method, path, body, {"Host": f"127.0.0.1:{port}"} | headers)
        r = conn.getresponse()
        data = r.read()
        conn.close()
        return r.status, json.loads(data) if r.headers["Content-Type"] == "application/json" else data.decode()

    yield send
    server.shutdown()
    server.server_close()


def add(store, id_, title="Roubaix", price=1500.0, url="https://x/1.html"):
    l = Listing("craigslist", id_, url, title, price, "Irvine", search="Roubaix")
    store.upsert(l)
    return l


def test_every_listing_gets_one_state(cfg, request_):
    s = Store(cfg.database)
    s.save_evaluation(add(s, "alerted"), {"score": 9, "estimated_fair_price": 1800})
    s.mark_notified(add(s, "alerted"))
    s.save_evaluation(add(s, "scored"), {"score": 3, "estimated_fair_price": "about 900"})
    s.save_evaluation(add(s, "ruled-out"), {"score": 0, "verdict": "filtered", "reason": "excluded term: parts"})
    add(s, "too-much", price=5000.0)
    add(s, "waiting")
    s.close()
    status, body = request_("GET", "/api/overview")
    assert status == 200
    got = {l["id"]: l for l in body["listings"]}
    assert {k: l["state"] for k, l in got.items()} == {
        "alerted": State.ALERTED, "scored": State.SCORED, "waiting": State.WAITING,
        "ruled-out": State.FILTERED, "too-much": State.FILTERED,
    }
    assert got["alerted"]["fairPrice"] == 1800
    assert got["scored"]["fairPrice"] is None  # not a number
    assert got["ruled-out"]["score"] is None and got["ruled-out"]["why"] == "excluded term: parts"
    assert "max" in got["too-much"]["why"]


def test_detail_has_history_and_drops_unsafe_links(cfg, request_):
    s = Store(cfg.database)
    add(s, "1", url="javascript:alert(1)")
    add(s, "1", price=1200.0, url="javascript:alert(1)")
    s.close()
    status, l = request_("GET", "/api/listing?site=craigslist&id=1")
    assert status == 200
    assert [h["price"] for h in l["history"]] == [1500, 1200] and l["previousPrice"] == 1500
    assert l["url"] is None
    assert request_("GET", "/api/listing?site=craigslist&id=nope")[0] == 404


def test_overview_reports_pauses_and_unsent_alerts(cfg, request_):
    s = Store(cfg.database)
    s.log_event("blocked", "offerup")
    s.queue_alert({"title": "x"})
    s.close()
    body = request_("GET", "/api/overview")[1]
    assert list(body["paused"]) == ["offerup"] and body["unsentAlerts"] == 1


def test_only_this_mac_can_use_it(request_):
    as_json = {"Content-Type": "application/json"}
    assert request_("GET", "/api/overview", Host="evil.example")[0] == 403
    assert request_("POST", "/api/schedule", '{"minutes": 60}', Host="evil.example", **as_json)[0] == 403
    assert request_("POST", "/api/schedule", '{"minutes": 60}', **{"Content-Type": "text/plain"})[0] == 403
    assert request_("GET", "/../config.yaml")[0] == 404
    for path in ("/", "/app.js", "/style.css"):
        assert request_("GET", path)[0] == 200


@pytest.mark.parametrize("body", ["", "[]", "{}", '{"minutes": "60"}', '{"minutes": true}', '{"minutes": 1.5}'])
def test_schedule_rejects_bad_input(request_, body):
    assert request_("POST", "/api/schedule", body, **{"Content-Type": "application/json"})[0] == 400


def test_tailnet_name_must_be_allowed(cfg):
    server = make_server(cfg.path, 0, ["mac.tail1234.ts.net"])
    threading.Thread(target=server.serve_forever, args=(0.01,), daemon=True).start()

    def status(host):
        conn = http.client.HTTPConnection("127.0.0.1", server.server_address[1], timeout=5)
        conn.request("GET", "/api/overview", headers={"Host": host})
        try:
            return conn.getresponse().status
        finally:
            conn.close()

    try:
        assert status("mac.tail1234.ts.net") == 200
        assert status("evil.example") == 403
    finally:
        server.shutdown()
        server.server_close()


def test_schedule_is_locked_for_other_configs(cfg):
    with pytest.raises(schedule.ScheduleError, match="can be scheduled"):
        schedule.set_minutes(60, cfg.base_dir)


@pytest.fixture
def project(tmp_path, monkeypatch):
    """A copy of the project's script, with launchctl replaced by a stub that logs its arguments."""
    root, home, bin_ = tmp_path / "project", tmp_path / "home", tmp_path / "bin"
    shutil.copytree(PROJECT / "scripts", root / "scripts")
    shutil.copytree(PROJECT / "launchd", root / "launchd")
    (root / "config.yaml").touch()
    for path, text in [
        (root / ".venv/bin/deal-finder", "#!/bin/sh\n"),
        (bin_ / "launchctl", f'#!/bin/sh\necho "$1" >> "{tmp_path}/calls"\n[ "$1" != bootstrap ] || [ ! -e "{tmp_path}/refuse" ] || {{ rm "{tmp_path}/refuse"; exit 5; }}\n'),
    ]:
        path.parent.mkdir(parents=True)
        path.write_text(text)
        path.chmod(path.stat().st_mode | stat.S_IXUSR)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("PATH", f"{bin_}:{os.environ['PATH']}")
    monkeypatch.setattr(schedule, "PROJECT_DIR", root)
    monkeypatch.setattr(schedule, "SCRIPT", root / "scripts/install_launchd.sh")
    monkeypatch.setattr(schedule, "PLIST", home / "Library/LaunchAgents/com.deal-finder.run.plist")
    return root


def test_schedule_change_and_off(project, tmp_path):
    assert schedule.current_minutes() is None
    schedule.set_minutes(120, project)
    assert schedule.current_minutes() == 120
    assert plistlib.loads(schedule.PLIST.read_bytes())["StartInterval"] == 7200
    (tmp_path / "refuse").touch()  # launchd still letting go of the old job: the script tries again
    schedule.set_minutes(45, project)
    assert schedule.current_minutes() == 45
    schedule.set_minutes(None, project)
    assert schedule.current_minutes() is None


def test_schedule_errors_are_explained(project):
    with pytest.raises(schedule.ScheduleError, match="15 minutes"):
        schedule.set_minutes(5, project)
    with hold_lock(project), pytest.raises(schedule.ScheduleError, match="in progress"):
        schedule.set_minutes(60, project)
    shutil.rmtree(project / ".venv")
    with pytest.raises(schedule.ScheduleError, match="setup.sh"):
        schedule.set_minutes(60, project)
    assert schedule.current_minutes() is None


def test_items_can_be_changed_over_http(cfg, request_):
    def post(path, body):
        return request_("POST", path, json.dumps(body), **{"Content-Type": "application/json"})

    item = request_("GET", "/api/overview")[1]["items"][0]
    assert item.pop("typical")["count"] == 0
    assert post("/api/item/save", {"was": "Roubaix", "item": item | {"max_price": 900}, "shareCriteria": False}) == (200, {})
    assert post("/api/item/save", {"was": None, "item": item | {"name": "Second"}, "shareCriteria": False})[0] == 200
    items = request_("GET", "/api/overview")[1]["items"]
    assert [(i["name"], i["max_price"]) for i in items] == [("Roubaix", 900), ("Second", 2000)]
    assert post("/api/item/remove", {"name": "Second"})[0] == 200
    status, body = post("/api/item/remove", {"name": "Roubaix"})
    assert status == 409 and "only item" in body["error"]
    assert post("/api/item/save", {"was": "Roubaix"})[0] == 400
    assert post("/api/item/save", {"was": "Roubaix", "item": 5, "shareCriteria": False})[0] == 409


def test_broken_config_is_reported(cfg, request_):
    cfg.path.write_text("searches: [")
    status, body = request_("GET", "/api/overview")
    assert status == 500 and "not valid YAML" in body["error"]
