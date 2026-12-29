import base64
import io
import json
import os
import socket
import threading
import time
import urllib.error
import urllib.request

import pytest

from Hector9000 import StatsServer as SS
from Hector9000.utils import Events
from Hector9000.utils import Notifier as N
from Hector9000.utils.StatsDemo import seed_demo
from Hector9000.utils.StatsRecorder import StatsRecorder
from Hector9000.utils.StatsStore import StatsStore
from Hector9000.utils.Watchdog import Watchdog


class Clock:
    t = 1_790_000_000.0

    def __call__(self):
        return self.t


class SpyBackend:
    name = "spy"

    def __init__(self):
        self.sent = []

    def send(self, text, level, txn):
        self.sent.append(text)


@pytest.fixture
def web(tmp_path):
    d = tmp_path / "web"
    (d / "fonts").mkdir(parents=True)
    (d / "public.html").write_text("<html>public</html>")
    (d / "admin.html").write_text("<html>admin</html>")
    (d / "app.css").write_text("body{}")
    (d / "fonts" / "a.woff2").write_bytes(b"font")
    (d / ".secret").write_text("nope")
    (tmp_path / "outside.txt").write_text("outside")
    return str(d)


@pytest.fixture
def app(web):
    clock = Clock()
    store = StatsStore(":memory:")
    backend = SpyBackend()
    notifier = N.Notifier([backend], clock=clock)
    recorder = StatsRecorder(store, on_error=lambda l, s, m: notifier.notify(l, m, source=s))
    published = []
    a = SS.StatsApp(store, recorder, notifier, lambda t, p, r=False: published.append((t, p, r)),
                    "s3cret", health=lambda: {"cpu_temp": 50.0}, clock=clock, web_dir=web)
    a.published, a.backend, a.clock_obj = published, backend, clock
    a.watchdog = Watchdog(notifier.notify, notifier.resolve, None)
    return a


def basic(user="admin", pw="s3cret"):
    return {"Authorization": "Basic " + base64.b64encode(("%s:%s" % (user, pw)).encode()).decode()}


def post(app, body, headers=None, ip="10.0.0.5"):
    h = {"Content-Type": "application/json", "X-Hector-Admin": "1", "Host": "hector:8080"}
    h.update(basic())
    h.update(headers or {})
    return app.route("POST", "/api/admin/action", h, json.dumps(body).encode(), ip)


def body_json(res):
    return json.loads(res[2])


# --------------------------------------------------------------------- public --
def test_public_pages_need_no_login(app):
    assert app.route("GET", "/", {})[0] == 200
    assert b"public" in app.route("GET", "/", {})[2]
    assert app.route("GET", "/healthz", {})[2] == b"ok"
    status, headers, data = app.route("GET", "/api/stats", {})
    assert status == 200 and json.loads(data)["totals"]["served"] == 0
    assert "default-src 'self'" in headers["Content-Security-Policy"]
    assert headers["X-Frame-Options"] == "DENY"


def test_public_api_contains_no_admin_data(app):
    seed_demo(app.store, app.clock(), days=5)
    text = app.route("GET", "/api/stats", {})[2].decode()
    for forbidden in ("s3cret", "ips", "\"errors\":[", "message"):
        assert forbidden not in text
    assert "by_drink" in text and "heatmap" in text


def test_live_state_is_part_of_the_public_data(app):
    app.recorder.live = {"state": "dosing", "drink": "Mule", "progress": 40, "since": 1}
    assert body_json(app.route("GET", "/api/stats", {}))["live"]["drink"] == "Mule"


def test_static_whitelist_blocks_traversal_and_dotfiles(app):
    assert app.route("GET", "/static/app.css", {})[0] == 200
    assert app.route("GET", "/static/fonts/a.woff2", {})[0] == 200
    for bad in ("/static/../outside.txt", "/static/%2e%2e/outside.txt", "/static/.secret",
                "/static/fonts/../../outside.txt", "/static/a/b/c.css", "/static/",
                "/static/app.css%00.png", "/static/..%5coutside.txt", "/static/admin.html.bak"):
        assert app.route("GET", bad, {})[0] == 404, bad


def test_unknown_routes_and_methods(app):
    assert app.route("GET", "/nope", {})[0] == 404
    assert app.route("DELETE", "/", {})[0] == 405
    assert app.route("POST", "/api/stats", {})[0] == 404


# ----------------------------------------------------------------------- auth --
def test_admin_requires_login(app):
    for path in ("/admin", "/api/admin/overview", "/api/admin/export?table=doses"):
        status, headers, _ = app.route("GET", path, {})
        assert status == 401 and "Basic" in headers["WWW-Authenticate"]
    assert app.route("GET", "/admin", basic())[0] == 200
    assert app.route("GET", "/api/admin/overview", basic())[0] == 200


@pytest.mark.parametrize("headers", [basic(pw="wrong"), basic(user="root"), {"Authorization": "Basic !!!"},
                                     {"Authorization": "Bearer s3cret"}, basic(pw="")])
def test_wrong_credentials_are_rejected(app, headers):
    assert app.route("GET", "/api/admin/overview", headers)[0] == 401


def test_brute_force_gets_locked_out_per_address(app):
    for _ in range(SS.LOGIN_FAILS):
        assert app.route("GET", "/admin", basic(pw="x"), ip="6.6.6.6")[0] == 401
    assert app.route("GET", "/admin", basic(), ip="6.6.6.6")[0] == 429     # even the right one
    assert app.route("GET", "/admin", basic(), ip="10.1.1.1")[0] == 200   # others unaffected
    app.clock_obj.t += 61
    assert app.route("GET", "/admin", basic(), ip="6.6.6.6")[0] == 200


def test_missing_header_does_not_count_as_failed_attempt(app):
    for _ in range(20):
        assert app.route("GET", "/admin", {}, ip="7.7.7.7")[0] == 401
    assert app.route("GET", "/admin", basic(), ip="7.7.7.7")[0] == 200


# ------------------------------------------------------------------- actions --
def test_post_needs_csrf_header_json_and_same_origin(app):
    assert post(app, {"action": "clean"}, {"X-Hector-Admin": "0"})[0] == 403
    assert post(app, {"action": "clean"}, {"Content-Type": "text/plain"})[0] == 403
    assert post(app, {"action": "clean"}, {"Origin": "http://evil.example"})[0] == 403
    assert post(app, {"action": "clean"}, {"Origin": "http://hector:8080"})[0] == 200
    assert app.published == [("Hector9000/cleanMe", "true", False)]


def test_post_without_login_is_rejected(app):
    h = {"Content-Type": "application/json", "X-Hector-Admin": "1"}
    assert app.route("POST", "/api/admin/action", h, b'{"action":"reboot"}')[0] == 401
    assert app.published == []


def test_bad_bodies(app):
    for raw in (b"{", b"[1]", b"\xff", b"{" * 50000):
        h = dict(basic(), **{"Content-Type": "application/json", "X-Hector-Admin": "1"})
        status = app.route("POST", "/api/admin/action", h, raw)[0]
        assert status in (400, 413)
    assert body_json(post(app, {"action": "format_disk"}))["ok"] is False


def test_machine_actions_publish_on_mqtt_and_are_logged(app):
    for action, topic in (("reboot", "Hector9000/system/reboot"), ("kiosk_exit", "Hector9000/system/kioskExit"),
                          ("dry", "Hector9000/dryMe"), ("open_valves", "Hector9000/openAllValves"),
                          ("close_valves", "Hector9000/closeAllValves")):
        assert post(app, {"action": action})[0] == 200
        assert app.published[-1][0] == topic
    assert [e["kind"] for e in app.store.recent_events(1)] == ["admin"]


def test_dangerous_actions_wait_while_a_drink_is_made(app):
    app.recorder.live = {"state": "dosing", "drink": "x", "progress": 1, "since": 1}
    for action in ("clean", "dry", "reboot", "open_valves"):
        assert post(app, {"action": action})[0] == 409
    assert post(app, {"action": "set_time", "epoch": int(app.clock())})[0] == 409
    assert app.published == []
    assert post(app, {"action": "close_valves"})[0] == 200      # closing is always fine


def test_led_mode_validates(app):
    assert post(app, {"action": "led_mode", "mode": "random"})[0] == 200
    assert app.published[-1] == ("Hector9000/LEDStrip/ambient", "random", True)
    assert post(app, {"action": "led_mode", "mode": "disco"})[0] == 400


def test_refill_and_bottle_settings(app):
    assert post(app, {"action": "refill", "code": "gin", "capacity_ml": 1000})[0] == 200
    b = {x["code"]: x for x in app.store.bottle_levels(app.clock())}
    assert b["gin"]["capacity_ml"] == 1000 and b["gin"]["remaining_ml"] == 1000
    assert app.published[-1] == ("Hector9000/bottle_refilled", "gin", False)
    assert post(app, {"action": "refill", "code": "gin", "capacity_ml": 99999})[0] == 400
    assert post(app, {"action": "refill", "code": "gin", "capacity_ml": "abc"})[0] == 400
    assert post(app, {"action": "set_bottle"})[0] == 400


def test_ack_errors(app):
    app.store.add_error(1, "x", "error", "boom")
    post(app, {"action": "ack_errors"})
    assert app.store.recent_errors()[0]["acked"] == 1


def test_test_notification_goes_through_the_notifier(app):
    assert post(app, {"action": "test_notification"})[0] == 200
    app.notifier.process(app.clock())
    assert "Test" in app.backend.sent[0]


def test_set_time_validates_the_range_and_asks_the_controller_over_mqtt(app):
    assert post(app, {"action": "set_time", "epoch": 1})[0] == 400
    assert post(app, {"action": "set_time", "epoch": "x"})[0] == 400
    assert app.published == []
    epoch = int(app.clock())
    assert post(app, {"action": "set_time", "epoch": epoch})[0] == 200
    # not retained, so a restarted controller cannot replay an old clock value
    assert app.published == [("Hector9000/system/setTime", str(epoch), False)]
    assert [e["kind"] for e in app.store.recent_events(1)] == ["admin"]


def test_the_stats_service_has_no_way_to_run_commands():
    """Part of the trust split: StatsServer.py itself must not start processes (the controller does;
    the fixed read-only probes such as ps and vcgencmd live in SystemHealth)."""
    import ast
    tree = ast.parse(open(SS.__file__, encoding="utf-8").read())
    imported = {a.name.split(".")[0] for n in ast.walk(tree) if isinstance(n, ast.Import) for a in n.names}
    imported |= {n.module.split(".")[0] for n in ast.walk(tree) if isinstance(n, ast.ImportFrom) and n.module}
    assert not imported & {"subprocess", "pty", "pexpect"}
    calls = {n.func.attr for n in ast.walk(tree) if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)}
    assert not calls & {"system", "popen", "execv", "execvp", "spawnv", "fork", "Popen", "check_output"}


def test_error_events_reach_the_chat_once(app):
    for _ in range(3):
        app.recorder.handle("Hector9000/event/error",
                            json.dumps({"source": "dosing", "message": "Gin leer", "level": "error"}),
                            app.clock())
        app.clock_obj.t += 1
    app.notifier.process(app.clock())
    assert len(app.backend.sent) == 1 and "Gin leer" in app.backend.sent[0]


def _bottles(app, *empty, retained=False):
    app.on_mqtt(Events.TOPIC_BOTTLES, Events.bottles_event(empty, {}), app.clock(), retained)
    app.notifier.process(app.clock())
    sent, app.backend.sent[:] = list(app.backend.sent), []
    return sent


def test_an_empty_bottle_is_told_once_and_so_is_the_new_one(app):
    app.bottle_names = lambda: {"gin": "Gin", "rum": "Rum"}
    assert ["Gin ist leer" in t for t in _bottles(app, "gin")] == [True]
    app.clock_obj.t += 7200
    assert _bottles(app, "gin") == []                       # published again for another reason
    assert ["Rum ist leer" in t for t in _bottles(app, "gin", "rum", "<b>")] == [True]
    assert ["Gin ist wieder da" in t for t in _bottles(app, "rum")] == [True]
    assert len(_bottles(app, "gin", "rum")) == 1            # empty again within the hour
    app.on_mqtt(Events.TOPIC_BOTTLES, "[1", app.clock())
    app.on_mqtt(Events.TOPIC_BOTTLES, '{"empty": [["gin"], 3]}', app.clock())


def test_a_flapping_bottle_cannot_flood_the_room(app):
    app.bottle_names = lambda: {"gin": "Gin"}
    sent = sum(len(_bottles(app, *(["gin"] if n % 2 == 0 else []))) for n in range(201))
    assert sent == SS.BOTTLE_MESSAGES_H
    app.clock_obj.t += 3601                                 # it ended empty, the room was last told "is back"
    assert ["Gin ist leer" in t for t in _bottles(app, "gin")] == [True]
    assert _bottles(app, "gin") == []


def test_a_restart_does_not_repeat_the_empty_bottles(app):
    app.bottle_names = lambda: {"gin": "Gin"}
    assert len(_bottles(app, "gin")) == 1
    app.notifier = N.Notifier([app.backend], clock=app.clock_obj)
    assert _bottles(app, "gin", retained=True) == []
    assert ["wieder da" in t for t in _bottles(app)] == [True]


def test_an_empty_bottle_is_no_second_message_as_a_dosing_error(tmp_path):
    env = {"HECTOR_STATE_DIR": str(tmp_path), "HECTOR_ADMIN_PASSWORD": "s3cret-pass"}
    a = SS.build_app(type("Args", (), {"demo": False, "port": None})(), env)
    told = []
    a.notifier.notify = lambda level, message, **k: told.append(message)
    for text in ("Mule: Vodka (40 ml) " + Events.BOTTLE_TIMEOUT, "Mule: Vodka (40 ml) wurde nicht dosiert - Arm"):
        a.recorder.handle(Events.TOPIC_ERROR, Events.error_event("dosing", text), 1_790_000_000.0)
    assert told == ["Mule: Vodka (40 ml) wurde nicht dosiert - Arm"]
    assert len(a.store.recent_errors()) == 2                # the dashboard still shows both


# --------------------------------------------------------------------- admin ---
def test_overview_has_everything_the_dashboard_needs(app):
    seed_demo(app.store, app.clock(), days=7)
    app.sample_health(app.clock())
    data = body_json(app.route("GET", "/api/admin/overview", basic()))
    for key in ("stats", "live", "health", "errors", "events", "doses", "bottles", "samples",
                "notifier", "versions", "ips", "actions", "clock"):
        assert key in data, key
    assert data["health"]["cpu_temp"] == 50.0 and len(data["bottles"]) >= 5
    assert "token" not in json.dumps(data["notifier"]).lower()


def test_csv_export_escapes_formulas_and_rejects_unknown_tables(app):
    app.store.add_error(1, "x", "error", "=HYPERLINK(\"http://evil\")")
    status, headers, data = app.route("GET", "/api/admin/export?table=errors", basic())
    assert status == 200 and "'=HYPERLINK" in data.decode()
    app.store.add_event(2, "admin", "\t=1+1")
    app.store.add_event(3, "boot")
    assert app.route("GET", "/api/admin/export?table=events", basic())[2].decode().splitlines()[1:] == [
        "1,2.0,admin,'\t=1+1", "2,3.0,boot,"]
    assert headers["Content-Disposition"].startswith("attachment")
    assert app.route("GET", "/api/admin/export?table=sqlite_master", basic())[0] == 404


def test_admin_password_is_generated_once_and_private(tmp_path):
    pw = SS.load_admin_password(str(tmp_path), env={})
    assert len(pw) >= 12 and SS.load_admin_password(str(tmp_path), env={}) == pw
    assert oct(os.stat(tmp_path / "admin_password").st_mode & 0o777) == "0o600"
    assert SS.load_admin_password(str(tmp_path), env={"HECTOR_ADMIN_PASSWORD": "fromenv"}) == "fromenv"


def test_demo_data_makes_a_rich_public_page_quickly(app):
    t0 = time.time()
    seed_demo(app.store, app.clock(), days=21)
    stats = body_json(app.route("GET", "/api/stats", {}))
    assert stats["totals"]["served"] > 100 and len(stats["by_drink"]) >= 8
    assert stats["records"]["best_day"] and stats["alcohol"]["est_units"] > 0
    assert time.time() - t0 < 5


def test_sample_health_stores_and_checks(app):
    app.sample_health(app.clock())
    assert app.store.samples_since(0)[0]["cpu_temp"] == 50.0


# ---- hardening found by the security review --------------------------------

def test_global_login_limit_stops_guessing_from_many_addresses(app):
    for i in range(SS.GLOBAL_LOGIN_FAILS):
        assert app.route("GET", "/admin", basic(pw="x"), ip="10.9.0.%d" % i)[0] == 401
    # a fresh address is now refused as well, even with the right password ...
    assert app.route("GET", "/admin", basic(), ip="10.9.9.9")[0] == 429
    # ... until the minute is over
    app.clock_obj.t += 61
    assert app.route("GET", "/admin", basic(), ip="10.9.9.9")[0] == 200


def test_failed_login_bookkeeping_does_not_grow_forever(app):
    for i in range(50):
        app.route("GET", "/admin", basic(pw="x"), ip="10.8.0.%d" % i)
    app.clock_obj.t += 61
    app.route("GET", "/admin", basic(), ip="10.8.1.1")
    assert len(app._fails) <= 1


@pytest.mark.parametrize("ip,allowed", [("127.0.0.1", True), ("::1", True), ("::ffff:127.0.0.1", True),
                                        ("192.168.1.20", False), ("10.0.0.5", False), ("-", False)])
def test_admin_can_be_limited_to_this_machine(app, ip, allowed):
    app.admin_remote = False
    assert (app.route("GET", "/admin", basic(), ip=ip)[0] == 200) == allowed
    assert (post(app, {"action": "ack_errors"}, ip=ip)[0] == 200) == allowed
    if not allowed:
        assert app.route("GET", "/admin", basic(), ip=ip)[0] == 403
    # the public page is never affected
    assert app.route("GET", "/api/stats", {}, ip=ip)[0] == 200


def test_set_time_stays_inside_what_sudoers_allows(app):
    assert post(app, {"action": "set_time", "epoch": 1699999999})[0] == 400
    assert post(app, {"action": "set_time", "epoch": 2000000000})[0] == 400
    assert post(app, {"action": "set_time", "epoch": 1700000000})[0] == 200
    assert post(app, {"action": "set_time", "epoch": 1999999999})[0] == 200


def test_sudoers_clock_rule_matches_the_python_range():
    path = os.path.join(os.path.dirname(__file__), "..", "deploy", "sudoers.d", "hector9000")
    with open(path) as f:
        text = f.read()
    assert "@1[7-9][0-9][0-9][0-9][0-9][0-9][0-9][0-9][0-9]" in text
    assert SS.SET_TIME_MIN == 1700000000 and SS.SET_TIME_MAX == 1999999999
    from Hector9000.utils import HectorSystem
    assert (HectorSystem.SET_TIME_MIN, HectorSystem.SET_TIME_MAX) == (1700000000, 1999999999)


def test_short_configured_admin_password_is_warned_about(tmp_path, capsys):
    assert SS.load_admin_password(str(tmp_path), env={"HECTOR_ADMIN_PASSWORD": "short"}) == "short"
    assert "WARNING" in capsys.readouterr().out
    SS.load_admin_password(str(tmp_path), env={"HECTOR_ADMIN_PASSWORD": "a-long-enough-password"})
    assert "WARNING" not in capsys.readouterr().out


def _raw_request(port, payload, read=True):
    sock = socket.create_connection(("127.0.0.1", port), timeout=5)
    sock.sendall(payload)
    data = b""
    if read:
        try:
            while True:
                chunk = sock.recv(4096)
                if not chunk:
                    break
                data += chunk
        except socket.timeout:
            pass
    sock.close()
    return data


@pytest.fixture
def live(app):
    """A real socket server around the app (loopback, random port)."""
    server = SS.LimitedHTTPServer(("127.0.0.1", 0), SS.Handler, max_connections=3)
    server.app = app
    t = threading.Thread(target=server.serve_forever, daemon=True)
    t.start()
    yield server
    server.shutdown()
    server.server_close()


@pytest.mark.parametrize("length", ["-1", "-5", "abc", "99999"])
def test_bad_content_length_is_rejected_before_anything_is_read(live, length):
    port = live.server_address[1]
    reply = _raw_request(port, ("GET /healthz HTTP/1.0\r\nContent-Length: %s\r\n\r\n" % length).encode())
    assert reply.startswith(b"HTTP/1.0 400") or reply.startswith(b"HTTP/1.0 413")


def test_healthz_works_over_a_real_socket(live):
    reply = _raw_request(live.server_address[1], b"GET /healthz HTTP/1.0\r\n\r\n")
    assert reply.startswith(b"HTTP/1.0 200") and reply.endswith(b"ok")


def test_connection_limit_answers_503_instead_of_piling_up_threads(live):
    port = live.server_address[1]
    def until(prefix, seconds=5):
        """Ask until the answer starts with prefix (the server thread may need a moment under load)."""
        deadline = time.time() + seconds
        while True:
            try:
                reply = _raw_request(port, b"GET /healthz HTTP/1.0\r\n\r\n")
            except ConnectionError:       # a rejected client may get a reset instead of the 503: ask again
                reply = b""
            if reply.startswith(prefix) or time.time() > deadline:
                return reply
            time.sleep(0.1)

    holders = [socket.create_connection(("127.0.0.1", port), timeout=5) for _ in range(3)]  # send nothing
    try:
        assert until(b"HTTP/1.1 503").startswith(b"HTTP/1.1 503")
    finally:
        for h in holders:
            h.close()
    # the slots are free again once the holders are gone
    assert until(b"HTTP/1.0 200").startswith(b"HTTP/1.0 200")


def test_slow_client_is_cut_off_after_the_total_deadline(live, monkeypatch):
    monkeypatch.setattr(SS, "REQUEST_DEADLINE", 0.5)
    port = live.server_address[1]
    sock = socket.create_connection(("127.0.0.1", port), timeout=5)
    sock.sendall(b"GET /healthz HTTP/1.0\r\n")          # never finishes the request
    time.sleep(0.2)
    sock.sendall(b"X-A: 1\r\n")                          # a byte now and then does not help
    t0 = time.time()
    try:
        data = sock.recv(100)       # b"" once the server closed the connection
    except OSError:
        data = b""
    assert data == b"" and time.time() - t0 < 3
    sock.close()


def test_global_login_limit_does_not_lock_out_the_admin_who_is_already_in(app):
    # the admin's browser has logged in successfully a moment ago (it polls every 5 s)
    assert app.route("GET", "/admin", basic(), ip="10.5.5.5")[0] == 200
    for i in range(SS.GLOBAL_LOGIN_FAILS):                    # an attacker uses up the global budget
        app.route("GET", "/admin", basic(pw="x"), ip="10.7.0.%d" % i)
    assert app.route("GET", "/admin", basic(), ip="10.7.9.9")[0] == 429     # a stranger is locked out
    assert app.route("GET", "/admin", basic(), ip="10.5.5.5")[0] == 200     # the known device is not
    # the trust only lasts a while
    app.clock_obj.t += SS.TRUST_S + 1
    for i in range(SS.GLOBAL_LOGIN_FAILS):
        app.route("GET", "/admin", basic(pw="x"), ip="10.7.1.%d" % i)
    assert app.route("GET", "/admin", basic(), ip="10.5.5.5")[0] == 429


def test_this_machine_is_never_locked_out_by_the_global_limit(app):
    for i in range(SS.GLOBAL_LOGIN_FAILS):
        app.route("GET", "/admin", basic(pw="x"), ip="10.7.0.%d" % i)
    assert app.route("GET", "/admin", basic(), ip="127.0.0.1")[0] == 200


def test_a_wrong_password_never_earns_trust(app):
    assert app.route("GET", "/admin", basic(pw="x"), ip="10.6.6.6")[0] == 401
    for i in range(SS.GLOBAL_LOGIN_FAILS):
        app.route("GET", "/admin", basic(pw="x"), ip="10.7.0.%d" % i)
    assert app.route("GET", "/admin", basic(), ip="10.6.6.6")[0] == 429


def test_a_client_that_hangs_up_does_not_spam_the_log(live, capsys):
    port = live.server_address[1]
    for _ in range(5):
        sock = socket.create_connection(("127.0.0.1", port), timeout=5)
        sock.sendall(b"GET /api/stats HTTP/1.0\r\n\r\n")
        sock.close()                       # gone before the answer is written
    time.sleep(0.5)
    assert "Traceback" not in capsys.readouterr().err


# ------------------------------------------------ Matrix settings in the dashboard --
@pytest.fixture
def cfg_app(web, tmp_path, monkeypatch):
    """An app whose Matrix settings can be edited (state dir + empty environment)."""
    calls = []

    def fake_open(req, timeout=10):
        calls.append((req.get_method(), req.full_url, req.get_header("Authorization")))
        return type("R", (), {"__enter__": lambda s: s, "__exit__": lambda s, *a: False,
                              "read": lambda s, n=-1: b"{}"})()

    monkeypatch.setattr(N, "_open_no_redirect", fake_open)
    clock = Clock()
    store = StatsStore(":memory:")
    notifier = N.Notifier([], clock=clock)
    recorder = StatsRecorder(store, on_error=lambda l, s, m: None)
    state = tmp_path / "state"
    a = SS.StatsApp(store, recorder, notifier, lambda t, p, r=False: None, "s3cret",
                    health=lambda: {}, clock=clock, web_dir=web, state_dir=str(state), env={})
    a.http_calls, a.state = calls, state
    return a


FORM = {"action": "save_notify", "enabled": True, "homeserver": "https://matrix.example.org",
        "room": "!abc:example.org", "token": "syt_secrettoken123", "level": "error", "msgtype": "m.notice"}


def test_saving_matrix_settings_switches_the_notifier_on_without_a_restart(cfg_app):
    assert not cfg_app.notifier.enabled
    res = post(cfg_app, FORM)
    assert res[0] == 200 and body_json(res)["ok"] is True
    assert cfg_app.notifier.enabled and cfg_app.notifier.status()["min_level"] == "error"
    assert cfg_app.notifier.backends[0].msgtype == "m.notice"
    path = cfg_app.state / "notify.json"
    assert oct(os.stat(path).st_mode & 0o777) == "0o600"
    cfg = body_json(res)["config"]
    assert cfg["source"] == "dashboard" and cfg["token_set"] is True and cfg["enabled"] is True


def test_the_token_never_leaves_the_server(cfg_app):
    post(cfg_app, FORM)
    overview = cfg_app.route("GET", "/api/admin/overview", basic(), b"", "10.0.0.5")[2].decode()
    assert "syt_secrettoken123" not in overview
    saved = post(cfg_app, dict(FORM, token=""))[2].decode()
    assert "syt_secrettoken123" not in saved
    assert "syt_secrettoken123" not in json.dumps(cfg_app.store.recent_events(50))
    assert "syt_secrettoken123" not in cfg_app.route("GET", "/api/stats", {}, b"", "10.0.0.5")[2].decode()


def test_an_empty_token_field_keeps_the_stored_token(cfg_app):
    post(cfg_app, FORM)
    res = post(cfg_app, dict(FORM, token="", level="warning"))
    assert body_json(res)["ok"] is True
    assert cfg_app.notifier.backends[0].token == "syt_secrettoken123"
    assert cfg_app.notifier.status()["min_level"] == "warning"


@pytest.mark.parametrize("change", [{"homeserver": "http://matrix.example.org"}, {"room": "#alias:example.org"},
                                    {"token": "kurz"}, {"level": "laut"}, {"homeserver": ""}])
def test_invalid_settings_are_refused_and_change_nothing(cfg_app, change):
    post(cfg_app, FORM)
    before = cfg_app.notifier.backends[0].homeserver
    res = post(cfg_app, dict(FORM, **change))
    assert res[0] == 400 and body_json(res)["ok"] is False and body_json(res)["error"]
    assert cfg_app.notifier.backends[0].homeserver == before
    assert json.load(open(cfg_app.state / "notify.json"))["room"] == "!abc:example.org"


def test_switching_matrix_off_keeps_the_values_but_stops_sending(cfg_app):
    post(cfg_app, FORM)
    res = post(cfg_app, dict(FORM, enabled=False, token=""))
    assert body_json(res)["ok"] is True and not cfg_app.notifier.enabled
    cfg = body_json(res)["config"]
    assert cfg["enabled"] is False and cfg["token_set"] is True and cfg["homeserver"]


def test_reset_deletes_the_file_and_falls_back_to_the_environment(cfg_app):
    cfg_app.env = {"HECTOR_MATRIX_HOMESERVER": "https://env.example", "HECTOR_MATRIX_ROOM": "!e:env",
                   "HECTOR_MATRIX_TOKEN": "envtoken1234", "HECTOR_NOTIFY_LEVEL": "info"}
    post(cfg_app, FORM)
    assert cfg_app.notifier.backends[0].homeserver == "https://matrix.example.org"
    res = post(cfg_app, {"action": "reset_notify"})
    assert body_json(res)["ok"] is True and not (cfg_app.state / "notify.json").exists()
    assert cfg_app.notifier.backends[0].homeserver == "https://env.example"
    assert cfg_app.notifier.status()["min_level"] == "info"
    assert body_json(res)["config"]["source"] == "env"


def test_join_uses_the_saved_settings_and_reports_failures(cfg_app):
    res = post(cfg_app, {"action": "join_matrix"})
    assert res[0] == 400 and "nicht eingerichtet" in body_json(res)["error"]
    post(cfg_app, FORM)
    res = post(cfg_app, {"action": "join_matrix"})
    assert body_json(res)["ok"] is True
    assert cfg_app.http_calls[-1] == ("POST", "https://matrix.example.org/_matrix/client/v3/join/%21abc%3Aexample.org",
                                      "Bearer syt_secrettoken123")


def test_settings_actions_need_the_admin_login_and_the_csrf_header(cfg_app):
    for action in ("save_notify", "reset_notify", "join_matrix"):
        assert post(cfg_app, dict(FORM, action=action), headers={"Authorization": ""})[0] == 401
        assert post(cfg_app, dict(FORM, action=action), headers={"X-Hector-Admin": "0"})[0] == 403
    assert not (cfg_app.state / "notify.json").exists()


def test_without_a_state_dir_the_settings_cannot_be_saved(app):
    assert post(app, FORM)[0] == 400
    assert body_json(app.route("GET", "/api/admin/overview", basic(), b"", "10.0.0.5"))["notify_config"]["editable"] is False


def test_stored_settings_are_used_at_startup(web, tmp_path):
    from Hector9000.utils import NotifySettings as NS
    NS.save(str(tmp_path), {"enabled": True, "homeserver": "https://m.example", "room": "!r:m",
                            "token": "syt_stored_token", "level": "critical", "msgtype": "m.text"})
    ns = type("A", (), {"demo": False})()
    app = SS.build_app(ns, env={"HECTOR_STATE_DIR": str(tmp_path), "HECTOR_ADMIN_PASSWORD": "x" * 14,
                                "HECTOR_DB": str(tmp_path / "none.db")})
    assert app.notifier.enabled and app.notifier.status()["min_level"] == "critical"
    assert app.notifier.backends[0].token == "syt_stored_token"


def test_first_save_after_a_hector_env_setup_keeps_the_env_token(cfg_app):
    cfg_app.env = {"HECTOR_MATRIX_HOMESERVER": "https://env.example", "HECTOR_MATRIX_ROOM": "!e:env",
                   "HECTOR_MATRIX_TOKEN": "envtoken1234"}
    cfg = cfg_app.notify_config()
    assert cfg["source"] == "env" and cfg["token_set"] is True and cfg["homeserver"] == "https://env.example"
    res = post(cfg_app, dict(FORM, token="", homeserver="https://env.example/"))
    assert body_json(res)["ok"] is True
    assert cfg_app.notifier.backends[0].token == "envtoken1234"
    assert "envtoken1234" not in res[2].decode()


def test_a_kept_token_cannot_be_redirected_to_another_server(cfg_app):
    """Admin login + empty token field + other homeserver must not make the bot send the old token there."""
    cfg_app.env = {"HECTOR_MATRIX_HOMESERVER": "https://env.example", "HECTOR_MATRIX_ROOM": "!e:env",
                   "HECTOR_MATRIX_TOKEN": "envtoken1234"}
    res = post(cfg_app, dict(FORM, token="", homeserver="https://evil.example"))      # token from hector.env
    assert res[0] == 400 and "Token" in body_json(res)["error"]
    post(cfg_app, dict(FORM, homeserver="https://env.example"))                      # now a stored token
    for target in ("https://evil.example", "https://evil.example/"):
        res = post(cfg_app, dict(FORM, token="", homeserver=target))
        assert res[0] == 400
    assert cfg_app.notifier.backends[0].homeserver == "https://env.example"
    assert json.load(open(cfg_app.state / "notify.json"))["homeserver"] == "https://env.example"
    post(cfg_app, {"action": "join_matrix"})
    post(cfg_app, {"action": "test_notification"})
    cfg_app.notifier.process(cfg_app.clock())
    assert all(url.startswith("https://env.example/") for _, url, _ in cfg_app.http_calls)
    # the admin may use a token of their own with another server
    assert body_json(post(cfg_app, dict(FORM, token="syt_own_token_xx", homeserver="https://evil.example")))["ok"] is True


def test_a_failed_write_leaves_the_running_notifier_untouched(cfg_app, monkeypatch):
    post(cfg_app, FORM)
    before = cfg_app.notifier.backends[0]

    def boom(*a, **k):
        raise OSError("Datenträger voll")
    monkeypatch.setattr(SS.NotifySettings, "save", boom)
    res = post(cfg_app, dict(FORM, level="critical"))
    assert res[0] == 500 and "speichern" in body_json(res)["error"]
    assert cfg_app.notifier.backends[0] is before and cfg_app.notifier.status()["min_level"] == "error"
    monkeypatch.setattr(SS.NotifySettings, "delete", boom)
    res = post(cfg_app, {"action": "reset_notify"})
    assert res[0] == 500 and cfg_app.notifier.backends[0] is before


# ------------------------------------------------------------------ vital signs --
WIRELESS = """Inter-| sta-|   Quality        |   Discarded packets               | Missed | WE
 face | tus | link level noise |  nwid  crypt   frag  retry   misc | beacon | 22
 wlan0: 0000   54.  -56.  -256        0      0      0      0      0        0
"""
NET_DEV = """Inter-|   Receive                                                |  Transmit
 face |bytes    packets errs drop fifo frame compressed multicast|bytes    packets errs drop fifo colls carrier compressed
    lo: 9999999   100    0    0    0     0          0         0  9999999   100    0    0    0     0       0          0
  eth0:       0     0    0    0    0     0          0         0        0     0    0    0    0     0       0          0
 wlan0:  123456   900    0    0    0     0          0         0    65432   800    0    0    0     0       0          0
"""


def test_vital_signs_are_read_from_files(tmp_path):
    from Hector9000.utils import SystemHealth as SH

    def put(name, text):
        (tmp_path / name).write_text(text)
        return str(tmp_path / name)

    assert SH.wifi_dbm(put("w", WIRELESS)) == -56.0 and SH.net_bytes(put("n", NET_DEV)) == (123456, 65432)
    assert SH.sd_bytes(put("s", "  100 0 800 5 200 0 4096 9 0 5 14 0 0 0 0 0 0\n")) == 4096 * 512
    assert SH.cpu_mhz(put("c", "1200000\n")) == 1200
    assert SH.memory(put("m", "MemTotal:  1000000 kB\nMemFree: 1 kB\nMemAvailable: 512000 kB\n")) == (48.8, 500)
    assert SH.boot_id(put("b", "abc-def\n")) == "abc-def"
    for reader in (SH.wifi_dbm, SH.sd_bytes, SH.cpu_mhz, SH.boot_id):
        for path in (put("empty", ""), put("junk", "a\nb\nc\nd"), str(tmp_path / "missing")):
            if not (reader is SH.boot_id and path.endswith("junk")):
                assert reader(path) is None, reader
    for path in (str(tmp_path / "empty"), str(tmp_path / "junk"), str(tmp_path / "missing")):
        assert SH.net_bytes(path) == SH.memory(path) == (None, None)
    assert SH.wifi_dbm(put("w2", "\n".join(WIRELESS.splitlines()[:2]))) is None        # no Wi-Fi


def test_answers_of_programs(monkeypatch):
    from Hector9000.utils import SystemHealth as SH
    monkeypatch.setattr(SH, "_run", lambda args, timeout=3: "volt=1.2563V")
    assert SH.core_v() == 1.256
    monkeypatch.setattr(SH, "_run", lambda args, timeout=3: (
        "NRestarts=2\nId=hector-server.service\nLoadState=loaded\n\nNRestarts=0\nId=hector-led.service\nLoadState=not-found"))
    assert SH.unit_restarts() == {"hector-server": 2}
    monkeypatch.setattr(SH, "_run", lambda args, timeout=3: None)
    assert SH.unit_restarts() is None and SH.core_v() is None


def test_power_problems_are_noticed_between_two_looks():
    from Hector9000.utils.SystemHealth import throttle_problems as problems
    assert problems(None) == [] and problems(0, 0) == []
    assert problems(0x50005, None) == ["undervoltage", "throttled"]
    assert problems(0x10000, 0) == ["undervoltage"]                    # it was over before we looked
    assert problems(0x10000, 0x10000) == [] and problems(0x10000, None) == []


def test_bytes_boots_updates_and_crashes_are_counted(app, monkeypatch):
    health = {"boot_id": "one", "net_rx": 1000, "net_tx": 10, "sd_bytes": 5000, "wifi_dbm": -60.0}
    revs, restarts = {"rev": "aaa1111", "branch": "master"}, {"hector-server": 1}
    app.health = lambda: dict(health)
    app.backend_dir = "backend"
    monkeypatch.setattr(SS.SystemHealth, "git_revision", lambda path: dict(revs) if path == "backend" else None)
    monkeypatch.setattr(SS.SystemHealth, "unit_restarts", lambda: dict(restarts))
    monkeypatch.setattr(SS.SystemHealth, "mqtt_exposure", lambda: [])

    def later(seconds=SS.MQTT_CHECK_S, **new):
        app.clock_obj.t += seconds
        health.update(new)
        app.sample_health(app.clock())
        return {k: (c["n"], c["total"]) for k, c in app.store.counters().items()}

    c = later()                                                        # first start after a boot: everything counts
    assert (c["sd"], c["net_rx"], c["event:power_on"][0], c["restart:hector-server"][0]) == ((1, 5000), (1, 1000), 1, 1)
    c = later(sd_bytes=7500, net_rx=1000)
    assert c["sd"] == (2, 7500) and c["net_rx"] == (1, 1000) and c["event:power_on"][0] == 1
    # this service restarts: what happened meanwhile is unknown, nothing is counted twice
    app._raw = None
    c = later(sd_bytes=9000)
    assert c["sd"] == (2, 7500) and "event:update" not in c
    # an update and a crash, then the machine is switched off and on
    revs["rev"], restarts["hector-server"] = "bbb2222", 3
    c = later()
    assert c["event:update"][0] == 1 and c["restart:hector-server"][0] == 3
    assert [e["detail"] for e in app.store.recent_events() if e["kind"] == "update"] == ["backend aaa1111 -> bbb2222"]
    since = app.overview()["versions"]["backend"]["since"]
    assert since == int(app.clock())
    app._raw = None
    restarts["hector-server"] = 0
    c = later(boot_id="two", sd_bytes=300, net_rx=5)
    assert c["sd"] == (3, 7800) and c["event:power_on"][0] == 2 and c["restart:hector-server"][0] == 3
    assert app.overview()["versions"]["backend"]["since"] == since
    public = app.route("GET", "/api/stats", {})[2].decode()
    assert "bbb2222" not in public and json.loads(public)["machine"]["updates"] == 1


def test_big_statistics_are_not_computed_again_and_again(app, monkeypatch):
    calls = []
    real = app.store.public_stats
    monkeypatch.setattr(app.store, "public_stats", lambda *a, **k: calls.append(1) or real(*a, **k))
    app.public_stats()
    app.clock_obj.t += SS.STATS_CACHE_S + 1
    app.public_stats()
    assert len(calls) == 2
    app._stats_cost = 3.0                                              # a slow machine with a lot of data
    app.clock_obj.t += 50
    app.public_stats()
    assert len(calls) == 2 and app.public_stats(fresh=True) and len(calls) == 3
    app._stats_cost, app.clock_obj.t = 0.0, app.clock_obj.t + 60
    with app._stats_lock:                                              # somebody else is at it: the old numbers do
        assert app.public_stats()["totals"]["served"] == 0
    assert len(calls) == 3


def test_a_stop_of_the_service_saves_the_last_taps(tmp_path):
    import signal
    import subprocess
    import sys
    env = dict(os.environ, HECTOR_STATE_DIR=str(tmp_path), HECTOR_STATS_PORT="0", HECTOR_STATS_BIND="127.0.0.1",
               HECTOR_ADMIN_PASSWORD="x" * 14, HECTOR_ENV_FILE="/dev/null", HECTOR_MQTT_HOST="127.0.0.1")
    code = ("import sys, threading; from Hector9000 import StatsServer as S\n"
            "def fake(app, host):\n"
            "    app.recorder._flushed = 9e18; app.recorder.tick = lambda now: None\n"
            "    t = threading.Timer(1.5, app.store.add_ui, (1000, 'page')); t.daemon = True; t.start()\n"     # after the first sample
            "S.run_mqtt = fake; S.main([])")
    p = subprocess.Popen([sys.executable, "-u", "-c", code], env=env, stdout=subprocess.PIPE, text=True,
                         cwd=os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    for line in p.stdout:
        if "listening" in line:
            break
    time.sleep(2.5)
    p.send_signal(signal.SIGTERM)
    p.communicate(timeout=10)
    assert p.returncode == 0
    assert [e["action"] for e in StatsStore(str(tmp_path / "stats.db")).recent_ui()] == ["page"]


def test_facts_for_the_idle_screen(app):
    facts = json.loads(Events.facts_event(app.public_stats()))
    assert set(facts) == {"today", "today_ml", "total", "favorite"} and facts["total"] >= facts["today"] >= 0


def test_a_changed_bottle_is_full_again(app):
    now = app.clock()
    app.recorder.handle("Hector9000/event/refilled", Events.refilled_event("rum", now), now)
    rum = {b["code"]: b for b in app.store.bottle_levels(now)}["rum"]
    assert rum["remaining_ml"] == rum["capacity_ml"]


def test_the_display_asks_for_the_statistics(app):
    seed_demo(app.store, now=app.clock())
    app.on_mqtt("Hector9000/get_stats", b"true", app.clock())
    topic, payload, retained = app.published[-1]
    answer, stats = json.loads(payload), app.public_stats()
    assert topic == "Hector9000/get_stats/return" and not retained and len(payload.encode()) < 4096
    assert answer["total"] == stats["totals"]["served"] > 0 and answer["today"] == stats["recent"]["today"]
    assert answer["drinks"][0] == {"name": stats["by_drink"][0]["name"], "count": stats["by_drink"][0]["count"]}
    assert 0 < len(answer["ingredients"]) <= 5 and answer["best_day"]["count"] >= answer["today"]


def test_statistics_for_the_display_without_drinks_or_with_an_error(app, monkeypatch):
    empty = json.loads(Events.stats_answer(StatsStore(":memory:").public_stats(app.clock())))
    assert empty["total"] == 0 and empty["drinks"] == [] and empty["best_day"] is None and empty["since_last_s"] is None
    before = len(app.published)
    app.on_mqtt("Hector9000/get_stats", b"true", app.clock(), True)       # an old retained question
    monkeypatch.setattr(app, "public_stats", lambda now=None: 1 / 0)
    app.on_mqtt("Hector9000/get_stats", b"true", app.clock())
    assert len(app.published) == before


def test_other_messages_still_reach_the_recorder(app):
    before = app.recorder.messages
    app.on_mqtt("Hector9000/event/ui", b'{"action":"bell"}', app.clock())
    assert app.recorder.messages == before + 1


# ----------------------------------------------------------- out of order --
def service(app, state, **fault):
    app.on_mqtt(Events.TOPIC_SERVICE, Events.service_event(state, fault or None).encode(), app.clock(), True)


def test_the_chat_is_told_once_that_hector_is_out_of_order_and_once_that_it_is_back(app):
    def said():
        texts = [i["text"] for i in app.notifier.queue]
        app.notifier.queue.clear()
        return texts
    service(app, "open")
    assert said() == []
    service(app, "locked", reason="Tschunk: Waage tot", by="auto", ts=100)
    texts = said()
    assert len(texts) == 1 and "Außer Betrieb! Tschunk: Waage tot." in texts[0] and "!entsperren" in texts[0]
    app._fault_told = []                                    # this service or the broker restarts
    service(app, "locked", reason="Tschunk: Waage tot", by="auto", ts=100)
    app.on_mqtt(Events.TOPIC_SERVICE, b"nonsense", app.clock(), True)
    service(app, "off", reason="Tschunk: Waage tot", by="auto", ts=100)
    assert said() == []
    service(app, "open")
    assert "Wieder in Betrieb" in said()[0]
    service(app, "locked", reason="", by="display", ts=100)     # the same second: a new one all the same
    assert "Von Hand gemeldet" in said()[0]
    for n in range(50):
        service(app, "open")
        service(app, "locked", reason="", by="display", ts=200 + n)
    assert len(said()) <= SS.FAULT_MESSAGES_H


def test_a_missing_hardware_server_puts_hector_out_of_order(app, monkeypatch):
    monkeypatch.setattr(SS.SystemHealth, "running_processes", lambda: {"server": app.up, "led": False})
    app.expected_processes, app.up = ["server", "led"], False
    app.watchdog.expected = ["server", "led"]
    orders = lambda: [json.loads(p) for t, p, _ in app.published if t == Events.TOPIC_SET_FAULT]
    app.sample_health(1000)
    assert orders() == []                                   # it may just restart
    app.sample_health(1061)
    assert len(orders()) == 1 and orders()[0]["by"] == "watchdog"
    service(app, "locked", reason="x", by="watchdog", ts=1061)
    app.sample_health(1122)
    assert len(orders()) == 1
    app.up = True
    service(app, "open")
    app.sample_health(1183)
    app.sample_health(1300)
    assert len(orders()) == 1


def test_the_error_entry_of_out_of_order_does_not_reach_the_chat_twice(tmp_path):
    import argparse
    app = SS.build_app(argparse.Namespace(demo=True), {"HECTOR_ADMIN_PASSWORD": "x" * 12})
    app.notifier.backends = [SpyBackend()]
    for text in (Events.OUT_OF_ORDER + ": x", "etwas anderes"):
        app.on_mqtt(Events.TOPIC_ERROR, Events.error_event("controller", text, "critical").encode(), app.clock())
    assert [i["text"] for i in app.notifier.queue if "x" in i["text"][-3:]] == [] and len(app.notifier.queue) == 1
    assert len([e for e in app.store.recent_errors(100) if e["message"].startswith(Events.OUT_OF_ORDER)]) == 1


def test_the_setup_needs_the_password_and_an_abort_needs_a_drink(app):
    app.setup.wait_s = 0.01
    assert app.route("GET", "/api/admin/setup", {}, b"", "10.0.0.9")[0] == 401
    status, _, body = app.route("GET", "/api/admin/setup", {"Authorization": "Basic " + base64.b64encode(b"admin:s3cret").decode()}, b"", "10.0.0.9")
    assert status == 200 and json.loads(body)["setup"] is None
    app.published.clear()
    assert app.action("abort", {})[0] == 409 and not app.published
    assert app.action("theme", {"theme": "pink"})[0] == 200
    assert app.published == [("Hector9000/LEDStrip/theme", "pink", True)]


MP4 = b"\0\0\0\x18ftypisom" + b"x" * 200000


def test_the_film_is_kept_here_and_only_the_display_gets_it(tmp_path):
    a = SS.build_app(type("Args", (), {"demo": False})(), {
        "HECTOR_STATE_DIR": str(tmp_path), "HECTOR_ADMIN_PASSWORD": "right-password", "HECTOR_EXPECT_PROCESSES": ""})
    server = SS.LimitedHTTPServer(("127.0.0.1", 0), SS.Handler)
    server.app = a
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = "http://127.0.0.1:%d" % server.server_address[1]
    login = {"Authorization": "Basic " + base64.b64encode(b"admin:right-password").decode()}

    def ask(path, data=None, headers=None):
        try:
            with urllib.request.urlopen(urllib.request.Request(base + path, data, headers or {}), timeout=5) as r:
                return r.status, r.headers, r.read()
        except urllib.error.HTTPError as e:
            return e.code, e.headers, e.read()

    def send(data, **more):
        return ask("/api/admin/film", data, dict(login, **{"X-Hector-Admin": "1", "Content-Type": "video/mp4"}, **more))

    try:
        assert json.loads(ask("/api/film")[2]) == {"size": 0, "version": 0, "offset_ms": 0}
        assert ask("/film.mp4")[0] == 404
        assert ask("/api/admin/film", b"small", {"X-Hector-Admin": "1", "Content-Type": "video/mp4"})[0] == 401
        assert send(b"<html>" * 10)[0] == 400
        assert send(MP4, Origin="http://evil.example")[0] == 403
        assert send(MP4)[0] == 200
        status, headers, data = ask("/film.mp4")
        assert (status, headers["Content-Type"], data) == (200, "video/mp4", MP4)
        status, headers, data = ask("/api/film")
        assert json.loads(data)["size"] == len(MP4) and headers["Access-Control-Allow-Origin"] == "*"
        assert not list(tmp_path.glob("*.tmp"))
    finally:
        server.shutdown()
        server.server_close()
    for path in ("/film.mp4", "/api/film"):
        assert a.route("GET", path, {}, ip="192.168.1.20")[0] == 404
    assert a.action("film_offset", {"ms": -120})[0] == 200 and a.film.info()["offset_ms"] == -120
    for bad in (True, "5", 501, None):
        assert a.action("film_offset", {"ms": bad})[0] == 400
    assert a.film.save(io.BytesIO(b"\0\0\0\x18ftyp"), 500) and a.film.read() == MP4        # cut off: the old one stays
    assert a.film.save(io.BytesIO(b""), SS.Film.__init__.__globals__["MAX_BYTES"] + 1)
    assert a.action("film_delete", {})[0] == 200 and a.film.read() is None


# ------------------------------------------------------------- donation box --
def drinks(app, n, status="ok"):
    """Drinks as the controller reports them, a minute apart. Returns what the chat was told."""
    before = len(app.backend.sent)
    for _ in range(n):
        app.clock_obj.t += 60
        now = app.clock()
        app.on_mqtt("Hector9000/event/dose", json.dumps({"drink_id": 1, "drink": "Mule", "ts": now, "ingredients": [
            {"code": "vodka", "name": "Vodka", "ml": 40, "alcohol": True}]}), now)
        app.on_mqtt("Hector9000/event/dose_done", json.dumps({"drink_id": 1, "status": status, "ts": now}), now)
        app.donations_tick(now)
        app.notifier.process()
    return app.backend.sent[before:]


def test_every_25_drinks_the_chat_is_asked_to_empty_the_donation_box(app):
    app.donations_tick(app.clock())
    assert drinks(app, 24) == []
    assert drinks(app, 5, "aborted") == drinks(app, 5, "failed") == []
    assert drinks(app, 1, "partial") == ["Bitte leere meine Spendenkasse."]
    assert drinks(app, 24) == []
    assert drinks(app, 1) == ["Bitte leere meine Spendenkasse."]


def restarted(app):
    a = SS.StatsApp(app.store, app.recorder, app.notifier, app.publish, "s3cret", clock=app.clock)
    a.backend, a.clock_obj = app.backend, app.clock_obj
    return a


def test_a_restart_neither_forgets_nor_repeats_the_donation_box(app):
    app.donations_tick(app.clock())
    drinks(app, 20)
    app = restarted(app)
    app.donations_tick(app.clock())
    assert len(drinks(app, 5)) == 1
    app = restarted(app)
    app.donations_tick(app.clock())
    app.notifier.process()
    assert len(app.backend.sent) == 1 and drinks(app, 24) == [] and len(drinks(app, 1)) == 1


def test_an_update_in_the_middle_of_the_congress_says_nothing_about_old_drinks(app):
    for i in range(60):
        app.store.finish_dose(app.store.start_dose(i, 1, "Mule", True), i, "ok")
    app.donations_tick(app.clock())
    assert drinks(app, 14) == [] and len(drinks(app, 1)) == 1


def test_donation_box_waits_for_the_chat_and_ignores_the_minimum_level(app):
    app.donations_tick(app.clock())
    app.notifier.reconfigure([], "critical")
    assert drinks(app, 26) == []
    app.notifier.reconfigure([app.backend], "critical")
    assert drinks(app, 1) == ["Bitte leere meine Spendenkasse."]


def test_invented_drinks_cannot_flood_the_chat_with_the_donation_box(app):
    app.donations_tick(app.clock())
    for i in range(500):
        app.store.finish_dose(app.store.start_dose(i, 1, "Mule", True), i, "ok")
        app.donations_tick(app.clock())
    app.notifier.process()
    assert len(app.backend.sent) == 1


def test_deleted_drinks_still_count_for_the_donation_box(app, monkeypatch):
    monkeypatch.setattr("Hector9000.utils.StatsStore.MAX_DOSES", 10)
    app.donations_tick(app.clock())
    drinks(app, 24)
    app.store.prune(app.clock())
    assert app.store.served_count() == 24 and len(drinks(app, 1)) == 1
