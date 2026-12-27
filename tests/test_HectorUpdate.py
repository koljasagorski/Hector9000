"""deploy/hector-update against local git repositories, with stand-ins for systemctl, curl & co."""
import fcntl
import json
import os
import shutil
import subprocess

import pytest

SCRIPT = os.path.join(os.path.dirname(__file__), "..", "deploy", "hector-update")
pytestmark = pytest.mark.skipif(not shutil.which("flock"), reason="needs Linux tools (flock)")

FAKES = {
    "id": 'echo 0',
    # a unit is down while the installed WebUI contains a file named "broken-<unit>"
    "systemctl": '''echo "$*" >> "$FAKE/calls"
case "$1" in
    is-active) [ "$3" != hector-maint ] && [ ! -e "$HECTOR_PREFIX/webui/broken-$3" ] ;;
    is-failed) false ;;
    show) case "$*" in *ActiveState*) cat "$FAKE/button" ;; *) echo 0 ;; esac ;;
esac''',
    "curl": '''case "$*" in
    *api/stats*) echo "{\\"live\\": {\\"state\\": \\"$(cat "$FAKE/live")\\"}}" ;;
    *) echo x >> "$FAKE/asked"; url="${@: -1}"; sha="${url##*head_sha=}"; sha="${sha%%&*}"
       echo "{\\"workflow_runs\\": [{\\"head_sha\\": \\"$sha\\", \\"conclusion\\": \\"$(cat "$FAKE/ci")\\"}]}" ;;
esac''',
    "journalctl": 'cat "$FAKE/journal"',
    # drink: so many lines, so often nobody answers once the services were restarted (a drink is being made)
    "mosquitto_sub": '''if grep -q "restart hector.target" "$FAKE/calls" && [ -s "$FAKE/drink" ]; then
    sed -i 1d "$FAKE/drink"; [ -s "$FAKE/drink" ] || echo idle > "$FAKE/live"; exit 0
fi
case "$*" in
    *update/pause*) head -1 "$FAKE/display"; [ "$(wc -l < "$FAKE/display")" -lt 2 ] || sed -i 1d "$FAKE/display" ;;
    *"$(cat "$FAKE/silent")"*) ;;
    *) echo answer ;;
esac''',     # silent: part of a topic
    "mosquitto_pub": 'case "$*" in *update/state*) echo "$*" >> "$FAKE/told" ;; esac',
}
PROVISION = 'PACKAGES=(git)\necho "$*" >> "$FAKE/provision"\n[ ! -e "$HECTOR_PREFIX/backend/bad-provision" ]\n'


class Pi:
    def __init__(self, tmp):
        self.tmp, self.fake, self.state = tmp, tmp / "fake", tmp / "state"
        (tmp / "bin").mkdir()
        self.fake.mkdir()
        for name, body in FAKES.items():
            f = tmp / "bin" / name
            f.write_text("#!/usr/bin/env bash\n" + body + "\n")
            f.chmod(0o755)
        self.set(live="idle", ci="success", journal="", calls="", provision="", told="", silent="nobody", drink="",
                 display="", button="inactive", asked="")      # display: its answers, one after the other; empty: an old one
        self.env = dict(
            os.environ, PATH="%s:%s" % (tmp / "bin", os.environ["PATH"]), FAKE=str(self.fake),
            HECTOR_PREFIX=str(tmp / "opt"), HECTOR_UPDATE_CONF=str(tmp / "update.conf"),
            HECTOR_UPDATE_STATE=str(self.state), HECTOR_UPDATE_LOCK=str(tmp / "lock"),
            HECTOR_UPDATE_SETTLE="0", HECTOR_UPDATE_SAMPLE="0", HECTOR_UPDATE_MIN_FREE_MB="1",
            HECTOR_UPDATE_PAUSE_WAIT="0", HECTOR_UPDATE_GAP="0", HECTOR_UPDATE_LOCK_WAIT="1",
            GIT_CONFIG_GLOBAL=str(tmp / "gitconfig"), GIT_CONFIG_NOSYSTEM="1")
        (tmp / "gitconfig").write_text(
            '[user]\nname=t\nemail=t@example.org\n[url "%s/"]\ninsteadOf=https://github.com/\n' % (tmp / "hub"))
        for name in ("backend", "webui"):
            src = tmp / "hub" / "x" / name
            src.mkdir(parents=True)
            self.git(src, "init", "-q", "-b", "master")
            if name == "backend":
                (src / "deploy").mkdir()
                (src / "deploy" / "provision.sh").write_text(PROVISION)
            self.push(name, "file", "old\n")
            self.git(tmp, "clone", "-q", "https://github.com/x/" + name, str(tmp / "opt" / name))
            self.git(tmp / "opt" / name, "checkout", "-q", "-b", "feature/old")

    def set(self, **files):
        for name, text in files.items():
            (self.fake / name).write_text(text)

    def git(self, cwd, *args):
        return subprocess.run(("git",) + args, cwd=str(cwd), env=self.env, check=True,
                              stdout=subprocess.PIPE, universal_newlines=True).stdout.strip()

    def push(self, repo, name, text):
        src = self.tmp / "hub" / "x" / repo
        (src / name).write_text(text)
        self.git(src, "add", "-A")
        self.git(src, "commit", "-q", "-m", name)
        return self.git(src, "rev-parse", "HEAD")

    def head(self, repo):
        return self.git(self.tmp / "opt" / repo, "rev-parse", "HEAD")

    def run(self, *args):
        p = subprocess.run(["bash", SCRIPT] + list(args), env=self.env, stdout=subprocess.PIPE,
                           stderr=subprocess.STDOUT, universal_newlines=True, timeout=60)
        return p.returncode, p.stdout

    def told(self):
        """the states the display was told, in order"""
        lines = (self.fake / "told").read_text().splitlines()
        assert all(" -r " in line for line in lines)      # the display is restarted in between
        return [json.loads(line[line.index("{"):])["state"] for line in lines]

    def kiosk_is_back(self):
        calls = (self.fake / "calls").read_text().splitlines()
        return "start hector-kiosk" in calls[calls.index("stop hector-kiosk"):]


@pytest.fixture
def pi(tmp_path):
    return Pi(tmp_path)


def test_installs_a_green_version_once_and_leaves_apt_alone(pi):
    b, w = pi.push("backend", "file", "new\n"), pi.push("webui", "file", "new\n")
    code, out = pi.run()
    assert code == 0, out
    assert (pi.head("backend"), pi.head("webui")) == (b, w)
    assert (pi.state / "deployed").read_text().split() == [b, w]
    assert (pi.fake / "provision").read_text() == "--skip-apt\n"
    assert pi.kiosk_is_back()
    assert "up to date" in pi.run()[1]
    assert (pi.fake / "provision").read_text() == "--skip-apt\n"


@pytest.mark.parametrize("why", [
    {"ci": "failure"}, {"live": "dosing"}, {"journal": "Server: open valve 3"},
    # a drink, seen only in the log of the server
    {"live": "unknown", "journal": "Server: on_message: Hector9000/Hardware/valve_dose,b'3,40,30,12'"}])
def test_waits_for_green_ci_and_a_quiet_moment(pi, why):
    old = pi.head("backend")
    pi.push("backend", "file", "new\n")
    pi.set(**why)
    code, out = pi.run()
    assert code == 0 and "trying again later" in out
    assert pi.head("backend") == old and "stop hector-kiosk" not in (pi.fake / "calls").read_text()


def test_the_bell_of_the_idle_party_does_not_hold_back_an_update(pi):
    new = pi.push("backend", "file", "new\n")
    pi.set(journal="Server: on_message: Hector9000/Hardware/ping,b'3'\nServer: ping 3 times\n")
    code, out = pi.run()
    assert code == 0 and pi.head("backend") == new, out


def test_a_version_that_breaks_a_service_is_rolled_back_and_not_tried_again(pi):
    old = pi.head("webui")
    pi.push("webui", "broken-hector-server", "")
    code, out = pi.run()
    assert code == 1 and "REJECTED" in out and "hector-server" in out
    assert pi.head("webui") == old and pi.kiosk_is_back()
    assert "failed before" in pi.run()[1]
    fixed = pi.git(pi.tmp / "hub" / "x" / "webui", "rm", "-q", "broken-hector-server") or pi.push("webui", "file", "ok\n")
    assert pi.run()[0] == 0 and pi.head("webui") == fixed


def test_a_service_that_was_broken_before_does_not_block_the_update(pi):
    (pi.tmp / "opt" / "webui" / "broken-hector-led").write_text("")   # untracked: stays broken
    new = pi.push("backend", "file", "new\n")
    code, out = pi.run()
    assert code == 0, out
    assert pi.head("backend") == new


def test_failed_installation_restores_local_edits_and_gives_up_after_three_tries(pi):
    old = pi.head("backend")
    edited = pi.tmp / "opt" / "backend" / "file"
    edited.write_text("edited on the Pi\n")
    pi.push("backend", "bad-provision", "")
    for _ in range(3):
        assert pi.run()[0] == 1
        assert pi.head("backend") == old and edited.read_text() == "edited on the Pi\n"
    assert "failed before" in pi.run()[1]


def test_local_edits_are_kept_as_a_patch(pi):
    (pi.tmp / "opt" / "webui" / "file").write_text("edited on the Pi\n")
    pi.push("webui", "file", "new\n")
    assert pi.run()[0] == 0
    patch, = (pi.state / "local-edits").glob("*/webui.patch")
    assert "+edited on the Pi" in patch.read_text()


def test_switch_and_check_do_not_change_anything(pi):
    old = pi.head("backend")
    pi.push("backend", "file", "new\n")
    assert "ready to install" in pi.run("--check")[1]
    (pi.tmp / "update.conf").write_text("AUTO_UPDATE=0\n")
    assert "switched off" in pi.run()[1]
    assert pi.head("backend") == old


def test_the_button_installs_at_once_even_if_the_timer_is_switched_off(pi):
    new = pi.push("backend", "file", "new\n")
    (pi.tmp / "update.conf").write_text("AUTO_UPDATE=0\n")
    code, out = pi.run("--now")
    assert code == 0 and pi.head("backend") == new, out
    assert pi.told() == ["checking", "loading", "installing", "installing", "updated"] and pi.kiosk_is_back()
    pi.set(told="")
    pi.run("--now")
    assert pi.told() == ["checking", "current"]


@pytest.mark.parametrize("why,state", [
    ({"ci": "failure"}, ["checking", "ci"]), ({"live": "dosing"}, ["checking", "loading", "busy"]),
    # a drink that the statistics do not know about, and cleaning
    ({"silent": "get_drinks", "journal": "Server: dose valve 3"}, ["checking", "loading", "busy"]),
    ({"silent": "arm_position", "journal": "Server: cleaning"}, ["checking", "loading", "busy"])])
def test_the_button_keeps_the_rules_and_says_why_nothing_happens(pi, why, state):
    old = pi.head("backend")
    pi.push("backend", "file", "new\n")
    pi.set(**why)
    assert pi.run("--now")[0] == 0
    assert pi.head("backend") == old and pi.told() == state


def test_the_button_does_not_wait_for_three_quiet_minutes(pi):
    new = pi.push("backend", "file", "new\n")
    pi.set(journal="Server: Return Send - Dosing Complete: ok")      # a drink was finished a moment ago
    assert "trying again later" in pi.run()[1]                       # the timer does wait
    code, out = pi.run("--now")
    assert code == 0 and pi.head("backend") == new, out
    assert pi.told()[-1] == "updated"


def test_the_button_repairs_a_controller_that_answers_nothing(pi):
    new = pi.push("backend", "file", "new\n")
    pi.set(silent="get_drinks")
    assert pi.run("--now")[0] == 0 and pi.head("backend") == new


def test_a_drink_ordered_during_the_check_does_not_bring_the_old_version_back(pi):
    new = pi.push("backend", "file", "new\n")
    pi.set(drink="1\n2\n3\n", journal="Server: dose valve 3")
    code, out = pi.run("--now")
    assert code == 0 and pi.head("backend") == new, out
    assert "somebody is using Hector" in out and pi.told()[-1] == "updated"


def test_a_controller_that_never_answers_again_brings_the_old_version_back(pi):
    old = pi.head("backend")
    pi.push("backend", "file", "new\n")
    pi.set(drink="1\n" * 100, journal="")            # nothing is going on: no reason to wait
    code, out = pi.run("--now")
    assert code == 1 and "drink-list" in out and "somebody is using" not in out
    assert pi.head("backend") == old
    pi.set(drink="1\n" * 100, journal="Server: dose valve 3")      # not for ever either
    pi.push("backend", "file", "newer\n")
    pi.set(calls="")
    assert pi.run()[0] == 0                          # the timer waits for quiet first
    code, out = pi.run("--now")
    assert code == 1 and pi.head("backend") == old, out


def test_the_button_tells_about_the_way_back_and_does_not_try_again(pi):
    old = pi.head("webui")
    pi.push("webui", "broken-hector-server", "")
    assert pi.run("--now")[0] == 1
    assert pi.head("webui") == old and pi.told()[-2:] == ["installing", "failed"]
    pi.run("--now")
    assert pi.told()[-2:] == ["checking", "rejected"]


def test_the_display_hears_about_no_network_a_running_update_and_a_crash(pi):
    shutil.move(str(pi.tmp / "hub"), str(pi.tmp / "gone"))
    pi.run("--now")
    assert pi.told() == ["checking", "offline"]
    pi.set(told="")
    with open(str(pi.tmp / "lock"), "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        pi.run("--now")
    assert pi.told() == ["checking", "running"]
    pi.set(told="")
    shutil.move(str(pi.tmp / "opt" / "backend"), str(pi.tmp / "nobackend"))
    assert pi.run("--now")[0] != 0
    assert pi.told() == ["checking", "failed"]


def test_the_timer_tells_a_display_that_does_not_answer_nothing(pi):
    pi.push("backend", "file", "new\n")
    assert pi.run()[0] == 0
    assert pi.told() == []


def test_the_timer_uses_a_pause_and_the_display_stays_locked_until_the_result(pi):
    new = pi.push("backend", "file", "new\n")
    # a drink was finished a moment ago: without the display that would mean three minutes
    pi.set(display="busy\nfree\n", journal="Server: Return Send - Dosing Complete: ok")
    pi.env["HECTOR_UPDATE_PAUSE_WAIT"] = "20"
    code, out = pi.run()
    assert code == 0 and pi.head("backend") == new, out
    assert pi.told() == ["installing"] * 3 + ["updated"]
    assert (pi.fake / "told").read_text().count('"auto": true') == 4


@pytest.mark.parametrize("why,told", [
    ({"display": "busy\n"}, []), ({"display": "busy\n", "button": "activating"}, []),
    ({"display": "free\n", "live": "dosing"}, ["installing", "busy"])])
def test_the_timer_leaves_guests_alone_and_unlocks_the_display(pi, why, told):
    old = pi.head("backend")
    pi.push("backend", "file", "new\n")
    pi.set(**why)
    code, out = pi.run()
    assert code == 0 and "trying again later" in out
    assert pi.head("backend") == old and pi.told() == told


def test_the_timer_unlocks_the_display_after_the_way_back(pi):
    pi.push("webui", "broken-hector-server", "")
    pi.set(display="free\n")
    assert pi.run()[0] == 1
    assert pi.told()[-1] == "failed" and pi.kiosk_is_back()


def test_the_timer_asks_the_api_rarely_and_the_button_always(pi):
    new = pi.push("backend", "file", "new\n")
    asked = lambda: len((pi.fake / "asked").read_text().splitlines())
    pi.set(ci="failure")
    for _ in range(3):
        assert "trying again later" in pi.run()[1]
    assert asked() == 1
    pi.run("--now")
    assert asked() == 2
    version, count, at = (pi.state / "ci-wait").read_text().split("|")
    (pi.state / "ci-wait").write_text("%s|%s|%d" % (version, count, int(at) - 200))
    pi.set(ci="success", display="busy\n")
    for _ in range(2):                                # green, but somebody is at the display
        assert "somebody is at the display" in pi.run()[1]
    assert asked() == 4                               # both repositories, once
    pi.set(display="free\n")
    assert pi.run()[0] == 0 and pi.head("backend") == new and asked() == 4


def test_the_timer_does_not_restart_hector_for_every_single_merge(pi):
    pi.env["HECTOR_UPDATE_GAP"] = "600"
    first = pi.push("backend", "file", "new\n")
    assert pi.run()[0] == 0 and pi.head("backend") == first
    second = pi.push("backend", "file", "newer\n")
    assert "last update was only" in pi.run()[1] and pi.head("backend") == first
    os.utime(str(pi.state / "deployed"), (1, 1))
    assert pi.run()[0] == 0 and pi.head("backend") == second
    third = pi.push("backend", "file", "newest\n")
    assert pi.run("--now")[0] == 0 and pi.head("backend") == third       # the button does not care
