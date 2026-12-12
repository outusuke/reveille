#!/usr/bin/env python3
"""Tests for reveille's unit-file logic. No systemd, GTK or network needed: systemctl calls are stubbed
and everything is written to a temporary XDG_CONFIG_HOME.   Run: python3 test_reveille.py"""
import importlib.machinery, importlib.util, os, shutil, tempfile, time, unittest

TMP = tempfile.mkdtemp()
os.environ["XDG_CONFIG_HOME"] = TMP
HERE = os.path.dirname(os.path.abspath(__file__))
_loader = importlib.machinery.SourceFileLoader("rv", os.path.join(HERE, "reveille"))
_spec = importlib.util.spec_from_loader("rv", _loader)
rv = importlib.util.module_from_spec(_spec)
_loader.exec_module(rv)

CALLS = []
def fake_ctl(*a):
    CALLS.append(a)
    return type("R", (), {"returncode": 0, "stderr": "", "stdout": ""})()
rv.ctl = fake_ctl

WEEKLY = {**rv.DEFAULT_TR, "type": "weekly", "days": ["Mon", "Fri"], "hour": 7, "minute": 30}

def task(**kw):
    t = {"name": "Backup", "kind": "command", "command": 'sh -c "echo $HOME | cat"', "trigger": WEEKLY,
         "catchup": True, "enabled": True, "adv": {}}
    t.update(kw)
    t.setdefault("unit", rv.unique_base(t["name"]))
    return t

def read(path):
    with open(path) as f: return f.read()

def write(name, text):
    os.makedirs(rv.UNITS, exist_ok=True)
    with open(f"{rv.UNITS}/{name}", "w") as f: f.write(text)

SIMPLE_SERVICE = "[Unit]\nDescription=x\n\n[Service]\nType=oneshot\nExecStart=/usr/bin/true\n"
SIMPLE_TIMER = "[Unit]\nDescription=x\n\n[Timer]\nOnCalendar=*-*-* 03:00:00\n\n[Install]\nWantedBy=timers.target\n"


class Base(unittest.TestCase):
    def setUp(self):
        shutil.rmtree(f"{TMP}/systemd", ignore_errors=True)
        shutil.rmtree(f"{TMP}/reveille", ignore_errors=True)
        CALLS.clear()


class RoundTrip(Base):
    def test_command_task_survives_write_and_read(self):
        adv = {"cwd": "/tmp", "env": 'A=1 B="x y"', "timeout": 5, "ac": True, "online": True, "delay": 60}
        t = task(name="Backup 100%", adv=adv)
        self.assertEqual(t["unit"], "backup-100")
        self.assertIsNone(rv.apply_task(t))
        m = rv.load_task("backup-100.timer")
        self.assertTrue(m["full"])
        self.assertEqual(m["name"], "Backup 100%")
        self.assertEqual(m["kind"], "command")
        self.assertEqual(m["trigger"]["days"], ["Mon", "Fri"])
        self.assertEqual((m["trigger"]["hour"], m["trigger"]["minute"]), (7, 30))
        self.assertEqual(m["adv"], {"cwd": "/tmp", "env": "A=1 'B=x y'", "timeout": 5, "ac": True,
                                    "online": True, "delay": 60, "wake": False, "retries": 0, "retry_wait": 5, "low": False, "path": "", "condition": "", "after": "", "then": "", "fail": ""})
        self.assertIn("echo $HOME | cat", m["command"])

    def test_percent_and_dollar_are_escaped_in_the_files(self):
        rv.apply_task(task(name="Backup 100%"))
        svc = read(f"{rv.UNITS}/backup-100.service")
        self.assertIn("Description=Backup 100%%", svc)
        self.assertIn("$$HOME", svc)

    def test_timer_runs_the_command_directly(self):
        rv.apply_task(task(command="true"))
        svc = read(f"{rv.UNITS}/backup.service")
        self.assertIn("ExecStart=/", svc)
        self.assertNotIn("run-task", svc)
        self.assertNotIn("reveille", svc.split("ExecStart=")[1])

    def test_existing_service_task_has_only_a_timer(self):
        rv.apply_task(task(name="Nightly", kind="service", service="foo.service"))
        self.assertFalse(os.path.exists(f"{rv.UNITS}/nightly.service"))
        self.assertIn("Unit=foo.service", read(f"{rv.UNITS}/nightly.timer"))
        m = rv.load_task("nightly.timer")
        self.assertTrue(m["full"]); self.assertEqual((m["kind"], m["service"]), ("service", "foo.service"))

    def test_disabled_task_is_disabled_not_enabled(self):
        rv.apply_task(task(enabled=False))
        self.assertIn(("disable", "--now", "backup.timer"), CALLS)
        self.assertNotIn(("enable", "--now", "backup.timer"), CALLS)

    def test_unknown_command_is_refused_before_anything_is_written(self):
        with self.assertRaises(ValueError):
            rv.apply_task(task(command="definitely-not-a-real-binary-xyz"))
        self.assertFalse(os.path.exists(rv.UNITS) and os.listdir(rv.UNITS))


GPODDER_TIMER = """[Unit]
Description=Run gpodder-update.service every 2 hours

[Timer]
OnCalendar=0/2:00:00
Persistent=true

[Install]
WantedBy=timers.target
"""
GPODDER_SERVICE = """[Unit]
Description=Run gpodder update and download

[Service]
SyslogIdentifier=gpodder update
Type=oneshot
ExecCondition=/bin/sh -c 'nmcli -g METERED general status | grep -qv "yes"'
ExecStart=/usr/bin/systemd-inhibit --what=sleep:idle --mode=block --who="gpodder update" --why="Downloading" /bin/sh -c "flatpak run --command=gpo org.gpodder.gpodder-adaptive update && flatpak run --command=gpo org.gpodder.gpodder-adaptive download"
"""


class Editable(Base):
    """Existing units are editable unless a managed setting can't be represented; unmanaged lines survive saves."""
    def load(self, svc, tim=SIMPLE_TIMER):
        write("x.service", svc); write("x.timer", tim)
        return rv.load_task("x.timer")

    def save(self, m, **changes):
        """What the editor does on Save: the loaded task, changed, with old_name/keep_exec set."""
        t = {k: m[k] for k in ("unit", "name", "kind", "trigger", "catchup", "enabled", "adv", "service")}
        t.update(app=m.get("app"), command=m.get("command"), old_name=m["name"], keep_exec=True)
        t.update(changes)
        self.assertIsNone(rv.apply_task(t))
        return rv.read_text(f"{rv.UNITS}/{m['unit']}.service"), rv.read_text(f"{rv.UNITS}/{m['unit']}.timer")

    def test_plain_unit_is_editable(self):
        self.assertTrue(self.load(SIMPLE_SERVICE)["full"])

    def test_unknown_keys_and_sections_no_longer_lock(self):
        svc = SIMPLE_SERVICE.replace("Type=oneshot", "Type=oneshot\nUser=nobody") + "\n[Install]\nWantedBy=default.target\n"
        self.assertTrue(self.load(svc)["full"])
        self.assertTrue(self.load(SIMPLE_SERVICE, SIMPLE_TIMER.replace("[Timer]\n", "[Timer]\nAccuracySec=1s\n"))["full"])
        self.assertTrue(self.load(SIMPLE_SERVICE.replace("Type=oneshot\n", ""))["full"])
        self.assertTrue(self.load(SIMPLE_SERVICE.replace("oneshot", "simple"))["full"])
        self.assertTrue(self.load(SIMPLE_SERVICE.replace("[Service]", "After=mnt-data.mount\n\n[Service]"))["full"])

    def lock_reason(self, svc):
        m = self.load(svc)
        self.assertFalse(m["full"]); return m["why"]

    def test_still_locked_when_a_managed_setting_cant_be_shown(self):
        self.assertIn("prefix", self.lock_reason(SIMPLE_SERVICE.replace("=/usr/bin/true", "=-/usr/bin/true")))
        self.assertIn("exactly one", self.lock_reason(SIMPLE_SERVICE + "ExecStart=/usr/bin/false\n"))
        self.assertIn("minutes", self.lock_reason(SIMPLE_SERVICE.replace("[Service]\n", "[Service]\nTimeoutStartSec=90\n")))
        self.assertIn("quote", self.lock_reason(SIMPLE_SERVICE.replace("[Service]\n", "[Service]\nEnvironment=\"A=1\n")))

    def test_timer_pointing_at_other_service_is_a_service_task(self):
        write("x.timer", SIMPLE_TIMER.replace("[Timer]\n", "[Timer]\nUnit=other.service\n"))
        m = rv.load_task("x.timer")
        self.assertEqual((m["full"], m["kind"], m["service"]), (True, "service", "other.service"))

    def test_unsupported_schedule_has_no_trigger(self):
        write("x.timer", SIMPLE_TIMER.replace("OnCalendar=*-*-* 03:00:00", "OnActiveSec=5min"))
        m = rv.load_task("x.timer")
        self.assertFalse(m["full"]); self.assertIsNone(m["trigger"])

    def test_gpodder_unit_is_fully_editable(self):
        m = self.load(GPODDER_SERVICE, GPODDER_TIMER)
        self.assertTrue(m["full"]); self.assertEqual(m["kind"], "command")
        self.assertEqual(m["trigger"]["type"], "custom")

    def test_new_schedule_keeps_everything_else_verbatim(self):
        m = self.load(GPODDER_SERVICE, GPODDER_TIMER)
        svc, tim = self.save(m, trigger={**WEEKLY})
        self.assertEqual(svc, GPODDER_SERVICE)                     # untouched byte for byte
        self.assertIn("OnCalendar=Mon,Fri *-*-* 07:30:00", tim)
        self.assertNotIn("0/2:00:00", tim)
        self.assertIn("Description=Run gpodder-update.service every 2 hours", tim)

    def test_changed_command_replaces_only_exec_start(self):
        m = self.load(GPODDER_SERVICE, GPODDER_TIMER)
        svc, _ = self.save(m, command="true", keep_exec=False)
        self.assertIn("ExecCondition=/bin/sh -c 'nmcli -g METERED general status | grep -qv \"yes\"'", svc)
        self.assertIn("SyslogIdentifier=gpodder update", svc)
        self.assertIn("Description=Run gpodder update and download", svc)
        self.assertEqual(svc.count("ExecStart="), 1)
        self.assertIn("ExecStart=/", svc); self.assertNotIn("flatpak", svc)

    def test_new_options_are_added_and_old_ones_removed(self):
        m = self.load(GPODDER_SERVICE, GPODDER_TIMER)
        adv = {"cwd": "/tmp", "env": "A=1", "timeout": 5, "ac": True, "online": True, "delay": 0}
        svc, _ = self.save(m, adv=adv)
        for line in ("WorkingDirectory=/tmp", "Environment=A=1", "TimeoutStartSec=5min", "ConditionACPower=true",
                     f"ExecStartPre={rv.WAIT_NET}", "ExecCondition="):
            self.assertIn(line, svc)
        write("x.service", svc)
        s2 = rv.parse_service("x.service")
        self.assertEqual(s2["adv"], {"cwd": "/tmp", "env": "A=1", "timeout": 5, "ac": True, "online": True, "retries": 0, "retry_wait": 5, "low": False, "path": "",
                                   "condition": "/bin/sh -c 'nmcli -g METERED general status | grep -qv \"yes\"'", "after": "", "then": "", "fail": ""})
        svc3, _ = self.save(m, adv={"cwd": "", "env": "", "timeout": 0, "ac": False, "online": False, "delay": 0})
        self.assertEqual(svc3, GPODDER_SERVICE)

    def test_rename_changes_both_descriptions(self):
        m = self.load(GPODDER_SERVICE, GPODDER_TIMER)
        svc, tim = self.save(m, name="Podcasts")
        self.assertIn("Description=Podcasts", svc); self.assertIn("Description=Podcasts", tim)

    def test_foreign_dependencies_and_conditions_are_kept(self):
        svc = SIMPLE_SERVICE.replace("[Service]", "After=mnt-data.mount network-online.target\nConditionFileNotEmpty=/x\n\n[Service]")
        m = self.load(svc)
        out, _ = self.save(m, adv={"cwd": "", "env": "", "timeout": 0, "ac": False, "online": False, "delay": 0})
        self.assertIn("After=mnt-data.mount network-online.target", out)
        self.assertIn("ConditionFileNotEmpty=/x", out)

    def test_comments_and_continuation_lines(self):
        svc = ("[Unit]\nDescription=x\n# keep me\n\n[Service]\nType=oneshot\n"
               "ExecStart=/usr/bin/echo one \\\n  two\nExecStartPost=/usr/bin/true\n")
        m = self.load(svc)
        self.assertEqual(m["command"], "/usr/bin/echo one two")
        out, _ = self.save(m, command="/usr/bin/true", keep_exec=False)
        self.assertIn("# keep me", out); self.assertIn("ExecStartPost=/usr/bin/true", out)
        self.assertNotIn("two", out)                               # the continuation line went with its ExecStart

    def test_switching_to_existing_service_backs_up_own_service_file(self):
        m = self.load(GPODDER_SERVICE, GPODDER_TIMER)
        self.save(m, kind="service", service="foo.service", keep_exec=False)
        self.assertFalse(os.path.exists(f"{rv.UNITS}/x.service"))
        self.assertEqual(rv.read_text(f"{rv.UNITS}/x.service.reveille-bak"), GPODDER_SERVICE)
        self.assertIn("Unit=foo.service", rv.read_text(f"{rv.UNITS}/x.timer"))

    def test_timer_without_install_section_gets_one(self):
        m = self.load(SIMPLE_SERVICE, "[Timer]\nOnCalendar=daily\n")
        _, tim = self.save(m)
        self.assertIn("[Install]\nWantedBy=timers.target", tim)


class AppTasks(Base):
    def test_app_task_keeps_the_app_alive_after_the_launcher_exits(self):
        write("x.service", SIMPLE_SERVICE.replace("/usr/bin/true", "/usr/bin/gio launch /usr/share/applications/conky.desktop"))
        write("x.timer", SIMPLE_TIMER)
        m = rv.load_task("x.timer"); self.assertEqual((m["kind"], m["app"]), ("app", "conky.desktop"))
        t = {k: m[k] for k in ("unit", "name", "kind", "trigger", "catchup", "enabled", "adv", "service")}
        t.update(app=m["app"], old_name=m["name"], keep_exec=True)
        svc, _ = rv.unit_texts(t, rv.read_text(f"{rv.UNITS}/x.service"), rv.read_text(f"{rv.UNITS}/x.timer"))
        self.assertEqual(svc.count("KillMode=process"), 1)
        self.assertIn("ExecStart=/usr/bin/gio launch /usr/share/applications/conky.desktop", svc)
        again, _ = rv.unit_texts(t, svc, "")
        self.assertEqual(again.count("KillMode=process"), 1)       # saving twice doesn't duplicate it

    def test_command_task_has_no_kill_mode(self):
        svc, _ = rv.unit_texts(task(command="true"))
        self.assertNotIn("KillMode", svc)


class MergeUnit(unittest.TestCase):
    def test_new_file_layout(self):
        out = rv.merge_unit("", {"Unit": ({"Description"}, ["Description=x"], lambda k, v: False),
                                 "Service": (set(), ["ExecStart=/bin/true"], lambda k, v: False)})
        self.assertEqual(out, "[Unit]\nDescription=x\n\n[Service]\nExecStart=/bin/true\n")

    def test_empty_spec_changes_nothing(self):
        text = "[Unit]\nA=1\n\n[Service]\nB=2\n"
        self.assertEqual(rv.merge_unit(text, {"Unit": (set(), [], lambda k, v: False)}), text)


class Schedules(unittest.TestCase):
    def parse(self, **kv):
        return rv.parse_schedule({k: v if isinstance(v, list) else [v] for k, v in kv.items()})

    def test_daily(self):
        tr, catchup, delay, wake = self.parse(OnCalendar="*-*-* 07:10:00", Persistent="true")
        self.assertEqual((tr["type"], tr["hour"], tr["minute"], catchup, delay), ("daily", 7, 10, True, 0))

    def test_weekly_and_monthly(self):
        self.assertEqual(self.parse(OnCalendar="Mon,Wed *-*-* 09:00:00")[0]["days"], ["Mon", "Wed"])
        self.assertEqual(self.parse(OnCalendar="*-*-15 09:00:00")[0]["dom"], 15)

    def test_monthly_day_29_is_custom(self):
        self.assertEqual(self.parse(OnCalendar="*-*-29 09:00:00")[0]["type"], "custom")

    def test_two_calendar_lines_become_one_custom_expression(self):
        tr = self.parse(OnCalendar=["*-*-* 07:10:00", "Mon *-*-* 18:00:00"])[0]
        self.assertEqual((tr["type"], tr["expr"]), ("custom", "*-*-* 07:10:00 | Mon *-*-* 18:00:00"))

    def test_interval_and_login(self):
        tr = self.parse(OnStartupSec="30min", OnUnitActiveSec="30min")[0]
        self.assertEqual((tr["type"], tr["every"], tr["unit"]), ("interval", 30, "min"))
        self.assertEqual(self.parse(OnStartupSec="10s")[0]["type"], "login")

    def test_unsupported_keys_return_none(self):
        self.assertIsNone(self.parse(OnActiveSec="5min"))
        self.assertIsNone(self.parse(OnCalendar="daily", RandomizedDelaySec="soon"))

    def test_timer_lines_roundtrip(self):
        for tr in (WEEKLY, {**rv.DEFAULT_TR, "type": "interval", "every": 2, "unit": "h"}, {**rv.DEFAULT_TR, "type": "login"}):
            lines = rv.timer_lines(tr, True, 30)
            kv = {}
            for l in lines: k, v = l.split("=", 1); kv.setdefault(k, []).append(v)
            back, catchup, delay, wake = rv.parse_schedule(kv)
            self.assertEqual(back["type"], tr["type"]); self.assertEqual(delay, 30)


class Delete(Base):
    def delete(self, name):
        return rv.remove_units(rv.delete_plan(name))

    def test_timer_takes_its_own_service_along(self):
        rv.apply_task(task(command="true"))
        self.assertEqual(rv.delete_plan("backup.timer"), ["backup.timer", "backup.service"])
        snap = self.delete("backup.timer")
        self.assertEqual(os.listdir(rv.UNITS), [])
        self.assertIn(("disable", "--now", "backup.timer"), CALLS)
        rv.restore_units(snap)
        self.assertEqual(sorted(os.listdir(rv.UNITS)), ["backup.service", "backup.timer"])

    def test_locked_timer_can_be_deleted_too(self):
        write("x.service", SIMPLE_SERVICE + "ExecStart=/usr/bin/false\n"); write("x.timer", SIMPLE_TIMER)
        self.assertFalse(rv.load_task("x.timer")["full"])
        self.assertEqual(rv.delete_plan("x.timer"), ["x.timer", "x.service"])

    def test_shared_service_is_kept(self):
        write("a.service", SIMPLE_SERVICE); write("a.timer", SIMPLE_TIMER)
        write("b.timer", SIMPLE_TIMER.replace("[Timer]\n", "[Timer]\nUnit=a.service\n"))
        self.assertEqual(rv.delete_plan("a.timer"), ["a.timer"])        # b.timer still triggers a.service
        self.assertEqual(rv.delete_plan("b.timer"), ["b.timer"])        # a.service isn't b's own
        self.delete("b.timer")
        self.assertEqual(rv.delete_plan("a.timer"), ["a.timer", "a.service"])

    def test_timer_for_a_system_service_only_removes_the_timer(self):
        write("x.timer", SIMPLE_TIMER.replace("[Timer]\n", "[Timer]\nUnit=other.service\n"))
        self.assertEqual(rv.delete_plan("x.timer"), ["x.timer"])

    def test_unscheduled_service_is_deleted_alone(self):
        write("s.service", SIMPLE_SERVICE); write("t.timer", SIMPLE_TIMER)
        self.assertEqual(rv.delete_plan("s.service"), ["s.service"])
        self.delete("s.service")
        self.assertEqual(os.listdir(rv.UNITS), ["t.timer"])

    def test_symlink_is_removed_as_a_link_and_restored_as_one(self):
        real = os.path.join(TMP, "dotfiles"); os.makedirs(real, exist_ok=True)
        with open(f"{real}/s.service", "w") as f: f.write(SIMPLE_SERVICE)
        os.makedirs(rv.UNITS, exist_ok=True); os.symlink(f"{real}/s.service", f"{rv.UNITS}/s.service")
        snap = self.delete("s.service")
        self.assertFalse(os.path.lexists(f"{rv.UNITS}/s.service"))
        self.assertTrue(os.path.exists(f"{real}/s.service"))              # the target is untouched
        rv.restore_units(snap)
        self.assertTrue(os.path.islink(f"{rv.UNITS}/s.service"))
        self.assertEqual(os.readlink(f"{rv.UNITS}/s.service"), f"{real}/s.service")

    def test_undo_re_enables_only_timers_that_were_active(self):
        real = rv.unit_status
        try:
            for active in (True, False):
                rv.apply_task(task(command="true"))
                rv.unit_status = lambda unit, a=active: ("", a)
                snap = self.delete("backup.timer")
                CALLS.clear(); rv.restore_units(snap)
                self.assertEqual(("enable", "--now", "backup.timer") in CALLS, active)
                self.delete("backup.timer")
        finally:
            rv.unit_status = real

    def test_backups_and_override_folders_are_never_touched(self):
        write("x.service", SIMPLE_SERVICE); write("x.timer", SIMPLE_TIMER)
        write("x.timer.reveille-bak", SIMPLE_TIMER); os.makedirs(f"{rv.UNITS}/x.service.d")
        self.delete("x.timer")
        self.assertEqual(sorted(os.listdir(rv.UNITS)), ["x.service.d", "x.timer.reveille-bak"])

    def test_restore_does_not_overwrite_a_file_created_meanwhile(self):
        write("x.timer", SIMPLE_TIMER)
        snap = self.delete("x.timer")
        write("x.timer", "[Timer]\nOnCalendar=hourly\n")
        rv.restore_units(snap)
        self.assertIn("hourly", rv.read_text(f"{rv.UNITS}/x.timer"))

    def test_nothing_to_delete(self):
        self.assertEqual(rv.delete_plan("missing.timer"), [])


class Naming(Base):
    def test_unique_base_avoids_existing_files(self):
        self.assertEqual(rv.unique_base("Backup Photos!"), "backup-photos")
        write("backup-photos.timer", SIMPLE_TIMER)
        self.assertEqual(rv.unique_base("Backup Photos!"), "backup-photos-2")
        self.assertEqual(rv.unique_base("???"), "task")

    def test_unscheduled_services_exclude_triggered_ones(self):
        write("a.service", SIMPLE_SERVICE); write("b.service", SIMPLE_SERVICE); write("a.timer", SIMPLE_TIMER)
        self.assertEqual(rv.unscheduled_services(rv.user_timers()), ["b.service"])


class Fixes(Editable):
    """Regressions found in review."""
    def test_graphical_session_dependency_survives_a_save(self):
        svc = SIMPLE_SERVICE.replace("[Unit]\n", "[Unit]\nAfter=graphical-session.target\n")
        m = self.load(svc)
        out, _ = self.save(m, adv={**m["adv"], "online": True})
        self.assertIn("After=graphical-session.target", out)
        self.assertIn(f"ExecStartPre={rv.WAIT_NET}", out)
        self.assertNotIn("network-online.target", out)               # a user session has no such target

    def test_dollar_is_not_doubled_in_environment(self):
        rv.apply_task(task(adv={"env": "A=p$q B=100%"}))
        svc = read(f"{rv.UNITS}/backup.service")
        self.assertIn("A=p$q", svc); self.assertNotIn("$$q", svc)
        self.assertIn("B=100%%", svc)
        self.assertEqual(rv.load_task("backup.timer")["adv"]["env"], "'A=p$q' B=100%")

    def test_time_spans(self):
        for text, secs in (("90", 90), ("30s", 30), ("5min", 300), ("1h", 3600), ("1h 30min", 5400), ("2d", 172800)):
            self.assertEqual(rv.parse_span(text), secs, text)
        for bad in ("", "soon", "5 parsecs", "min"): self.assertIsNone(rv.parse_span(bad), bad)

    def test_randomized_delay_in_minutes_is_editable(self):
        tim = SIMPLE_TIMER.replace("[Install]", "RandomizedDelaySec=5min\n\n[Install]")
        m = self.load(SIMPLE_SERVICE, tim)
        self.assertTrue(m["full"]); self.assertEqual(m["adv"]["delay"], 300)

    def test_schedule_only_rewrite_handles_continuation_lines(self):
        tim = "[Timer]\nOnCalendar=Mon \\\n  *-*-* 03:00:00\nAccuracySec=1s\n[Install]\nWantedBy=timers.target\n"
        write("x.timer", tim)
        self.assertIsNone(rv.rewrite_timer("x.timer", {**rv.DEFAULT_TR, "hour": 5}, True, 0))
        out = rv.read_text(f"{rv.UNITS}/x.timer")
        self.assertIn("OnCalendar=*-*-* 05:00:00", out)
        self.assertNotIn("Mon", out); self.assertIn("AccuracySec=1s", out)
        self.assertEqual(rv.read_text(f"{rv.UNITS}/x.timer.reveille-bak"), tim)

    def test_write_error_is_reported_not_raised(self):
        write("x.service", SIMPLE_SERVICE); write("x.timer", SIMPLE_TIMER)
        m = rv.load_task("x.timer")
        os.chmod(rv.UNITS, 0o500)
        try:
            if os.access(rv.UNITS, os.W_OK): self.skipTest("running as root")
            t = {k: m[k] for k in ("unit", "name", "kind", "trigger", "catchup", "enabled", "adv", "service")}
            t.update(command=m["command"], app="", keep_exec=True)
            self.assertIn("Could not write", rv.apply_task(t))
        finally: os.chmod(rv.UNITS, 0o700)

    def test_write_is_atomic_and_follows_symlinks(self):
        os.makedirs(rv.UNITS, exist_ok=True)
        real = os.path.join(TMP, "real.timer")
        with open(real, "w") as f: f.write("old")
        os.symlink(real, f"{rv.UNITS}/l.timer")
        rv.write_atomic(f"{rv.UNITS}/l.timer", "new")
        self.assertTrue(os.path.islink(f"{rv.UNITS}/l.timer")); self.assertEqual(read(real), "new")
        self.assertEqual([n for n in os.listdir(rv.UNITS) if n.startswith(".reveille-")], [])

    def test_failed_delete_is_reported(self):
        write("x.service", SIMPLE_SERVICE)
        os.chmod(rv.UNITS, 0o500)
        try:
            if os.access(rv.UNITS, os.W_OK): self.skipTest("running as root")
            snap = rv.remove_units(["x.service"])
        finally: os.chmod(rv.UNITS, 0o700)
        self.assertEqual(snap["failed"], ["x.service"]); self.assertEqual(snap["items"], [])


class Proc:
    """A stand-in for subprocess.CompletedProcess."""
    def __init__(self, stdout="", stderr="", returncode=0): self.stdout, self.stderr, self.returncode = stdout, stderr, returncode


class Helpers(unittest.TestCase):
    """loginctl and journalctl, with the process runner stubbed."""
    def setUp(self):
        self.calls, self._sh, self.reply = [], rv.sh, Proc()
        def fake(*cmd, **kw): self.calls.append(cmd); return self.reply
        rv.sh = fake

    def tearDown(self): rv.sh = self._sh

    def test_linger_state(self):
        for out, want in (("Linger=yes\n", True), ("Linger=no\n", False), ("", None), ("Name=x\n", None)):
            self.reply = Proc(stdout=out); self.assertIs(rv.linger_state(), want, out)
        self.assertEqual(self.calls[-1][:2], ("loginctl", "show-user"))
        self.reply = Proc(stderr="no such user", returncode=1); self.assertIsNone(rv.linger_state())
        rv.sh = lambda *a, **k: None; self.assertIsNone(rv.linger_state())       # loginctl missing

    def test_set_linger(self):
        self.assertIsNone(rv.set_linger(True)); self.assertEqual(self.calls[-1][:2], ("loginctl", "enable-linger"))
        self.assertIsNone(rv.set_linger(False)); self.assertEqual(self.calls[-1][:2], ("loginctl", "disable-linger"))
        self.reply = Proc(stderr="Access denied\n", returncode=1); self.assertEqual(rv.set_linger(True), "Access denied")
        rv.sh = lambda *a, **k: None; self.assertEqual(rv.set_linger(True), "loginctl is not available")

    def test_read_log_returns_the_journal_text(self):
        self.reply = Proc(stdout="2026-11-09T03:00:01-0300 host x[1]: hello\n")
        self.assertEqual(rv.read_log("x.service"), ("2026-11-09T03:00:01-0300 host x[1]: hello", None))
        cmd = self.calls[-1]
        self.assertEqual(cmd[:2], ("journalctl", "--user")); self.assertIn("--unit=x.service", cmd)
        self.assertEqual(cmd[cmd.index("-n") + 1], "200")

    def test_read_log_is_safe_for_odd_unit_names(self):
        rv.read_log("-n.service")
        self.assertIn("--unit=-n.service", self.calls[-1])                      # never a loose option

    def test_empty_log_explains_itself(self):
        for out in ("", "  \n", "-- No entries --\n"):
            self.reply = Proc(stdout=out); text, err = rv.read_log("x.service")
            self.assertIsNone(err); self.assertIn("journalctl --user -u x.service", text)

    def test_log_errors_are_returned_not_raised(self):
        self.reply = Proc(stderr="Failed to open journal", returncode=1)
        self.assertEqual(rv.read_log("x.service"), ("", "Failed to open journal"))
        rv.sh = lambda *a, **k: None
        self.assertEqual(rv.read_log("x.service")[0], "")


class Gather(Base):
    """The window's data comes from one batched systemctl call per kind of unit."""
    SHOW_TIMERS = ("Id=a.timer\nActiveState=active\nUnitFileState=enabled\nNextElapseUSecRealtime=Tue 2026-11-10 03:00:00 -03\n\n"
                   "Id=b.timer\nActiveState=inactive\nUnitFileState=disabled\nNextElapseUSecRealtime=\n")
    SHOW_SERVICES = ("Id=a.service\nActiveState=inactive\nResult=success\nExecMainStatus=0\nExecMainExitTimestamp=Mon 2026-11-09 03:00:01 -03\n\n"
                     "Id=b.service\nActiveState=activating\nResult=exit-code\nExecMainStatus=3\nExecMainExitTimestamp=Mon 2026-11-09 04:00:00 -03\n")

    def setUp(self):
        super().setUp()
        self.shows, self.timer_out = [], self.SHOW_TIMERS
        def ctl(*a):
            if a[0] == "show":
                self.shows.append(a)
                out = self.timer_out if a[1].endswith(".timer") else self.SHOW_SERVICES
                return type("R", (), {"returncode": 0, "stderr": "", "stdout": out})()
            return fake_ctl(*a)
        self._old, rv.ctl = rv.ctl, ctl
        self._sh, rv.sh = rv.sh, lambda *a, **k: Proc(stdout="Linger=no\n")

    def tearDown(self): rv.ctl, rv.sh = self._old, self._sh

    def test_show_many_splits_blocks_by_unit(self):
        r = rv.show_many(["a.timer", "b.timer"], "ActiveState")
        self.assertEqual(r["a.timer"]["ActiveState"], "active"); self.assertEqual(r["b.timer"]["ActiveState"], "inactive")
        self.assertEqual(rv.show_many([], "ActiveState"), {})

    def test_gather_uses_two_show_calls_for_any_number_of_tasks(self):
        for n in "ab": write(f"{n}.service", SIMPLE_SERVICE); write(f"{n}.timer", SIMPLE_TIMER)
        write("c.service", SIMPLE_SERVICE)
        d = rv.gather()
        self.assertEqual(len(self.shows), 2)
        a, b = d["tasks"]
        self.assertEqual((a["timer"], a["enabled"], a["next"]), ("a.timer", True, "Tue 2026-11-10 03:00:00 -03"))
        self.assertEqual((a["fstate"], a["running"], b["fstate"], b["running"]), ("enabled", False, "disabled", True))
        self.assertTrue(a["next_text"]); self.assertTrue(a["last_text"])
        self.assertEqual(a["last"], {"time": "Mon 2026-11-09 03:00:01 -03", "rc": 0})
        self.assertEqual((b["enabled"], b["next"], b["last"]["rc"]), (False, "", 3))
        self.assertEqual(d["free"], ["c.service"])
        self.assertIs(d["linger"], False)

    def test_interval_timer_gets_a_next_time_from_its_monotonic_clock(self):
        write("c.service", SIMPLE_SERVICE); write("c.timer", SIMPLE_TIMER)
        self.timer_out = ("Id=c.timer\nActiveState=active\nUnitFileState=enabled\nNextElapseUSecRealtime=\n"
                          f"NextElapseUSecMonotonic={time.monotonic() + 300:.3f}s\n")
        (c,) = rv.gather()["tasks"]
        self.assertEqual(c["next_text"], "in 5 min")


class Times(unittest.TestCase):
    NOW = time.mktime((2026, 11, 9, 12, 0, 0, 0, 0, -1))

    def at(self, d, h, m=0): return time.mktime((2026, 11, d, h, m, 0, 0, 0, -1))

    def test_relative_near(self):
        n = self.NOW
        for delta, want in ((30, "in less than a minute"), (-30, "just now"), (720, "in 12 min"), (-300, "5 min ago"),
                            (2 * 3600 + 300, "in 2 h 5 min"), (3 * 3600, "in 3 h"), (-3 * 3600, "3 h ago")):
            self.assertEqual(rv.relative(n + delta, n), want, delta)

    def test_relative_days(self):
        n = self.NOW
        self.assertEqual(rv.relative(self.at(9, 19), n), "today 19:00")
        self.assertEqual(rv.relative(self.at(10, 3), n), "tomorrow 03:00")
        self.assertEqual(rv.relative(self.at(8, 3), n), "yesterday 03:00")
        self.assertEqual(rv.relative(self.at(6, 3), n), "3 days ago")
        far = self.at(20, 3)
        self.assertEqual(rv.relative(far, n), time.strftime("%a %d %b %H:%M", time.localtime(far)))

    def test_parse_ts(self):
        self.assertEqual(rv.parse_ts("Tue 2026-11-10 03:00:00 -03"), self.at(10, 3))
        self.assertEqual(rv.parse_ts("Tue 2026-11-10 03:00:00.123456 UTC"), self.at(10, 3))
        for bad in ("", "n/a", None): self.assertIsNone(rv.parse_ts(bad))

    def test_fractional_spans(self):
        self.assertEqual(rv.parse_span_f("1h 2min 3.5s"), 3723.5); self.assertEqual(rv.parse_span_f("250ms"), 0.25)
        self.assertEqual(rv.parse_span_f("0"), 0.0)
        for bad in ("", "infinity", "soon"): self.assertIsNone(rv.parse_span_f(bad), bad)

    def test_next_run_epoch(self):
        cal = {"NextElapseUSecRealtime": "Tue 2026-11-10 03:00:00 -03", "NextElapseUSecMonotonic": "1h"}
        self.assertEqual(rv.next_run_epoch(cal, 1000, 500), self.at(10, 3))               # wall-clock time wins
        self.assertEqual(rv.next_run_epoch({"NextElapseUSecMonotonic": "1h"}, 1000, 500), 1000 + 3600 - 500)
        for kv in ({}, {"NextElapseUSecMonotonic": "0"}, {"NextElapseUSecMonotonic": "infinity"}):
            self.assertIsNone(rv.next_run_epoch(kv, 1000, 500), kv)


class RowText(unittest.TestCase):
    def m(self, **kw):
        m = {"trigger": {**rv.DEFAULT_TR}, "enabled": True, "fstate": "enabled", "next": "Tue 2026-11-10 03:00:00 -03",
             "next_text": "in 5 min", "last": None, "last_text": "", "running": False}
        m.update(kw); return m

    def test_active_and_enabled(self):
        sub, tip = rv.task_texts(self.m())
        self.assertEqual(sub, "Every day at 03:00\nNext: in 5 min"); self.assertEqual(tip, "Next: Tue 2026-11-10 03:00:00 -03")

    def test_active_but_not_enabled_says_so(self):
        for st in ("disabled", "static", "transient"):
            self.assertIn("Not enabled", rv.task_texts(self.m(fstate=st))[0], st)
        self.assertNotIn("Not enabled", rv.task_texts(self.m(fstate=""))[0])             # unknown: don't guess

    def test_inactive_is_stopped_or_disabled(self):
        self.assertIn("Stopped, starts again at next login", rv.task_texts(self.m(enabled=False))[0])
        self.assertIn("Disabled", rv.task_texts(self.m(enabled=False, fstate="disabled"))[0])

    def test_running_and_failed(self):
        last = {"time": "Mon 2026-11-09 04:00:00 -03", "rc": 3}
        sub, tip = rv.task_texts(self.m(running=True, last=last, last_text="5 min ago"))
        self.assertTrue(sub.endswith("Running now · Last: 5 min ago failed (3)"))
        self.assertIn("Last: Mon 2026-11-09 04:00:00 -03", tip)

    def test_unknown_next(self):
        self.assertIn("Next: when triggered", rv.task_texts(self.m(next_text="", next=""))[0])


class SetTimer(unittest.TestCase):
    def setUp(self):
        self._ctl, self.calls = rv.ctl, []

    def tearDown(self): rv.ctl = self._ctl

    def machine(self, enable_ok=True, enable_activates=True, start_ok=True):
        state = {"active": False}
        def ctl(*a):
            self.calls.append(a[0])
            if a[0] == "show": return Proc(stdout=f"ActiveState={'active' if state['active'] else 'inactive'}\n")
            if a[0] in ("enable", "disable"):
                if not enable_ok: return Proc(stderr="no installation config", returncode=1)
                if enable_activates: state["active"] = a[0] == "enable"
                return Proc()
            if not start_ok: return Proc(stderr="boom", returncode=1)
            state["active"] = a[0] == "start"; return Proc()
        rv.ctl = ctl; return state

    def test_normal_on_and_off(self):
        st = self.machine()
        self.assertIsNone(rv.set_timer("x.timer", True)); self.assertTrue(st["active"])
        self.assertIsNone(rv.set_timer("x.timer", False)); self.assertFalse(st["active"])
        self.assertNotIn("start", self.calls); self.assertNotIn("stop", self.calls)

    def test_timer_without_install_section_falls_back_to_start_and_stop(self):
        st = self.machine(enable_ok=False)
        self.assertIsNone(rv.set_timer("x.timer", True)); self.assertTrue(st["active"])
        self.assertIsNone(rv.set_timer("x.timer", False)); self.assertFalse(st["active"])

    def test_enable_that_does_not_start_is_noticed(self):
        st = self.machine(enable_activates=False)
        self.assertIsNone(rv.set_timer("x.timer", True)); self.assertTrue(st["active"])

    def test_failure_is_reported(self):
        self.machine(enable_ok=False, start_ok=False)
        self.assertEqual(rv.set_timer("x.timer", True), "boom")


class PickList(unittest.TestCase):
    def test_listed_value_is_selected_in_place(self):
        self.assertEqual(rv.pick_list(["a", "b", "c"], "b"), (["a", "b", "c"], 1))

    def test_missing_value_is_kept_not_replaced_by_the_first_item(self):
        # an uninstalled app must not turn into the first app on save
        items, i = rv.pick_list(["a.desktop", "b.desktop"], "gone.desktop")
        self.assertEqual((items[i], len(items)), ("gone.desktop", 3))

    def test_no_current_value_selects_first(self):
        self.assertEqual(rv.pick_list(["a", "b"], None), (["a", "b"], 0))
        self.assertEqual(rv.pick_list([], None), ([], 0))

    def test_input_list_is_not_modified(self):
        src = ["a"]; rv.pick_list(src, "zzz"); self.assertEqual(src, ["a"])


class BadCalendar(unittest.TestCase):
    def setUp(self): self._sh = rv.sh
    def tearDown(self): rv.sh = self._sh

    def test_empty_is_bad(self):
        self.assertTrue(rv.bad_calendar("")); self.assertTrue(rv.bad_calendar(" | "))

    def test_every_part_is_checked(self):
        seen = []
        def fake(*a, **k):
            seen.append(a[2]); return Proc(returncode=1 if a[2] == "nonsense" else 0)
        rv.sh = fake
        self.assertFalse(rv.bad_calendar("Mon 09:00 | Fri 10:00")); self.assertEqual(seen, ["Mon 09:00", "Fri 10:00"])
        self.assertTrue(rv.bad_calendar("Mon 09:00 | nonsense"))

    def test_missing_or_slow_analyzer_does_not_crash_or_reject(self):
        rv.sh = lambda *a, **k: None
        self.assertFalse(rv.bad_calendar("Mon 09:00"))


class StartService(Base):
    def test_success_and_failure(self):
        self.assertIsNone(rv.start_service("x.service"))
        self.assertIn(("start", "--no-block", "x.service"), CALLS)
        old = rv.ctl
        rv.ctl = lambda *a: Proc(stderr="Unit x.service not found.\n", returncode=5)
        try: self.assertEqual(rv.start_service("x.service"), "Unit x.service not found.")
        finally: rv.ctl = old

    def test_start_now_still_works_with_a_task(self):
        self.assertIsNone(rv.start_now({"service": "y.service"})); self.assertIn(("start", "--no-block", "y.service"), CALLS)


class FindRunnable(unittest.TestCase):
    DATA = {"tasks": [{"unit": "nightly", "timer": "nightly.timer", "name": "Nightly Backup", "service": "nightly.service"}],
            "free": ["orphan.service"]}

    def test_matches_unit_timer_name_and_service_case_insensitively(self):
        for n in ("nightly", "NIGHTLY.timer", "nightly backup", "nightly.service"):
            self.assertEqual(rv.find_runnable(n, self.DATA), ("nightly.service", None))

    def test_services_without_a_timer(self):
        self.assertEqual(rv.find_runnable("orphan", self.DATA), ("orphan.service", None))
        self.assertEqual(rv.find_runnable("orphan.service", self.DATA), ("orphan.service", None))

    def test_unknown_name_gives_a_hint(self):
        svc, err = rv.find_runnable("nope", self.DATA)
        self.assertIsNone(svc); self.assertIn("reveille list", err)


class CommandLine(Base):
    def setUp(self):
        super().setUp(); self._gather, self._gui = rv.gather, rv.gui
        rv.gui = lambda: "gui opened"

    def tearDown(self): rv.gather, rv.gui = self._gather, self._gui

    def run_main(self, *argv):
        import contextlib, io
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            try: code = rv.main(list(argv))
            except SystemExit as e: code = e.code
        return code, out.getvalue(), err.getvalue()

    def test_version_and_help_do_not_open_the_window(self):
        code, out, _ = self.run_main("--version"); self.assertEqual(code, 0); self.assertIn(rv.VERSION, out)
        code, out, _ = self.run_main("--help"); self.assertEqual(code, 0); self.assertIn("list", out)

    def test_unknown_argument_is_an_error_not_a_window(self):
        for argv in (["--bogus"], ["bogus"], ["run"]):
            code, _, err = self.run_main(*argv); self.assertEqual(code, 2); self.assertIn("usage", err)

    def test_no_arguments_opens_the_window(self):
        import sys, types
        fake = types.SimpleNamespace(require_version=lambda *a: None)
        old = sys.modules.get("gi"); sys.modules["gi"] = fake
        try: self.assertEqual(rv.main([]), "gui opened")
        finally:
            if old is None: del sys.modules["gi"]
            else: sys.modules["gi"] = old

    def test_missing_gtk_gives_a_message_not_a_traceback(self):
        import sys
        old = sys.modules.get("gi"); sys.modules["gi"] = None          # makes "import gi" raise ImportError
        try: code, _, err = self.run_main()
        finally:
            if old is None: del sys.modules["gi"]
            else: sys.modules["gi"] = old
        self.assertEqual(code, 1); self.assertIn("PyGObject", err); self.assertIn("--help", err)

    def fake_data(self):
        m = {"unit": "nightly", "name": "Nightly", "timer": "nightly.timer", "service": "nightly.service"}
        rv.gather = lambda: {"tasks": [m], "free": []}

    def test_enable_and_disable(self):
        self.fake_data(); seen = []; old = rv.set_timer
        rv.set_timer = lambda t, on: seen.append((t, on)) or None
        try:
            self.assertEqual(self.run_main("enable", "Nightly")[:2], (0, "Enabled nightly.timer\n"))
            self.assertEqual(self.run_main("disable", "nightly")[:2], (0, "Disabled nightly.timer\n"))
            code, _, err = self.run_main("enable", "nope")
        finally: rv.set_timer = old
        self.assertEqual(seen, [("nightly.timer", True), ("nightly.timer", False)])
        self.assertEqual(code, 1); self.assertIn("No task named", err)

    def test_enable_reports_systemd_error(self):
        self.fake_data(); old = rv.set_timer; rv.set_timer = lambda t, on: "refused"
        try: code, _, err = self.run_main("enable", "nightly")
        finally: rv.set_timer = old
        self.assertEqual((code, err), (1, "refused\n"))

    def test_logs(self):
        self.fake_data(); got = []; old = rv.read_log
        rv.read_log = lambda svc, n=200: got.append((svc, n)) or ("line one", None)
        try:
            code, out, _ = self.run_main("logs", "nightly", "-n", "5")
            self.run_main("logs", "nightly")
        finally: rv.read_log = old
        self.assertEqual((code, out), (0, "line one\n"))
        self.assertEqual(got, [("nightly.service", 5), ("nightly.service", 200)])
        self.assertEqual(self.run_main("logs", "nope")[0], 1)

    def new(self, *argv):
        self._bad = rv.bad_calendar; rv.bad_calendar = lambda e: False          # no systemd-analyze needed
        try: return self.run_main("new", "Nightly", "--command", "/bin/true", *argv)
        finally: rv.bad_calendar = self._bad

    def test_new_task_schedules(self):
        cases = [(["--at", "09:30"], "OnCalendar=*-*-* 09:30:00"),
                 (["--at", "08:00,12:30"], "OnCalendar=*-*-* 12:30:00"),
                 (["--at", "07:00", "--days", "Mon..Fri"], "OnCalendar=Mon,Tue,Wed,Thu,Fri *-*-* 07:00:00"),
                 (["--every", "15min"], "OnUnitActiveSec=15min"),
                 (["--calendar", "Sun 04:00"], "OnCalendar=Sun *-*-* 04:00:00"),
                 (["--login"], "OnStartupSec=10s")]
        for argv, line in cases:
            shutil.rmtree(f"{TMP}/systemd", ignore_errors=True)
            code, out, err = self.new(*argv)
            self.assertEqual((code, err), (0, ""), argv); self.assertIn("Created nightly.timer", out)
            self.assertIn(line, read(f"{rv.UNITS}/nightly.timer"), argv)
            self.assertIn("ExecStart=/bin/true", read(f"{rv.UNITS}/nightly.service"))
            self.assertIn(("enable", "--now", "nightly.timer"), CALLS)

    def test_new_task_dry_run_writes_nothing(self):
        code, out, _ = self.new("--at", "09:30", "--dry-run")
        self.assertEqual(code, 0)
        for text in ("nightly.service", "ExecStart=/bin/true", "nightly.timer", "OnCalendar=*-*-* 09:30:00"): self.assertIn(text, out)
        self.assertFalse(os.path.exists(f"{rv.UNITS}/nightly.timer")); self.assertFalse([c for c in CALLS if c[0] in ("enable", "disable", "daemon-reload", "start", "stop")])
        code, _, err = self.run_main("new", "X", "--command", "no-such-cmd-xyz", "--at", "09:00", "--dry-run")
        self.assertEqual(code, 1); self.assertIn("not found", err)

    def test_new_command_flag(self):
        code, out, _ = self.run_main("new", "Alarm", "--command", "true", "--at", "06:30", "--wake", "--dry-run")
        self.assertEqual(code, 0); self.assertIn("WakeSystem=true", out)
        code, out, _ = self.run_main("new", "Alarm", "--command", "true", "--at", "06:30", "--dry-run")
        self.assertNotIn("WakeSystem", out)

    def test_new_notify_flag(self):
        code, out, _ = self.new("--at", "09:00", "--dry-run", "--notify")
        self.assertEqual(code, 0); self.assertIn(f"OnFailure={rv.NOTIFY_UNIT}", out)
        code, out, _ = self.new("--at", "09:00", "--dry-run")
        self.assertEqual(code, 0); self.assertNotIn("OnFailure", out)
        self.assertFalse(os.path.exists(f"{rv.UNITS}/reveille-notify@.service"))        # a dry run writes nothing
        which = shutil.which
        try:
            shutil.which = lambda n, **k: "/usr/bin/notify-send" if n == "notify-send" else which(n, **k)
            code, out, err = self.new("--at", "09:00", "--notify")
            self.assertEqual((code, err), (0, ""))
            self.assertIn(f"OnFailure={rv.NOTIFY_UNIT}", read(f"{rv.UNITS}/nightly.service"))
            self.assertIn("notify-send", read(f"{rv.UNITS}/reveille-notify@.service"))
            shutil.rmtree(f"{TMP}/systemd", ignore_errors=True)
            shutil.which = lambda n, **k: None if n == "notify-send" else which(n, **k)
            code, _, err = self.new("--at", "09:00", "--notify")
            self.assertEqual(code, 1); self.assertIn("notify-send", err)
            self.assertFalse(os.path.exists(f"{rv.UNITS}/nightly.service"))             # nothing was saved
        finally: shutil.which = which

    def test_new_task_disabled_and_errors(self):
        code, out, _ = self.new("--at", "09:00", "--disabled")
        self.assertEqual(code, 0); self.assertIn("switched off", out); self.assertIn(("disable", "--now", "nightly.timer"), CALLS)
        for argv in (["--at", "25:00"], ["--every", "1.5s"], ["--at", "08:00,09:00", "--days", "Mon"], ["--at", "08:00", "--days", "Funday"]):
            code, _, err = self.new(*argv); self.assertEqual(code, 1, argv); self.assertTrue(err, argv)
        self.assertEqual(self.new()[0], 2)                                   # a schedule option is required
        self.assertEqual(self.run_main("new", "X", "--at", "09:00")[0], 2)    # so is --command
        code, _, err = self.run_main("new", "X", "--command", "no-such-cmd-xyz", "--at", "09:00")
        self.assertEqual(code, 1); self.assertIn("not found", err)

    def test_list_json(self):
        import json
        rv.gather = lambda: {"tasks": [], "free": []}
        self.assertEqual(json.loads(self.run_main("list", "--json")[1]), [])
        m = {"unit": "nightly", "name": "Nightly", "trigger": {**rv.DEFAULT_TR}, "enabled": True, "next": "Sun 03:00",
             "last": {"time": "Sat 03:00", "rc": 1}, "running": False}
        rv.gather = lambda: {"tasks": [m], "free": []}
        code, out, _ = self.run_main("list", "--json")
        row = json.loads(out)[0]
        self.assertEqual(code, 0)
        self.assertEqual((row["unit"], row["schedule"], row["last"]["rc"], row["retrying"]), ("nightly", "Every day at 03:00", 1, False))
        self.assertIs(row["wake"], False)
        rv.gather = lambda: {"tasks": [{**m, "adv": {"wake": True}}], "free": []}
        self.assertIs(json.loads(self.run_main("list", "--json")[1])[0]["wake"], True)

    def test_list_prints_tasks_or_says_there_are_none(self):
        rv.gather = lambda: {"tasks": [], "free": []}
        self.assertEqual(self.run_main("list")[:2], (0, "No tasks\n"))
        m = {"unit": "nightly", "name": "Nightly", "trigger": {**rv.DEFAULT_TR}, "enabled": True, "fstate": "enabled",
             "next_text": "tomorrow 03:00", "next": "", "last": None, "last_text": "", "running": False,
             "timer": "nightly.timer", "service": "nightly.service"}
        rv.gather = lambda: {"tasks": [m], "free": []}
        code, out, _ = self.run_main("list")
        self.assertEqual(code, 0); self.assertIn("nightly: Nightly", out); self.assertIn("tomorrow 03:00", out)

    def test_run_starts_the_service_and_reports_unknown_names(self):
        m = {"unit": "nightly", "name": "Nightly", "timer": "nightly.timer", "service": "nightly.service"}
        rv.gather = lambda: {"tasks": [m], "free": []}
        code, out, _ = self.run_main("run", "nightly")
        self.assertEqual(code, 0); self.assertIn("Started nightly.service", out); self.assertIn(("start", "--no-block", "nightly.service"), CALLS)
        code, _, err = self.run_main("run", "nope"); self.assertEqual(code, 1); self.assertIn("No task or service", err)

    def test_run_reports_a_failed_start(self):
        rv.gather = lambda: {"tasks": [], "free": ["x.service"]}
        old = rv.ctl; rv.ctl = lambda *a: Proc(stderr="denied", returncode=1)
        try: code, _, err = self.run_main("run", "x")
        finally: rv.ctl = old
        self.assertEqual(code, 1); self.assertIn("denied", err)


def adv(**kw):
    return {"cwd": "", "env": "", "timeout": 0, "ac": False, "online": False, "delay": 0, **kw}


class Paths(Base):
    """~ is expanded and relative paths are refused, because systemd would ignore or reject them."""

    def units(self, **kw):
        return rv.unit_texts(task(adv=adv(**kw)))[0]

    def test_tilde_expanded_in_cwd_and_command(self):
        home = os.path.expanduser("~")
        svc = self.units(cwd="~/proj")
        self.assertIn(f"WorkingDirectory={home}/proj", svc)
        self.assertIn(f"ExecStart=/bin/echo {home}/a", rv.unit_texts(task(command="/bin/echo ~/a"))[0])

    def test_path_condition_expanded_and_negation_kept(self):
        home = os.path.expanduser("~")
        self.assertIn(f"ConditionPathExists=!{home}/skip", self.units(path="!~/skip"))

    def test_relative_paths_refused(self):
        with self.assertRaises(ValueError): self.units(cwd="proj")
        with self.assertRaises(ValueError): self.units(path="relative/file")


class SaveRollback(Base):
    """A save that fails half way leaves the files as they were."""

    def failing_timer_write(self):
        real = rv.write_atomic
        def w(path, text):
            if path.endswith(".timer"): raise OSError(28, "No space left on device")
            real(path, text)
        return real, w

    def test_new_task_leaves_no_files(self):
        t = task(); real, rv.write_atomic = self.failing_timer_write()
        try: err = rv.apply_task(t)
        finally: rv.write_atomic = real
        self.assertIn("Could not write", err)
        self.assertFalse(os.path.exists(f"{rv.UNITS}/{t['unit']}.service"))

    def test_edit_restores_old_service(self):
        t = task(); self.assertIsNone(rv.apply_task(t))
        path = f"{rv.UNITS}/{t['unit']}.service"; before = read(path)
        real, rv.write_atomic = self.failing_timer_write()
        try: err = rv.apply_task(task(unit=t["unit"], command="/bin/true"))
        finally: rv.write_atomic = real
        self.assertIn("Could not write", err)
        self.assertEqual(read(path), before)


class DeleteStops(Base):
    def test_deleting_a_task_stops_its_service(self):
        t = task(); self.assertIsNone(rv.apply_task(t))
        CALLS.clear()
        rv.remove_units([f"{t['unit']}.timer", f"{t['unit']}.service"])
        self.assertIn(("stop", f"{t['unit']}.service"), CALLS)
        self.assertIn(("reset-failed", f"{t['unit']}.service"), CALLS)
        self.assertLess(CALLS.index(("disable", "--now", f"{t['unit']}.timer")), CALLS.index(("stop", f"{t['unit']}.service")))


class WaitForNetwork(Base):
    def units(self, **kw):
        return rv.unit_texts(task(adv=adv(**kw)))[0]

    def test_written_as_one_escaped_exec_start_pre_and_read_back(self):
        svc = self.units(online=True)
        self.assertIn(f"ExecStartPre={rv.WAIT_NET}", svc)
        self.assertIn("$$(seq 60)", svc)                           # systemd would otherwise expand $(...) itself
        self.assertNotIn("network-online.target", svc)
        write("w.service", svc)
        self.assertTrue(rv.parse_service("w.service")["adv"]["online"])
        self.assertFalse(rv.parse_service("w.service")["adv"]["low"])

    def run_wait(self, tools, extra=None):
        """Run the wait command with a PATH holding only `tools` (plus fakes), so the machine's own nm-online can't interfere."""
        import shlex, subprocess
        d = tempfile.mkdtemp()
        try:
            for name in tools: os.symlink(shutil.which(name), f"{d}/{name}")
            for name, body in (extra or {}).items():
                with open(f"{d}/{name}", "w") as f: f.write(f"#!/bin/sh\n{body}\n")
                os.chmod(f"{d}/{name}", 0o755)
            argv = shlex.split(rv.WAIT_NET.replace("$$", "$"))
            argv[2] = argv[2].replace("seq 60", "seq 1")
            return subprocess.run(argv, env={"PATH": d}, timeout=15).returncode, d
        finally: shutil.rmtree(d)

    def test_uses_nm_online_when_it_is_installed(self):
        log = tempfile.mktemp()
        try:
            code, _ = self.run_wait([], {"nm-online": f'echo "$@" > {log}; exit 1'})     # even a timeout lets the task run
            self.assertEqual(code, 0)
            with open(log) as f: self.assertEqual(f.read().strip(), "-q -t 60")
        finally:
            if os.path.exists(log): os.unlink(log)

    def test_falls_back_to_polling_for_a_route(self):
        code, _ = self.run_wait(["grep", "sleep", "seq"])
        self.assertEqual(code, 0)

    def test_turning_it_off_keeps_the_users_own_exec_start_pre(self):
        old = SIMPLE_SERVICE.replace("ExecStart=", f"ExecStartPre=/bin/true\nExecStartPre={rv.WAIT_NET}\nExecStart=")
        svc = rv.unit_texts(task(adv=adv()), old, SIMPLE_TIMER)[0]
        self.assertIn("ExecStartPre=/bin/true", svc); self.assertNotIn("seq 60", svc)

    def test_older_units_with_the_target_still_show_as_on(self):
        write("o.service", SIMPLE_SERVICE.replace("[Service]", "Wants=network-online.target\nAfter=network-online.target\n\n[Service]"))
        self.assertTrue(rv.parse_service("o.service")["adv"]["online"])


class NotifyOnFailure(Base):
    def setUp(self):
        super().setUp(); self._which = shutil.which
        shutil.which = lambda n, **k: "/usr/bin/notify-send" if n == "notify-send" else self._which(n, **k)

    def tearDown(self): shutil.which = self._which

    def test_choosing_it_creates_the_helper_and_reads_back(self):
        t = task(adv=adv(fail=rv.NOTIFY_UNIT)); self.assertIsNone(rv.apply_task(t))
        helper = read(f"{rv.UNITS}/reveille-notify@.service")
        self.assertIn("ExecStart=/usr/bin/notify-send", helper); self.assertIn("%I", helper)
        self.assertIn(f"OnFailure={rv.NOTIFY_UNIT}", read(f"{rv.UNITS}/{t['unit']}.service"))
        self.assertEqual(rv.load_task(f"{t['unit']}.timer")["adv"]["fail"], rv.NOTIFY_UNIT)

    def test_an_existing_helper_is_not_overwritten(self):
        write("reveille-notify@.service", "[Service]\nExecStart=/bin/true\n")
        self.assertIsNone(rv.apply_task(task(adv=adv(fail=rv.NOTIFY_UNIT))))
        self.assertEqual(read(f"{rv.UNITS}/reveille-notify@.service"), "[Service]\nExecStart=/bin/true\n")

    def test_missing_notify_send_saves_nothing(self):
        shutil.which = lambda n, **k: None if n == "notify-send" else self._which(n, **k)
        t = task(adv=adv(fail=rv.NOTIFY_UNIT))
        with self.assertRaises(ValueError) as cm: rv.apply_task(t)
        self.assertIn("notify-send", str(cm.exception))
        self.assertFalse(os.path.exists(f"{rv.UNITS}/{t['unit']}.service"))

    def test_other_choices_do_not_create_it(self):
        self.assertIsNone(rv.apply_task(task(adv=adv(fail="other.service"))))
        self.assertFalse(os.path.exists(f"{rv.UNITS}/reveille-notify@.service"))

    def test_the_switch_state_is_read_from_the_file(self):
        # the editor shows the switch on exactly when OnFailure= is NOTIFY_UNIT; any other service is the picker's
        write("n.service", SIMPLE_SERVICE.replace("[Service]", f"OnFailure={rv.NOTIFY_UNIT}\n[Service]")); write("n.timer", SIMPLE_TIMER)
        self.assertEqual(rv.load_task("n.timer")["adv"]["fail"], rv.NOTIFY_UNIT)
        write("o.service", SIMPLE_SERVICE.replace("[Service]", "OnFailure=other.service\n[Service]")); write("o.timer", SIMPLE_TIMER)
        self.assertEqual(rv.load_task("o.timer")["adv"]["fail"], "other.service")

    def test_switching_it_on_and_off_keeps_the_other_lines(self):
        svc = SIMPLE_SERVICE.replace("[Service]", "[Service]\n# my note\nExecCondition=/usr/bin/test -d /tmp").replace(
            "ExecStart=/usr/bin/true", "ExecStart=/usr/bin/true  --flag   'a  b'")
        write("k.service", svc); write("k.timer", SIMPLE_TIMER)
        m = rv.load_task("k.timer"); self.assertTrue(m["full"]); self.assertEqual(m["adv"]["fail"], "")
        def save(fail):
            t = {k: m[k] for k in ("unit", "name", "kind", "trigger", "catchup", "enabled", "service")}
            t.update(app=m.get("app"), command=m.get("command"), old_name=m["name"], keep_exec=True, adv={**m["adv"], "fail": fail})
            self.assertIsNone(rv.apply_task(t)); return read(f"{rv.UNITS}/k.service")
        on = save(rv.NOTIFY_UNIT)
        self.assertEqual(on.count(f"OnFailure={rv.NOTIFY_UNIT}"), 1)
        self.assertTrue(os.path.exists(f"{rv.UNITS}/reveille-notify@.service"))
        off = save("")
        self.assertNotIn("OnFailure", off)
        for text in (on, off):                          # ExecStart= with its odd spacing, the comment and ExecCondition= stay
            for line in ("ExecStart=/usr/bin/true  --flag   'a  b'", "# my note", "ExecCondition=/usr/bin/test -d /tmp"):
                self.assertIn(line, text)

    def test_switching_to_a_service_replaces_the_notification(self):
        t = task(adv=adv(fail=rv.NOTIFY_UNIT)); self.assertIsNone(rv.apply_task(t))
        self.assertIsNone(rv.apply_task({**t, "old_name": t["name"], "keep_exec": True, "adv": adv(fail="other.service")}))
        svc = read(f"{rv.UNITS}/{t['unit']}.service")
        self.assertIn("OnFailure=other.service", svc); self.assertNotIn(rv.NOTIFY_UNIT, svc); self.assertEqual(svc.count("OnFailure="), 1)

    def test_the_loop_check_does_not_trip_on_it(self):
        t = task(adv=adv(fail=rv.NOTIFY_UNIT)); self.assertIsNone(rv.apply_task(t))
        self.assertFalse(rv.then_cycle(f"{t['unit']}.service", rv.NOTIFY_UNIT))
        # but a service that fails into this task, which fails into the notification, is still a loop through this task
        write("back.service", SIMPLE_SERVICE.replace("[Service]", f"OnFailure={t['unit']}.service\n[Service]"))
        self.assertTrue(rv.then_cycle(f"{t['unit']}.service", "back.service"))


class FilterTasks(unittest.TestCase):
    def test_every_word_must_match_in_any_order_ignoring_case(self):
        row = ("Nightly Backup", "Every day at 03:00\nNext: tomorrow 03:00\nLast: yesterday 03:00 failed (1)")
        for q in ("", "backup", "BACKUP nightly", "03:00 failed", "  every  "): self.assertTrue(rv.task_matches(q, *row), q)
        for q in ("backups", "backup weekly", "ok"): self.assertFalse(rv.task_matches(q, *row), q)


class UniqueBase(Base):
    def test_given_set_is_not_refetched_and_grows(self):
        taken = set()
        self.assertEqual(rv.unique_base("Job", taken), "job")
        self.assertEqual(rv.unique_base("Job", taken), "job-2")


class Reliability(Base):
    """Retry on failure, low priority, a path condition and "then run", written to and read back from units."""

    def roundtrip(self, **kw):
        t = task(adv=adv(**kw)); self.assertIsNone(rv.apply_task(t))
        return rv.load_task(f"{t['unit']}.timer"), read(f"{rv.UNITS}/{t['unit']}.service")

    def test_retry_window_covers_every_try(self):
        self.assertEqual(rv.retry_window(3, 5), 4 * (5 + 60) * 60 + 60)          # a run is assumed to take an hour
        self.assertEqual(rv.retry_window(2, 10, 20), 3 * (10 + 20) * 60 + 60)    # a timeout bounds a run
        self.assertGreater(rv.retry_window(1, 1), 2 * 60)

    def test_retry_is_written_as_restart_on_failure_with_a_matching_limit(self):
        m, svc = self.roundtrip(retries=3, retry_wait=10, timeout=20)
        for line in ("Restart=on-failure", "RestartSec=10min", "StartLimitBurst=4",
                     f"StartLimitIntervalSec={rv.retry_window(3, 10, 20)}", "TimeoutStartSec=20min"):
            self.assertIn(line, svc)
        self.assertTrue(m["full"]); self.assertEqual((m["adv"]["retries"], m["adv"]["retry_wait"]), (3, 10))

    def test_no_retries_writes_nothing(self):
        m, svc = self.roundtrip(retries=0, retry_wait=7)
        for key in ("Restart", "StartLimit", "Nice", "IOScheduling", "OnSuccess", "ConditionPath"): self.assertNotIn(key, svc)
        self.assertEqual(m["adv"]["retries"], 0)

    def test_turning_retries_off_removes_the_lines(self):
        t = task(adv=adv(retries=2)); rv.apply_task(t)
        rv.apply_task({**t, "old_name": t["name"], "keep_exec": True, "adv": adv(retries=0)})
        svc = read(f"{rv.UNITS}/{t['unit']}.service")
        for key in ("Restart", "StartLimit"): self.assertNotIn(key, svc)

    def test_low_priority_round_trip(self):
        m, svc = self.roundtrip(low=True)
        self.assertIn("Nice=19", svc); self.assertIn("IOSchedulingClass=idle", svc); self.assertTrue(m["adv"]["low"])
        self.assertFalse(self.roundtrip(low=False)[0]["adv"]["low"])

    def test_a_foreign_nice_value_survives_unless_low_priority_is_on(self):
        svc = SIMPLE_SERVICE + "Nice=5\nIOSchedulingClass=best-effort\n"
        write("x.service", svc); write("x.timer", SIMPLE_TIMER)
        m = rv.load_task("x.timer"); self.assertTrue(m["full"]); self.assertFalse(m["adv"]["low"])
        base = {"name": "x", "kind": "command", "command": "/usr/bin/true", "trigger": rv.DEFAULT_TR, "service": "x.service",
                "unit": "x", "old_name": "x", "keep_exec": True}
        out, _ = rv.unit_texts({**base, "adv": adv(low=False)}, svc, SIMPLE_TIMER)
        self.assertIn("Nice=5", out); self.assertIn("IOSchedulingClass=best-effort", out)
        out, _ = rv.unit_texts({**base, "adv": adv(low=True)}, svc, SIMPLE_TIMER)
        self.assertNotIn("Nice=5", out); self.assertEqual(out.count("Nice="), 1); self.assertIn("Nice=19", out)

    def test_path_condition_round_trip_including_inversion_and_percent(self):
        for path in ("/mnt/data", "!/tmp/skip", "/srv/100%"):
            m, svc = self.roundtrip(path=path)
            self.assertEqual(m["adv"]["path"], path)
        self.assertIn("ConditionPathExists=/srv/100%%", svc)            # % is escaped in the file

    def test_exec_condition_round_trip_and_clearing(self):
        m, svc = self.roundtrip(condition="/usr/bin/test -f /tmp/go")
        self.assertIn("ExecCondition=/usr/bin/test -f /tmp/go\n", svc)
        self.assertTrue(m["full"]); self.assertEqual(m["adv"]["condition"], "/usr/bin/test -f /tmp/go")
        self.assertLess(svc.index("ExecCondition="), svc.index("ExecStart="))
        self.assertNotIn("ExecCondition", self.roundtrip(condition="")[1])

    def test_exec_condition_quotes_percent_and_dollar_round_trip(self):
        cond = "/bin/sh -c 'test \"$HOME\" != /x && date +%H | grep -q 0'"
        m, svc = self.roundtrip(condition=cond)
        self.assertIn("$$HOME", svc); self.assertIn("+%%H", svc)             # $ and % are special in unit files
        self.assertEqual(m["adv"]["condition"], cond)

    def test_exec_condition_is_looked_up_in_path_and_refused_when_missing(self):
        m, svc = self.roundtrip(condition="true")
        self.assertRegex(svc, r"ExecCondition=/\S*/true\n")
        with self.assertRaises(ValueError): rv.unit_texts(task(adv=adv(condition="no-such-program-xyz")))

    def test_unchanged_exec_condition_is_kept_exactly_as_written(self):
        svc = SIMPLE_SERVICE + "ExecCondition=/bin/sh -c  \"test -f /a\"\n"   # double quotes, two spaces: not what we'd write
        write("x.service", svc); write("x.timer", SIMPLE_TIMER)
        m = rv.load_task("x.timer"); self.assertTrue(m["full"])
        self.assertEqual(m["adv"]["condition"], '/bin/sh -c  "test -f /a"')
        out, _ = rv.unit_texts({"name": "x", "kind": "command", "command": "/usr/bin/true", "trigger": rv.DEFAULT_TR,
                                "service": "x.service", "unit": "x", "old_name": "x", "keep_exec": True,
                                "adv": adv(condition=m["adv"]["condition"])}, svc, SIMPLE_TIMER)
        self.assertEqual(out, svc)

    def test_exec_condition_replaced_not_duplicated(self):
        svc = SIMPLE_SERVICE + "ExecCondition=/usr/bin/false\n"
        write("x.service", svc); write("x.timer", SIMPLE_TIMER)
        base = {"name": "x", "kind": "command", "command": "/usr/bin/true", "trigger": rv.DEFAULT_TR,
                "service": "x.service", "unit": "x", "old_name": "x", "keep_exec": True}
        out, _ = rv.unit_texts({**base, "adv": adv(condition="/usr/bin/test -d /tmp")}, svc, SIMPLE_TIMER)
        self.assertEqual(out.count("ExecCondition="), 1); self.assertIn("ExecCondition=/usr/bin/test -d /tmp", out)
        out, _ = rv.unit_texts({**base, "adv": adv()}, svc, SIMPLE_TIMER)         # key absent: not ours to touch
        self.assertIn("ExecCondition=/usr/bin/false", out)
        out, _ = rv.unit_texts({**base, "adv": adv(condition="")}, svc, SIMPLE_TIMER)
        self.assertNotIn("ExecCondition", out)

    def test_exec_condition_forms_the_editor_cannot_show_are_kept_as_written(self):
        base = {"name": "x", "kind": "command", "command": "/usr/bin/true", "trigger": rv.DEFAULT_TR,
                "service": "x.service", "unit": "x", "old_name": "x", "keep_exec": True}
        for extra in ("ExecCondition=/usr/bin/true\nExecCondition=/usr/bin/false\n", "ExecCondition=-/usr/bin/true\n"):
            write("x.service", SIMPLE_SERVICE + extra); write("x.timer", SIMPLE_TIMER)
            m = rv.load_task("x.timer"); self.assertTrue(m["full"]); self.assertTrue(m["adv"]["condition_held"])
            held = {k: v for k, v in m["adv"].items() if k not in ("condition", "condition_held")}
            self.assertEqual(rv.unit_texts({**base, "adv": held}, SIMPLE_SERVICE + extra, SIMPLE_TIMER)[0], SIMPLE_SERVICE + extra)

    def test_limited_task_keeps_its_exec_start_for_display(self):
        write("x.service", SIMPLE_SERVICE + "ExecStartPre=/usr/bin/true\nTimeoutStartSec=90s\n"); write("x.timer", SIMPLE_TIMER)
        m = rv.load_task("x.timer"); self.assertFalse(m["full"]); self.assertEqual(len(m["exec"]), 1)

    def test_exec_condition_in_a_drop_in_limits_the_task(self):
        write("x.service", SIMPLE_SERVICE); write("x.timer", SIMPLE_TIMER)
        os.makedirs(f"{rv.UNITS}/x.service.d", exist_ok=True)
        write("x.service.d/o.conf", "[Service]\nExecCondition=/usr/bin/false\n")
        m = rv.load_task("x.timer"); self.assertFalse(m["full"]); self.assertIn("ExecCondition=", m["why"])

    def test_after_command_round_trip_and_clearing(self):
        m, svc = self.roundtrip(after="/usr/bin/touch /tmp/done")
        self.assertIn("ExecStopPost=/usr/bin/touch /tmp/done\n", svc)
        self.assertTrue(m["full"]); self.assertEqual(m["adv"]["after"], "/usr/bin/touch /tmp/done")
        self.assertGreater(svc.index("ExecStopPost="), svc.index("ExecStart="))
        self.assertNotIn("ExecStopPost", self.roundtrip(after="")[1])

    def test_after_command_and_condition_are_independent(self):
        m, svc = self.roundtrip(condition="/usr/bin/true", after="/usr/bin/false")
        self.assertEqual((m["adv"]["condition"], m["adv"]["after"]), ("/usr/bin/true", "/usr/bin/false"))
        self.assertIn("ExecCondition=/usr/bin/true\n", svc); self.assertIn("ExecStopPost=/usr/bin/false\n", svc)

    def test_after_command_special_characters_and_path_lookup(self):
        cmd = "/bin/sh -c 'echo $SERVICE_RESULT 100%'"
        m, svc = self.roundtrip(after=cmd)
        self.assertIn("$$SERVICE_RESULT", svc); self.assertIn("100%%", svc)
        self.assertEqual(m["adv"]["after"], cmd)
        self.assertRegex(self.roundtrip(after="true")[1], r"ExecStopPost=/\S*/true\n")
        with self.assertRaises(ValueError): rv.unit_texts(task(adv=adv(after="no-such-program-xyz")))

    def test_unchanged_after_command_kept_as_written_and_absent_key_untouched(self):
        svc = SIMPLE_SERVICE + "ExecStopPost=/bin/sh -c  \"echo bye\"\n"
        write("x.service", svc); write("x.timer", SIMPLE_TIMER)
        m = rv.load_task("x.timer"); self.assertTrue(m["full"]); self.assertEqual(m["adv"]["after"], '/bin/sh -c  "echo bye"')
        base = {"name": "x", "kind": "command", "command": "/usr/bin/true", "trigger": rv.DEFAULT_TR,
                "service": "x.service", "unit": "x", "old_name": "x", "keep_exec": True}
        self.assertEqual(rv.unit_texts({**base, "adv": adv(after=m["adv"]["after"])}, svc, SIMPLE_TIMER)[0], svc)
        self.assertEqual(rv.unit_texts({**base, "adv": adv()}, svc, SIMPLE_TIMER)[0], svc)       # key absent
        out = rv.unit_texts({**base, "adv": adv(after="/usr/bin/true")}, svc, SIMPLE_TIMER)[0]
        self.assertEqual(out.count("ExecStopPost="), 1); self.assertNotIn("echo bye", out)
        self.assertNotIn("ExecStopPost", rv.unit_texts({**base, "adv": adv(after="")}, svc, SIMPLE_TIMER)[0])

    def test_after_command_forms_the_editor_cannot_show_are_kept_as_written(self):
        for extra in ("ExecStopPost=/usr/bin/true\nExecStopPost=/usr/bin/false\n", "ExecStopPost=-/usr/bin/true\n"):
            write("x.service", SIMPLE_SERVICE + extra); write("x.timer", SIMPLE_TIMER)
            m = rv.load_task("x.timer"); self.assertTrue(m["full"]); self.assertTrue(m["adv"]["after_held"])
        write("x.service", SIMPLE_SERVICE); os.makedirs(f"{rv.UNITS}/x.service.d", exist_ok=True)
        write("x.service.d/o.conf", "[Service]\nExecStopPost=/usr/bin/false\n")
        m = rv.load_task("x.timer"); self.assertFalse(m["full"]); self.assertIn("ExecStopPost=", m["why"])

    def test_unchanged_environment_keeps_its_specifiers(self):
        svc = SIMPLE_SERVICE + 'Environment="PATH=%h/bin:/usr/bin"\n'
        write("x.service", svc); write("x.timer", SIMPLE_TIMER)
        m = rv.load_task("x.timer")
        base = {"name": "x", "kind": "command", "command": "/usr/bin/true", "trigger": rv.DEFAULT_TR,
                "service": "x.service", "unit": "x", "old_name": "x", "keep_exec": True}
        self.assertEqual(rv.unit_texts({**base, "adv": adv(env=m["adv"]["env"])}, svc, SIMPLE_TIMER)[0], svc)
        out = rv.unit_texts({**base, "adv": adv(env="A=1")}, svc, SIMPLE_TIMER)[0]
        self.assertIn("Environment=A=1", out); self.assertNotIn("PATH", out)

    def test_only_a_lone_network_online_target_counts_as_wait_for_network(self):
        for after, online in (("network-online.target", True), ("a.service network-online.target", False)):
            write("x.service", f"[Unit]\nAfter={after}\n\n[Service]\nExecStart=/usr/bin/true\n"); write("x.timer", SIMPLE_TIMER)
            self.assertEqual(rv.load_task("x.timer")["adv"]["online"], online)

    def test_service_file_is_offered_only_for_limited_or_held_tasks(self):
        def load(extra):
            write("x.service", SIMPLE_SERVICE + extra); write("x.timer", SIMPLE_TIMER); return rv.load_task("x.timer")
        self.assertIsNone(rv.hand_file(load("")))
        self.assertIsNone(rv.hand_file(None))
        self.assertEqual(rv.hand_file(load("Restart=always\n")), f"{rv.UNITS}/x.service")
        self.assertEqual(rv.hand_file(load("ExecCondition=/a\nExecCondition=/b\n")), f"{rv.UNITS}/x.service")
        self.assertEqual(rv.hand_file(load("ExecStartPre=/a\nTimeoutStartSec=90s\n")), f"{rv.UNITS}/x.service")

    def test_then_run_round_trip_and_clearing(self):
        m, svc = self.roundtrip(then="upload.service")
        self.assertIn("OnSuccess=upload.service", svc); self.assertEqual(m["adv"]["then"], "upload.service")
        self.assertEqual(self.roundtrip(then="")[0]["adv"]["then"], "")

    def test_everything_together_and_other_lines_survive(self):
        t = task(adv=adv(retries=1, retry_wait=2, low=True, path="/x", then="b.service", ac=True))
        rv.apply_task(t)
        path = f"{rv.UNITS}/{t['unit']}.service"
        with open(path, "a") as f: f.write("")
        text = read(path).replace("[Unit]\n", "[Unit]\nSuccessAction=none\n")
        write(f"{t['unit']}.service", text)
        rv.apply_task({**t, "old_name": t["name"], "keep_exec": True})
        out = read(path); self.assertIn("SuccessAction=none", out)
        m = rv.load_task(f"{t['unit']}.timer")
        self.assertEqual((m["adv"]["retries"], m["adv"]["low"], m["adv"]["path"], m["adv"]["then"], m["adv"]["ac"]),
                         (1, True, "/x", "b.service", True))


class Representable(Base):
    def why(self, extra_unit="", extra_service=""):
        text = (f"[Unit]\nDescription=x\n{extra_unit}\n[Service]\nType=oneshot\nExecStart=/usr/bin/true\n{extra_service}")
        write("x.service", text); return rv.parse_service("x.service").get("why", "")

    def held(self, extra_unit, extra_service):
        self.assertEqual(self.why(extra_unit, extra_service), "")
        return rv.parse_service("x.service")["adv"].get("retries_held", False)

    def test_retry_settings_the_editor_cannot_show_are_held_not_limiting(self):
        self.assertTrue(self.held("", "Restart=always\n"))
        self.assertTrue(self.held("", "Restart=on-failure\nRestartSec=5min\n"))
        self.assertTrue(self.held("StartLimitBurst=99\n", "Restart=on-failure\nRestartSec=5min\n"))
        self.assertTrue(self.held("StartLimitBurst=3\n", "Restart=on-failure\nRestartSec=30s\n"))
        self.assertTrue(self.held("StartLimitBurst=3\n", "Restart=on-failure\n"))
        self.assertFalse(self.held("StartLimitBurst=3\n", "Restart=on-failure\nRestartSec=5min\n"))

    def test_held_retry_lines_survive_a_save(self):
        svc = SIMPLE_SERVICE + "Restart=on-failure\nRestartSec=15m\n"
        write("x.service", svc); write("x.timer", SIMPLE_TIMER)
        m = rv.load_task("x.timer"); self.assertTrue(m["full"]); self.assertTrue(m["adv"]["retries_held"])
        base = {"name": "x", "kind": "command", "command": "/usr/bin/true", "trigger": rv.DEFAULT_TR,
                "service": "x.service", "unit": "x", "old_name": "x", "keep_exec": True}
        self.assertEqual(rv.unit_texts({**base, "adv": adv(retries_held=True)}, svc, SIMPLE_TIMER)[0], svc)

    def test_what_the_editor_cannot_show_limits_the_task(self):
        self.assertIn("ConditionPathExists", self.why("ConditionPathExists=/a\nConditionPathExists=/b\n"))
        self.assertIn("OnSuccess", self.why("OnSuccess=a.service b.service\n"))
        self.assertIn("OnSuccess", self.why("OnSuccess=a.service\nOnSuccess=b.service\n"))

    def test_what_it_can_show_is_not_limited(self):
        self.assertEqual(self.why(extra_service="Restart=no\nNice=10\n"), "")
        self.assertEqual(self.why("StartLimitBurst=4\n", "Restart=on-failure\nRestartSec=15min\n"), "")
        self.assertEqual(self.why("OnSuccess=a.service\nConditionPathExists=!/skip\n"), "")

    def test_burst_maps_to_retries(self):
        write("x.service", "[Unit]\nStartLimitBurst=4\n[Service]\nExecStart=/usr/bin/true\nRestart=on-failure\nRestartSec=15min\n")
        a = rv.parse_service("x.service")["adv"]; self.assertEqual((a["retries"], a["retry_wait"]), (3, 15))


class ThenCycle(Base):
    def link(self, name, then=""):
        write(name, "[Unit]\n" + (f"OnSuccess={then}\n" if then else "") + "[Service]\nExecStart=/usr/bin/true\n")

    def test_a_task_cannot_run_itself(self):
        self.assertTrue(rv.then_cycle("a.service", "a.service"))

    def test_loops_of_any_length_are_found(self):
        self.link("b.service", "a.service"); self.assertTrue(rv.then_cycle("a.service", "b.service"))
        self.link("c.service", "b.service"); self.assertTrue(rv.then_cycle("a.service", "c.service"))

    def test_a_chain_without_a_loop_is_fine(self):
        self.link("b.service", "c.service"); self.link("c.service")
        self.assertFalse(rv.then_cycle("a.service", "b.service"))

    def test_an_existing_loop_elsewhere_does_not_hang(self):
        self.link("b.service", "c.service"); self.link("c.service", "b.service")
        self.assertFalse(rv.then_cycle("a.service", "b.service"))

    def test_unreadable_or_empty_targets(self):
        self.assertFalse(rv.then_cycle("a.service", "missing.service")); self.assertFalse(rv.then_cycle("a.service", ""))


class SystemdVersion(unittest.TestCase):
    def setUp(self): self._sh = rv.sh; rv._CACHE.clear()
    def tearDown(self): rv.sh = self._sh; rv._CACHE.clear()

    def test_parsed_and_asked_only_once(self):
        calls = []
        rv.sh = lambda *a, **k: calls.append(a) or Proc(stdout="systemd 255 (255.4-1ubuntu8)\n+PAM +AUDIT\n")
        self.assertEqual(rv.systemd_version(), 255); self.assertEqual(rv.systemd_version(), 255); self.assertEqual(len(calls), 1)

    def test_unknown_when_it_cannot_be_asked(self):
        rv.sh = lambda *a, **k: None; self.assertIsNone(rv.systemd_version())
        rv._CACHE.clear(); rv.sh = lambda *a, **k: Proc(stdout="garbage"); self.assertIsNone(rv.systemd_version())


class RowText(unittest.TestCase):
    M = {"trigger": {**rv.DEFAULT_TR}, "enabled": True, "fstate": "enabled", "next_text": "tomorrow 03:00", "next": "",
         "last": {"time": "x", "rc": 1}, "last_text": "5 min ago", "running": False}

    def test_waiting_to_retry_is_shown_instead_of_running(self):
        sub, _ = rv.task_texts({**self.M, "retrying": True, "running": False})
        self.assertIn("Waiting to retry", sub); self.assertNotIn("Running now", sub)
        sub, _ = rv.task_texts({**self.M, "retrying": False, "running": True}); self.assertIn("Running now", sub)

    def test_rows_without_the_flag_still_work(self):
        self.assertIn("failed (1)", rv.task_texts(self.M)[0])


class FollowLogTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(); self._path = os.environ["PATH"]
        os.environ["PATH"] = self.dir + os.pathsep + self._path
    def tearDown(self):
        os.environ["PATH"] = self._path; shutil.rmtree(self.dir, ignore_errors=True)

    def fake_journalctl(self, body):
        path = os.path.join(self.dir, "journalctl")
        with open(path, "w") as f: f.write("#!/bin/sh\n" + body)
        os.chmod(path, 0o755)

    def wait_for(self, got, n, timeout=5):
        end = time.time() + timeout
        while len(got) < n and time.time() < end: time.sleep(0.02)

    def test_lines_arrive_as_they_are_written_and_stop_ends_the_follow(self):
        self.fake_journalctl('echo "$@"\necho "-- No entries --"\necho one\necho two\nexec sleep 30\n')
        got = []; f = rv.FollowLog("x.service", got.append, lines=50)
        self.assertIsNone(f.start()); self.wait_for(got, 3)
        self.assertEqual(got[1:], ["one", "two"])                        # "-- ..." status lines are dropped
        for arg in ("--user", "--unit=x.service", "-f", "-n", "50"): self.assertIn(arg, got[0].split())
        f.stop(); end = time.time() + 5
        while f.proc.poll() is None and time.time() < end: time.sleep(0.02)
        self.assertIsNotNone(f.proc.poll())                              # the process was ended, not left running

    def test_nothing_is_delivered_after_stop(self):
        self.fake_journalctl("trap '' TERM\necho first\nsleep 0.3\necho late\n")      # keeps running after stop()
        got = []; f = rv.FollowLog("x.service", got.append)
        f.start(); self.wait_for(got, 1); f.stop(); time.sleep(0.6)
        self.assertEqual(got, ["first"])

    def test_missing_journalctl_is_an_error_text_not_a_crash(self):
        os.environ["PATH"] = self.dir                                    # an empty folder: no journalctl anywhere
        self.assertEqual(rv.FollowLog("x.service", lambda l: None).start(), "journalctl is not available")


class LoginDelay(Editable):
    """"At login" keeps the delay it was written with."""
    def tim(self, line): return "[Timer]\n" + line + "\n[Install]\nWantedBy=timers.target\n"

    def test_the_delay_is_read(self):
        for text, secs in (("45s", 45), ("10s", 10), ("2min", 120), ("0", 0), ("1h 30min", 5400)):
            tr = rv.parse_schedule({"OnStartupSec": [text]})[0]
            self.assertEqual((tr["type"], tr["login_sec"]), ("login", secs), text)
        self.assertIsNone(rv.parse_schedule({"OnStartupSec": ["soon"]}))
        self.assertIsNone(rv.parse_schedule({"OnStartupSec": ["1500ms"]}))          # not whole seconds: don't round it

    def test_saving_keeps_the_original_value(self):
        m = self.load(SIMPLE_SERVICE, self.tim("OnStartupSec=45s"))
        self.assertEqual(m["trigger"]["login_sec"], 45)
        _, tim = self.save(m)
        self.assertIn("OnStartupSec=45s", tim); self.assertNotIn("10s", tim)

    def test_a_longer_delay_keeps_its_meaning(self):
        m = self.load(SIMPLE_SERVICE, self.tim("OnStartupSec=5min"))
        _, tim = self.save(m)
        self.assertIn("OnStartupSec=5min", tim)

    def test_a_new_login_task_gets_ten_seconds(self):
        rv.apply_task(task(trigger={**rv.DEFAULT_TR, "type": "login"}))
        self.assertIn("OnStartupSec=10s", read(f"{rv.UNITS}/backup.timer"))

    def test_describe_says_so_only_when_it_is_not_the_default(self):
        self.assertEqual(rv.describe({**rv.DEFAULT_TR, "type": "login"}), "At login")
        self.assertEqual(rv.describe({**rv.DEFAULT_TR, "type": "login", "login_sec": 300}), "At login, after 5 min")


class CatchUp(Base):
    def test_only_calendar_schedules_have_missed_runs(self):
        for tp in ("interval", "login"):
            self.assertNotIn(tp, rv.CALENDAR_TYPES)
            self.assertNotIn("Persistent=true", rv.timer_lines({**rv.DEFAULT_TR, "type": tp}, True, 0))
        for tp in ("daily", "weekdays", "weekly", "monthly", "lastday", "times", "custom"):
            self.assertIn(tp, rv.CALENDAR_TYPES)
            tr = {**rv.DEFAULT_TR, "type": tp, "expr": "Mon 09:00"}
            self.assertIn("Persistent=true", rv.timer_lines(tr, True, 0), tp)
            self.assertNotIn("Persistent=true", rv.timer_lines(tr, False, 0), tp)

    def test_every_trigger_the_editor_offers_is_known(self):
        self.assertEqual(len(rv.TRIGGERS), len(rv.TRIGGER_IDS))
        self.assertEqual(set(rv.TRIGGER_IDS) - {"interval", "login"}, rv.CALENDAR_TYPES)


class WakeSystem(Editable):
    """"Wake the computer from sleep" is WakeSystem=true in [Timer], for every kind of schedule and task."""
    def test_off_writes_nothing_on_writes_the_line(self):
        for tp in ("daily", "interval", "login", "custom"):
            tr = {**rv.DEFAULT_TR, "type": tp, "expr": "Mon 09:00"}
            self.assertFalse([l for l in rv.timer_lines(tr, True, 0) if l.startswith("WakeSystem")], tp)
            self.assertIn("WakeSystem=true", rv.timer_lines(tr, True, 0, True), tp)

    def test_parse_reads_every_spelling_of_true(self):
        parse = lambda *v: rv.parse_schedule({"OnCalendar": ["daily"], **({"WakeSystem": list(v)} if v else {})})[3]
        self.assertFalse(parse())
        for yes in ("true", "yes", "1", "on", "True"): self.assertTrue(parse(yes), yes)
        for no in ("false", "no", "0"): self.assertFalse(parse(no), no)
        self.assertTrue(parse("false", "true"))                         # the last assignment wins, as in systemd

    def test_roundtrip_through_apply_and_load(self):
        t = task(name="Alarm", adv={"wake": True})
        self.assertIsNone(rv.apply_task(t))
        self.assertIn("WakeSystem=true", rv.read_text(f"{rv.UNITS}/alarm.timer"))
        self.assertTrue(rv.load_task("alarm.timer")["adv"]["wake"])
        t = task(name="Alarm", adv={"wake": False}, unit="alarm")
        self.assertIsNone(rv.apply_task(t))
        self.assertNotIn("WakeSystem", rv.read_text(f"{rv.UNITS}/alarm.timer"))
        self.assertFalse(rv.load_task("alarm.timer")["adv"]["wake"])

    def test_a_hand_written_line_is_kept_when_the_task_is_saved_unchanged(self):
        tim = SIMPLE_TIMER.replace("[Install]", "WakeSystem=yes\n\n[Install]")
        m = self.load(SIMPLE_SERVICE, tim)
        self.assertTrue(m["full"]); self.assertTrue(m["adv"]["wake"])
        _, out = self.save(m)
        self.assertIn("WakeSystem=true", out); self.assertNotIn("WakeSystem=yes", out)
        _, out = self.save(m, adv={**m["adv"], "wake": False})
        self.assertNotIn("WakeSystem", out)

    def test_schedule_only_rewrite_keeps_or_changes_it(self):
        tim = "[Timer]\nOnCalendar=Mon *-*-* 03:00:00\nWakeSystem=true\n[Install]\nWantedBy=timers.target\n"
        write("x.timer", tim)
        self.assertTrue(rv.load_task("x.timer")["adv"]["wake"])
        self.assertIsNone(rv.rewrite_timer("x.timer", {**rv.DEFAULT_TR, "hour": 5}, True, 0, True))
        out = rv.read_text(f"{rv.UNITS}/x.timer")
        self.assertIn("OnCalendar=*-*-* 05:00:00", out); self.assertEqual(out.count("WakeSystem=true"), 1)
        self.assertIsNone(rv.rewrite_timer("x.timer", {**rv.DEFAULT_TR, "hour": 5}, True, 0, False))
        self.assertNotIn("WakeSystem", rv.read_text(f"{rv.UNITS}/x.timer"))

    def test_a_timer_drop_in_that_sets_it_limits_the_task(self):
        write("x.service", SIMPLE_SERVICE); write("x.timer", SIMPLE_TIMER)
        os.makedirs(f"{rv.UNITS}/x.timer.d", exist_ok=True); write("x.timer.d/o.conf", "[Timer]\nWakeSystem=true\n")
        m = rv.load_task("x.timer")
        self.assertIn("WakeSystem=", m["why"])


class WakeVisibility(unittest.TestCase):
    """Wake from sleep shows in the row and the JSON, and the capability is read from the user manager."""
    def fake_proc(self, procs):
        root = tempfile.mkdtemp(dir=TMP)
        for pid, (name, uid, cap, argv) in procs.items():
            os.makedirs(f"{root}/{pid}")
            with open(f"{root}/{pid}/status", "w") as f: f.write(f"Name:\t{name}\nUid:\t{uid}\t{uid}\t{uid}\t{uid}\nCapEff:\t{cap}\n")
            with open(f"{root}/{pid}/cmdline", "wb") as f: f.write(b"\0".join(a.encode() for a in argv) + b"\0")
        return root

    def setUp(self): rv._CACHE.clear()
    tearDown = setUp

    def test_capability_bit_of_the_user_manager(self):
        me, bit = os.getuid(), 1 << rv.CAP_WAKE_ALARM
        for cap, want in ((f"{bit:016x}", True), (f"{bit - 1:016x}", False)):
            rv._CACHE.clear()
            root = self.fake_proc({100: ("systemd", 0, f"{bit:016x}", ["/sbin/init"]),          # PID 1 and others' managers don't count
                                   200: ("systemd", me + 1, f"{bit:016x}", ["systemd", "--user"]),
                                   300: ("systemd", me, cap, ["/usr/lib/systemd/systemd", "--user"])})
            self.assertIs(rv.wake_alarm_capable(root), want, cap)

    def test_unknown_when_no_manager_is_found_and_asked_once(self):
        self.assertIsNone(rv.wake_alarm_capable(self.fake_proc({1: ("bash", os.getuid(), "0", ["bash"])})))
        self.assertIsNone(rv.wake_alarm_capable(f"{TMP}/no-such-proc"))

    def test_row_text_and_json_say_it(self):
        m = {"trigger": {**rv.DEFAULT_TR}, "enabled": True, "next_text": "tomorrow", "next": "x", "fstate": "enabled",
             "last": None, "running": False, "adv": {"wake": True}}
        self.assertIn("wakes from sleep", rv.task_texts(m)[0].splitlines()[0])
        self.assertNotIn("wakes", rv.task_texts({**m, "adv": {"wake": False}})[0])
        self.assertNotIn("wakes", rv.task_texts({k: v for k, v in m.items() if k != "adv"})[0])


class DropIns(Editable):
    """NAME.service.d/*.conf can change what the editor shows; it must say so instead of showing a stale value."""
    def dropin(self, unit, text, name="override.conf"):
        os.makedirs(f"{rv.UNITS}/{unit}.d", exist_ok=True); write(f"{unit}.d/{name}", text)

    def test_no_drop_ins_no_note(self):
        m = self.load(SIMPLE_SERVICE); self.assertEqual(m["dropins"], []); self.assertTrue(m["full"])

    def test_an_override_of_the_command_limits_the_task_and_names_the_file(self):
        write("x.service", SIMPLE_SERVICE); write("x.timer", SIMPLE_TIMER)
        self.dropin("x.service", "[Service]\nExecStart=\nExecStart=/usr/bin/false\n")
        m = rv.load_task("x.timer")
        self.assertFalse(m["full"]); self.assertIsNotNone(m["trigger"])             # the schedule is still editable
        self.assertIn("x.service.d/override.conf", m["why"]); self.assertIn("ExecStart=", m["why"])
        self.assertEqual(m["dropins"], ["x.service.d/override.conf"])

    def test_every_managed_service_setting_counts(self):
        for sect, key in (("Service", "Environment=A=1"), ("Service", "TimeoutStartSec=5min"), ("Service", "Nice=5"),
                          ("Unit", "ConditionPathExists=/x"), ("Unit", "OnSuccess=a.service"),
                          ("Unit", "OnFailure=a.service"), ("Unit", "Wants=network-online.target")):
            shutil.rmtree(f"{rv.UNITS}/x.service.d", ignore_errors=True)
            write("x.service", SIMPLE_SERVICE); write("x.timer", SIMPLE_TIMER)
            self.dropin("x.service", f"[{sect}]\n{key}\n")
            self.assertFalse(rv.load_task("x.timer")["full"], key)

    def test_unrelated_overrides_only_get_a_note(self):
        write("x.service", SIMPLE_SERVICE); write("x.timer", SIMPLE_TIMER)
        self.dropin("x.service", "[Service]\nMemoryMax=1G\n[Unit]\nAfter=graphical-session.target\n")
        m = rv.load_task("x.timer")
        self.assertTrue(m["full"]); self.assertEqual(m["dropins"], ["x.service.d/override.conf"])

    def test_a_timer_drop_in_that_changes_the_schedule_hides_it(self):
        write("x.service", SIMPLE_SERVICE); write("x.timer", SIMPLE_TIMER)
        self.dropin("x.timer", "[Timer]\nOnCalendar=\nOnCalendar=hourly\n")
        m = rv.load_task("x.timer")
        self.assertIsNone(m["trigger"]); self.assertFalse(m["full"]); self.assertIn("x.timer.d/override.conf", m["why"])

    def test_a_timer_drop_in_about_something_else_is_fine(self):
        write("x.service", SIMPLE_SERVICE); write("x.timer", SIMPLE_TIMER)
        self.dropin("x.timer", "[Timer]\nAccuracySec=1h\n")
        m = rv.load_task("x.timer"); self.assertTrue(m["full"]); self.assertEqual(m["dropins"], ["x.timer.d/override.conf"])

    def test_only_conf_files_count_and_saving_leaves_them_alone(self):
        write("x.service", SIMPLE_SERVICE); write("x.timer", SIMPLE_TIMER)
        self.dropin("x.service", "[Service]\nMemoryMax=1G\n"); self.dropin("x.service", "ignored", "notes.txt")
        m = rv.load_task("x.timer"); self.assertEqual(m["dropins"], ["x.service.d/override.conf"])
        self.save(m, trigger={**WEEKLY})
        self.assertEqual(read(f"{rv.UNITS}/x.service.d/override.conf"), "[Service]\nMemoryMax=1G\n")

    def test_a_task_for_an_existing_service_ignores_that_services_drop_ins(self):
        write("x.timer", SIMPLE_TIMER.replace("[Timer]\n", "[Timer]\nUnit=other.service\n"))
        self.dropin("other.service", "[Service]\nExecStart=/bin/false\n")
        self.assertTrue(rv.load_task("x.timer")["full"])


class ServiceList(Base):
    def test_the_refresh_does_not_list_services(self):
        calls = []
        old = rv.list_services; rv.list_services = lambda: calls.append(1) or []
        old_sh = rv.sh; rv.sh = lambda *a, **k: Proc(stdout="Linger=no\n")
        try:
            write("a.service", SIMPLE_SERVICE); write("a.timer", SIMPLE_TIMER)
            d = rv.gather()
        finally: rv.list_services, rv.sh = old, old_sh
        self.assertEqual(calls, []); self.assertNotIn("services", d); self.assertEqual(len(d["tasks"]), 1)


class FailureHandler(Base):
    """"If it fails, run": OnFailure=, with the same loop check as "Then run"."""
    def roundtrip(self, **kw):
        t = task(adv=adv(**kw)); self.assertIsNone(rv.apply_task(t))
        return rv.load_task(f"{t['unit']}.timer"), read(f"{rv.UNITS}/{t['unit']}.service")

    def test_round_trip_and_clearing(self):
        m, svc = self.roundtrip(fail="notify.service")
        self.assertIn("OnFailure=notify.service", svc); self.assertEqual(m["adv"]["fail"], "notify.service")
        self.assertTrue(m["full"])
        m2, svc2 = self.roundtrip(fail="")
        self.assertNotIn("OnFailure", svc2); self.assertEqual(m2["adv"]["fail"], "")

    def test_both_handlers_can_be_set(self):
        m, svc = self.roundtrip(then="a.service", fail="b.service")
        self.assertEqual((m["adv"]["then"], m["adv"]["fail"]), ("a.service", "b.service"))

    def test_a_template_instance_is_kept_as_written(self):
        m, svc = self.roundtrip(fail="notify@%n.service")        # %n is meant: it is not escaped like other text
        self.assertIn("OnFailure=notify@%n.service", svc); self.assertEqual(m["adv"]["fail"], "notify@%n.service")

    def test_several_handlers_cannot_be_shown(self):
        write("x.service", SIMPLE_SERVICE.replace("[Service]", "OnFailure=a.service b.service\n[Service]"))
        self.assertIn("OnFailure", rv.parse_service("x.service")["why"])

    def test_the_loop_check_follows_failure_links_and_mixed_ones(self):
        def link(name, key="", target=""):
            write(name, "[Unit]\n" + (f"{key}={target}\n" if key else "") + "[Service]\nExecStart=/usr/bin/true\n")
        link("b.service", "OnFailure", "a.service"); self.assertTrue(rv.then_cycle("a.service", "b.service"))
        link("b.service", "OnSuccess", "c.service"); link("c.service", "OnFailure", "a.service")
        self.assertTrue(rv.then_cycle("a.service", "b.service"))
        link("c.service"); self.assertFalse(rv.then_cycle("a.service", "b.service"))

    def test_drop_in_failure_handler_is_noticed(self):
        write("x.service", SIMPLE_SERVICE); write("x.timer", SIMPLE_TIMER)
        os.makedirs(f"{rv.UNITS}/x.service.d"); write("x.service.d/o.conf", "[Unit]\nOnFailure=n.service\n")
        self.assertIn("OnFailure=", rv.load_task("x.timer")["why"])


class Intervals(Base):
    def parse(self, **kv):
        return rv.parse_schedule({k: v if isinstance(v, list) else [v] for k, v in kv.items()})

    def trig(self, **kv):
        r = self.parse(**kv); return r and (r[0]["type"], r[0]["every"], r[0]["unit"])

    def test_every_unit_is_read(self):
        self.assertEqual(self.trig(OnUnitActiveSec="30s"), ("interval", 30, "s"))
        self.assertEqual(self.trig(OnUnitActiveSec="15min"), ("interval", 15, "min"))
        self.assertEqual(self.trig(OnUnitActiveSec="2h"), ("interval", 2, "h"))
        self.assertEqual(self.trig(OnUnitActiveSec="3d"), ("interval", 3, "d"))

    def test_compound_and_odd_spellings_are_read_not_locked(self):
        self.assertEqual(self.trig(OnUnitActiveSec="1h 30min"), ("interval", 90, "min"))
        self.assertEqual(self.trig(OnUnitActiveSec="1h30min"), ("interval", 90, "min"))
        self.assertEqual(self.trig(OnUnitActiveSec="90"), ("interval", 90, "s"))
        self.assertEqual(self.trig(OnUnitActiveSec="1.5h"), ("interval", 90, "min"))
        self.assertEqual(self.trig(OnUnitActiveSec="24h"), ("interval", 1, "d"))
        self.assertEqual(self.trig(OnStartupSec="1h 30min", OnUnitActiveSec="90min"), ("interval", 90, "min"))

    def test_a_different_first_run_is_shown_and_kept(self):
        tr = self.parse(OnBootSec="2min", OnUnitActiveSec="15min")[0]
        self.assertEqual((tr["type"], tr["every"], tr["unit"], tr["first_sec"], tr["first_key"]), ("interval", 15, "min", 120, "OnBootSec"))
        self.assertEqual(rv.describe(tr), "Every 15 minutes, first run 2 min after login")
        self.assertEqual(rv.timer_lines(tr, True, 0)[:2], ["OnBootSec=2min", "OnUnitActiveSec=15min"])
        same = self.parse(OnStartupSec="15min", OnUnitActiveSec="15min")[0]          # unchanged behavior when equal
        self.assertIsNone(same["first_sec"]); self.assertEqual(rv.describe(same), "Every 15 minutes")
        self.assertEqual(rv.timer_lines(same, True, 0)[0], "OnStartupSec=15min")
        zero = {**rv.DEFAULT_TR, "type": "interval", "every": 15, "unit": "min", "first_sec": 0}
        self.assertEqual(rv.timer_lines(zero, True, 0)[:2], ["OnStartupSec=0", "OnUnitActiveSec=15min"])
        with self.assertRaises(ValueError): rv.timer_lines({**zero, "first_sec": -1}, True, 0)

    def test_what_cannot_be_shown_stays_unedited(self):
        self.assertIsNone(self.parse(OnUnitActiveSec="0"))
        self.assertIsNone(self.parse(OnUnitActiveSec="500ms"))
        self.assertIsNone(self.parse(OnUnitActiveSec="soon"))
        self.assertIsNone(self.parse(OnUnitActiveSec="30min", OnStartupSec="soon"))       # a first run that isn't a time
        self.assertIsNone(self.parse(OnUnitActiveSec=f"{rv.MAX_EVERY + 1}s"))              # longer than the box holds
        self.assertIsNone(self.parse(OnUnitActiveSec=["5min", "10min"]))

    def test_written_in_the_shortest_exact_form(self):
        for every, unit, text in ((30, "s", "30s"), (90, "s", "90s"), (120, "s", "2min"), (90, "min", "90min"),
                                  (120, "min", "2h"), (36, "h", "36h"), (48, "h", "2d"), (1, "d", "1d")):
            lines = rv.timer_lines({**rv.DEFAULT_TR, "type": "interval", "every": every, "unit": unit}, True, 0)
            self.assertEqual(lines[:2], [f"OnStartupSec={text}", f"OnUnitActiveSec={text}"], (every, unit))

    def test_every_value_survives_a_round_trip(self):
        for every, unit in ((10, "s"), (45, "s"), (90, "s"), (5, "min"), (90, "min"), (6, "h"), (36, "h"), (2, "d")):
            tr = {**rv.DEFAULT_TR, "type": "interval", "every": every, "unit": unit}
            kv = {}
            for l in rv.timer_lines(tr, True, 0): k, v = l.split("=", 1); kv.setdefault(k, []).append(v)
            back = rv.parse_schedule(kv)[0]
            self.assertEqual(rv.interval_seconds(back), rv.interval_seconds(tr), (every, unit))

    def test_sub_minute_intervals_ask_for_matching_accuracy(self):
        sec = rv.timer_lines({**rv.DEFAULT_TR, "type": "interval", "every": 20, "unit": "s"}, True, 0)
        self.assertIn("AccuracySec=1s", sec)
        self.assertIn("AccuracySec=1s", rv.timer_lines({**rv.DEFAULT_TR, "type": "interval", "every": 90, "unit": "s"}, True, 0))
        for every, unit in ((1, "min"), (30, "min"), (3, "h")):                    # unchanged for what already worked
            self.assertNotIn("AccuracySec=1s", rv.timer_lines({**rv.DEFAULT_TR, "type": "interval", "every": every, "unit": unit}, True, 0))

    def test_accuracy_is_replaced_for_seconds_and_a_users_own_value_is_kept_otherwise(self):
        timer = "[Timer]\nOnCalendar=daily\nAccuracySec=5min\n[Install]\nWantedBy=timers.target\n"
        write("x.timer", timer)
        self.assertIsNone(rv.rewrite_timer("x.timer", {**rv.DEFAULT_TR, "hour": 5}, True, 0))
        self.assertIn("AccuracySec=5min", read(f"{rv.UNITS}/x.timer"))
        self.assertIsNone(rv.rewrite_timer("x.timer", {**rv.DEFAULT_TR, "type": "interval", "every": 30, "unit": "s"}, True, 0))
        out = read(f"{rv.UNITS}/x.timer")
        self.assertEqual(out.count("AccuracySec="), 1); self.assertIn("AccuracySec=1s", out)

    def test_an_empty_interval_is_refused_before_anything_is_written(self):
        write("x.timer", SIMPLE_TIMER)
        with self.assertRaises(ValueError):
            rv.rewrite_timer("x.timer", {**rv.DEFAULT_TR, "type": "interval", "every": 0, "unit": "s"}, True, 0)
        self.assertEqual(read(f"{rv.UNITS}/x.timer"), SIMPLE_TIMER)
        self.assertFalse(os.path.exists(f"{rv.UNITS}/x.timer.reveille-bak"))

    def test_a_task_with_a_one_and_a_half_hour_timer_is_editable(self):
        write("x.service", SIMPLE_SERVICE)
        write("x.timer", "[Timer]\nOnStartupSec=1h 30min\nOnUnitActiveSec=1h 30min\n[Install]\nWantedBy=timers.target\n")
        m = rv.load_task("x.timer")
        self.assertTrue(m["full"]); self.assertEqual((m["trigger"]["every"], m["trigger"]["unit"]), (90, "min"))


class Presets(Base):
    def parse(self, *cals, **kv):
        kv = {k: [v] for k, v in kv.items()}; kv["OnCalendar"] = list(cals); return rv.parse_schedule(kv)[0]

    def test_weekdays(self):
        for expr in ("Mon,Tue,Wed,Thu,Fri *-*-* 09:00:00", "Mon..Fri *-*-* 09:00:00", "Mon..Fri 09:00", "Mon..Wed,Thu,Fri 9:00"):
            tr = self.parse(expr); self.assertEqual((tr["type"], tr["hour"], tr["minute"]), ("weekdays", 9, 0), expr)
        tr = {**rv.DEFAULT_TR, "type": "weekdays", "hour": 9}
        self.assertEqual(rv.on_calendar(tr), "Mon,Tue,Wed,Thu,Fri *-*-* 09:00:00")
        self.assertEqual(rv.timer_lines(tr, False, 0), ["OnCalendar=Mon,Tue,Wed,Thu,Fri *-*-* 09:00:00"])

    def test_weekly_ranges_and_other_day_sets(self):
        self.assertEqual(self.parse("Sat,Sun *-*-* 10:00:00")["days"], ["Sat", "Sun"])
        self.assertEqual(self.parse("Mon..Wed,Sat *-*-* 10:00:00")["days"], ["Mon", "Tue", "Wed", "Sat"])
        self.assertEqual(self.parse("Fri..Mon *-*-* 10:00:00")["type"], "custom")      # a wrapping range: leave it alone
        self.assertEqual(self.parse("Mon *-*-* 08,12:00:00")["type"], "custom")        # days and several hours at once

    def test_several_times_a_day(self):
        tr = {**rv.DEFAULT_TR, "type": "times", "times": ["08:00", "12:30", "18:00"]}
        self.assertEqual(rv.timer_lines(tr, True, 0), ["OnCalendar=*-*-* 08:00:00", "OnCalendar=*-*-* 12:30:00",
                                                       "OnCalendar=*-*-* 18:00:00", "Persistent=true"])
        back = self.parse("*-*-* 08:00:00", "*-*-* 12:30:00", "*-*-* 18:00:00")
        self.assertEqual((back["type"], back["times"]), ("times", ["08:00", "12:30", "18:00"]))

    def test_a_single_line_with_several_hours_is_read_too(self):
        tr = self.parse("*-*-* 08,12,18:00:00")
        self.assertEqual((tr["type"], tr["times"]), ("times", ["08:00", "12:00", "18:00"]))
        self.assertEqual(self.parse("*-*-* 8:00")["type"], "daily")
        self.assertEqual(self.parse("*-*-* 25:00:00")["type"], "custom")

    def test_repeated_times_collapse(self):
        tr = self.parse("*-*-* 08:00:00", "*-*-* 08:00:00"); self.assertEqual((tr["type"], tr["hour"]), ("daily", 8))

    def test_time_entry(self):
        self.assertEqual(rv.parse_times("18:00, 8:05 12:30"), ["08:05", "12:30", "18:00"])
        self.assertEqual(rv.parse_times("08:00;08:00"), ["08:00"])
        for bad in ("", "  ", "8", "24:00", "12:60", "08:00, noon", "8:5"): self.assertIsNone(rv.parse_times(bad), bad)

    def test_last_day_of_the_month(self):
        for expr in ("*-*~01 03:00:00", "*-*~1 03:00"):
            tr = self.parse(expr); self.assertEqual((tr["type"], tr["hour"]), ("lastday", 3), expr)
        self.assertEqual(rv.on_calendar({**rv.DEFAULT_TR, "type": "lastday", "hour": 23, "minute": 30}), "*-*~01 23:30:00")
        self.assertEqual(self.parse("*-*~02 03:00:00")["type"], "custom")                 # the second to last day is not this preset

    def test_the_new_expressions_are_valid_for_systemd(self):
        if rv.sh("systemd-analyze", "--version") is None: self.skipTest("no systemd-analyze")
        for tp in ("weekdays", "lastday", "times"):
            tr = {**rv.DEFAULT_TR, "type": tp}
            for part in rv.calendar_parts(rv.on_calendar(tr)):
                r = rv.sh("systemd-analyze", "calendar", part, timeout=5)
                self.assertEqual(r.returncode, 0, part)

    def test_every_preset_survives_a_save_and_load(self):
        for tr in ({**rv.DEFAULT_TR, "type": "weekdays", "hour": 6, "minute": 15},
                   {**rv.DEFAULT_TR, "type": "times", "times": ["07:00", "19:45"]},
                   {**rv.DEFAULT_TR, "type": "lastday", "hour": 22, "minute": 5}):
            shutil.rmtree(f"{TMP}/systemd", ignore_errors=True)
            t = task(trigger=tr); self.assertIsNone(rv.apply_task(t))
            back = rv.load_task(f"{t['unit']}.timer")["trigger"]
            self.assertEqual(back["type"], tr["type"])
            self.assertEqual(rv.on_calendar(back), rv.on_calendar(tr))

    def test_an_empty_schedule_is_refused_not_turned_into_a_login_timer(self):
        for tr in ({**rv.DEFAULT_TR, "type": "times", "times": []}, {**rv.DEFAULT_TR, "type": "custom", "expr": " "}):
            with self.assertRaises(ValueError): rv.timer_lines(tr, True, 0)
        with self.assertRaises(ValueError): rv.apply_task(task(trigger={**rv.DEFAULT_TR, "type": "times", "times": []}))
        self.assertFalse(os.path.exists(f"{rv.UNITS}/backup.timer"))


class RowWording(unittest.TestCase):
    def d(self, **kw): return rv.describe({**rv.DEFAULT_TR, **kw})

    def test_days(self):
        self.assertEqual(self.d(type="daily", hour=9), "Every day at 09:00")
        self.assertEqual(self.d(type="weekdays", hour=9), "Weekdays at 09:00")
        self.assertEqual(self.d(type="weekly", days=rv.WEEKDAYS, hour=9), "Weekdays at 09:00")
        self.assertEqual(self.d(type="weekly", days=["Sat", "Sun"], hour=9), "Weekends at 09:00")
        self.assertEqual(self.d(type="weekly", days=rv.DAYS, hour=9), "Every day at 09:00")
        self.assertEqual(self.d(type="weekly", days=["Mon", "Thu"], hour=9, minute=30), "Mon, Thu at 09:30")

    def test_months(self):
        self.assertEqual(self.d(type="monthly", dom=1), "On the 1st of every month at 03:00")
        self.assertEqual([rv.ordinal(n) for n in (2, 3, 4, 11, 12, 13, 21, 22, 28)],
                         ["2nd", "3rd", "4th", "11th", "12th", "13th", "21st", "22nd", "28th"])
        self.assertEqual(self.d(type="lastday", hour=23), "Last day of every month at 23:00")

    def test_several_times(self):
        self.assertEqual(self.d(type="times", times=["08:00", "12:30"]), "Every day at 08:00, 12:30")

    def test_intervals(self):
        for every, unit, text in ((1, "min", "Every minute"), (30, "min", "Every 30 minutes"), (1, "h", "Every hour"),
                                  (2, "h", "Every 2 hours"), (45, "s", "Every 45 seconds"), (1, "s", "Every second"),
                                  (1, "d", "Every day"), (3, "d", "Every 3 days")):
            self.assertEqual(self.d(type="interval", every=every, unit=unit), text)

    def test_a_trigger_from_an_older_version_still_reads(self):
        self.assertEqual(rv.describe({"type": "interval", "every": 2, "unit": "h"}), "Every 2 hours")
        self.assertEqual(rv.describe({"type": "login"}), "At login")

    def test_preview_text_for_interval_and_login(self):
        self.assertEqual(rv.next_elapse({**rv.DEFAULT_TR, "type": "interval", "every": 90, "unit": "min"}),
                         "First run 90 min after login, then every 90 min")
        self.assertEqual(rv.next_elapse({**rv.DEFAULT_TR, "type": "interval", "every": 2, "unit": "d"}),
                         "First run 2 days after login, then every 2 days")
        self.assertEqual(rv.next_elapse({**rv.DEFAULT_TR, "type": "interval", "every": 15, "unit": "min", "first_sec": 120}),
                         "First run 2 min after login, then every 15 min")
        self.assertEqual(rv.next_elapse({**rv.DEFAULT_TR, "type": "login"}), "Shortly after you log in")
        self.assertEqual(rv.next_elapse({**rv.DEFAULT_TR, "type": "login", "login_sec": 300}), "5 min after you log in")


class CronSchedules(unittest.TestCase):
    @staticmethod
    def custom(expr): return {"type": "custom", "expr": expr}
    @staticmethod
    def at(kind, h, m, **kw): return {"type": kind, "hour": h, "minute": m, **kw}

    def cases(self):
        c, at = self.custom, self.at
        return {
            "30 2 * * *": at("daily", 2, 30),
            "0 9 * * 1-5": at("weekdays", 9, 0, days=rv.WEEKDAYS),
            "0 9 * * mon,wed": at("weekly", 9, 0, days=["Mon", "Wed"]),
            "*/15 * * * *": c("*-*-* *:0/15:00"),
            "0 */6 * * *": {"type": "times", "times": ["00:00", "06:00", "12:00", "18:00"]},
            "0 8,17 1,15 * *": c("*-*-01,15 08,17:00:00"),
            "0 0 1 * *": {"type": "monthly", "dom": 1, "hour": 0, "minute": 0},
            "0 0 * * 0": at("weekly", 0, 0, days=["Sun"]),
            "0 0 * * 7": at("weekly", 0, 0, days=["Sun"]),                 # 0 and 7 are both Sunday
            "0 0 * * 5-7": at("weekly", 0, 0, days=["Fri", "Sat", "Sun"]),
            "0 12 * jan-mar *": c("*-01..03-* 12:00:00"),
            "0 9-17 * * *": c("*-*-* 09..17:00:00"),
            "5-59/10 * * * *": c("*-*-* *:5/10:00"),
            "0 9 1 * 1": c("Mon *-*-* 09:00:00 | *-*-01 09:00:00"),       # cron: the 1st OR a Monday
            "0 9 */2 * 1": c("Mon *-*-1/2 09:00:00"),                      # a leading * makes it AND
            "0 9 1-31 * 1": at("daily", 9, 0),                             # "either" with every day is every day
            "@hourly": c("*-*-* *:00:00"),
            "@daily": at("daily", 0, 0),
            "@weekly": at("weekly", 0, 0, days=["Sun"]),                   # not systemd's Monday
            "@monthly": {"type": "monthly", "dom": 1, "hour": 0, "minute": 0},
            "@yearly": c("*-01-01 00:00:00"),
        }

    def test_schedules_convert_as_cron_runs_them(self):
        for spec, want in self.cases().items():
            with self.subTest(spec=spec):
                self.assertEqual(rv.cron_schedule(spec)[0], want)

    def test_systemd_accepts_every_converted_schedule(self):
        if not shutil.which("systemd-analyze"): self.skipTest("systemd-analyze is not installed")
        for spec in self.cases():
            expr = rv.on_calendar(rv.cron_schedule(spec)[0])          # what gets written into the timer
            with self.subTest(spec=spec, expr=expr):
                self.assertFalse(rv.bad_calendar(expr))

    def test_either_day_rule_is_explained_and_reboot_becomes_login(self):
        self.assertIn("either", rv.cron_schedule("0 9 1 * 1")[1][0])
        self.assertEqual(rv.cron_schedule("0 9 * * 1")[1], [])
        tr, warn = rv.cron_schedule("@reboot")
        self.assertEqual(tr["type"], "login"); self.assertIn("At login", warn[0])

    def test_unsupported_schedules_say_why(self):
        for spec, why in {"61 * * * *": "out of range", "* 24 * * *": "out of range", "* * 0 * *": "out of range",
                          "* * * 13 *": "out of range", "5/15 * * * *": "different things", "*/0 * * * *": "bad step",
                          "* * * * 5-1": "out of range", "* * * * foo": "not understood", "L * * * *": "not understood",
                          "@bogus": "not a cron schedule", "* * * *": "five"}.items():
            with self.subTest(spec=spec):
                with self.assertRaises(ValueError) as cm: rv.cron_schedule(spec)
                self.assertIn(why, str(cm.exception))


class CronImport(Base):
    SAMPLE = """# DO NOT EDIT THIS FILE - edit the master and reinstall.
SHELL=/bin/bash
PATH=/usr/local/bin:/usr/bin:/bin
MAILTO=me@example.com

# Nightly backup
30 2 * * * /bin/echo backup
0 9 * * 1-5 /bin/echo standup >> /tmp/s.log 2>&1
0 3 * * * date +\\%F
0 3 * * * date +%F
0 4 * * * no-such-command-xyz
61 * * * * /bin/echo bad
junk
#0 1 * * * /bin/echo commented out
"""

    def plan(self, text=None):
        return rv.crontab_plan(self.SAMPLE if text is None else text)

    def test_command_is_looked_up_in_the_crontabs_own_path(self):
        d = tempfile.mkdtemp(); tool = f"{d}/only-in-cron-path"
        with open(tool, "w") as f: f.write("#!/bin/sh\n")
        os.chmod(tool, 0o755)
        try:
            it = self.plan(f"PATH={d}\n0 4 * * * only-in-cron-path\n")[0]
            self.assertEqual((it["status"], it["task"]["command"]), ("new", tool))
            self.assertIn(f"ExecStart={tool}", rv.unit_texts({**it["task"], "unit": "x"})[0])     # applying works too
            self.assertEqual(self.plan("0 4 * * * only-in-cron-path\n")[0]["status"], "skip")   # no PATH line: not found
        finally: shutil.rmtree(d)

    def test_parse_keeps_env_hints_and_skips_comments(self):
        es = rv.parse_crontab(self.SAMPLE)
        self.assertEqual([e["line"] for e in es], [7, 8, 9, 10, 11, 12, 13])
        self.assertEqual(es[0]["hint"], "Nightly backup")        # the comment right above
        self.assertEqual(es[1]["hint"], "")
        self.assertEqual(es[0]["env"], {"SHELL": "/bin/bash", "PATH": "/usr/local/bin:/usr/bin:/bin", "MAILTO": "me@example.com"})
        self.assertEqual((es[0]["spec"], es[0]["command"]), ("30 2 * * *", "/bin/echo backup"))
        self.assertIn("error", es[-1])
        self.assertEqual(rv.parse_crontab("@daily /bin/echo hi")[0]["spec"], "@daily")
        self.assertEqual(rv.parse_crontab('A="x y"\n* * * * * /bin/true')[0]["env"], {"A": "x y"})

    def test_env_only_applies_to_the_lines_below_it(self):
        es = rv.parse_crontab("* * * * * /bin/a\nX=1\n* * * * * /bin/b")
        self.assertEqual((es[0]["env"], es[1]["env"]), ({}, {"X": "1"}))

    def test_plan_marks_what_can_and_cannot_be_imported(self):
        p = self.plan()
        self.assertEqual([i["status"] for i in p], ["new", "new", "new", "skip", "skip", "skip", "skip"])
        self.assertEqual(p[0]["name"], "Nightly backup")
        self.assertIn("bare %", p[3]["reason"]); self.assertIn("not found in PATH", p[4]["reason"])
        self.assertIn("out of range", p[5]["reason"]); self.assertEqual(p[6]["reason"], "not a valid cron line")

    def test_commands_run_directly_or_through_the_shell_like_cron(self):
        p = self.plan()
        self.assertEqual(p[0]["task"]["command"], "/bin/echo backup")
        self.assertEqual(p[1]["task"]["command"], "/bin/bash -c '/bin/echo standup >> /tmp/s.log 2>&1'")   # SHELL= is used
        self.assertEqual(p[2]["task"]["command"], "/bin/bash -c 'date +%F'")                              # \% is a plain %
        self.assertEqual(rv.cron_task_command("cd /tmp && ./run.sh"), "/bin/sh -c 'cd /tmp && ./run.sh'")
        self.assertEqual(rv.cron_task_command("FOO=1 /bin/true"), "/bin/sh -c 'FOO=1 /bin/true'")
        self.assertEqual(rv.cron_task_command("bin/rel arg"), "/bin/sh -c 'bin/rel arg'")                 # relative to $HOME in cron

    def test_tasks_match_cron_behaviour(self):
        t = self.plan()[0]["task"]
        self.assertFalse(t["catchup"])                                  # cron never catches up on missed runs
        self.assertEqual(t["adv"]["env"], "PATH=/usr/local/bin:/usr/bin:/bin")   # not SHELL or MAILTO
        self.assertEqual(self.plan()[0]["general"], [self.plan()[0]["general"][0]]); self.assertIn("MAILTO", self.plan()[0]["general"][0])
        self.assertIn("MAILTO", rv.crontab_report(self.plan()))
        self.assertEqual(rv.crontab_report(self.plan()).count("MAILTO"), 1)   # said once, not per line

    def test_plan_writes_nothing(self):
        self.plan()
        self.assertFalse(os.path.exists(rv.UNITS) and os.listdir(rv.UNITS))

    def test_import_writes_units_that_the_editor_reads_back(self):
        results = rv.import_crontab(self.plan())
        self.assertEqual([(u, e) for _, u, e in results], [("nightly-backup", None), ("echo", None), ("date", None)])
        m = rv.load_task("nightly-backup.timer")
        self.assertTrue(m["full"]); self.assertEqual(m["name"], "Nightly backup")
        self.assertEqual((m["trigger"]["type"], m["trigger"]["hour"], m["trigger"]["minute"]), ("daily", 2, 30))
        self.assertFalse(m["catchup"])
        self.assertEqual(m["command"], "/bin/echo backup")
        self.assertNotIn("Persistent", read(f"{rv.UNITS}/nightly-backup.timer"))
        self.assertIn("ExecStart=/bin/bash -c 'date +%%F'", read(f"{rv.UNITS}/date.service"))   # % doubled for systemd
        self.assertIn(("enable", "--now", "nightly-backup.timer"), CALLS)

    def test_disabled_imports_leave_timers_off(self):
        rv.import_crontab(self.plan(), enabled=False)
        self.assertIn(("disable", "--now", "nightly-backup.timer"), CALLS)
        self.assertNotIn(("enable", "--now", "nightly-backup.timer"), CALLS)

    def test_importing_twice_does_not_duplicate(self):
        rv.import_crontab(self.plan())
        again = self.plan()
        self.assertEqual([i["status"] for i in again[:3]], ["duplicate"] * 3)
        self.assertEqual(rv.import_crontab(again), [])
        self.assertEqual(len(rv.user_timers()), 3)

    def test_the_same_line_twice_in_one_crontab_is_imported_once(self):
        p = self.plan("0 1 * * * /bin/echo a\n0 1 * * * /bin/echo a\n0 2 * * * /bin/echo a")
        self.assertEqual([i["status"] for i in p], ["new", "duplicate", "new"])

    def test_entries_with_the_same_name_get_different_units(self):
        p = self.plan("0 1 * * * /bin/echo a\n0 2 * * * /bin/echo b")
        self.assertEqual([u for _, u, _ in rv.import_crontab(p)], ["echo", "echo-2"])

    def test_a_task_that_systemd_rejects_is_not_planned(self):
        old = rv.bad_calendar; rv.bad_calendar = lambda e: True
        try: p = self.plan("0 1 * * * /bin/echo a")
        finally: rv.bad_calendar = old
        self.assertEqual(p[0]["status"], "skip"); self.assertIn("rejected", p[0]["reason"])


class CronCommandLine(CommandLine):
    def write_cron(self, text):
        path = f"{TMP}/sample.cron"
        with open(path, "w") as f: f.write(text)
        return path

    def test_preview_is_the_default_and_writes_nothing(self):
        path = self.write_cron("0 3 * * * /bin/echo hi\n")
        code, out, _ = self.run_main("import-cron", "--file", path)
        self.assertEqual(code, 0); self.assertIn("will import", out); self.assertIn("Preview only", out); self.assertIn("--apply", out)
        self.assertFalse(os.path.exists(rv.UNITS) and os.listdir(rv.UNITS))

    def test_apply_creates_tasks_and_leaves_the_crontab_alone(self):
        path = self.write_cron("0 3 * * * /bin/echo hi\n")
        code, out, _ = self.run_main("import-cron", "--file", path, "--apply")
        self.assertEqual(code, 0); self.assertIn("Created echo.timer", out); self.assertIn("run twice", out)
        self.assertTrue(os.path.isfile(f"{rv.UNITS}/echo.timer"))
        self.assertEqual(read(path), "0 3 * * * /bin/echo hi\n")

    def test_apply_disabled_says_the_timers_are_off(self):
        path = self.write_cron("0 3 * * * /bin/echo hi\n")
        code, out, _ = self.run_main("import-cron", "--file", path, "--apply", "--disabled")
        self.assertEqual(code, 0); self.assertIn("timers are off", out); self.assertIn(("disable", "--now", "echo.timer"), CALLS)

    def test_apply_reports_a_failure_with_a_nonzero_exit(self):
        path = self.write_cron("0 3 * * * /bin/echo hi\n")
        old = rv.ctl; rv.ctl = lambda *a: Proc(stderr="no bus", returncode=1)
        try: code, out, _ = self.run_main("import-cron", "--file", path, "--apply")
        finally: rv.ctl = old
        self.assertEqual(code, 1); self.assertIn("no bus", out)

    def test_missing_file_empty_crontab_and_missing_crontab_program(self):
        code, _, err = self.run_main("import-cron", "--file", f"{TMP}/nope"); self.assertEqual(code, 1); self.assertIn("Could not read", err)
        code, out, _ = self.run_main("import-cron", "--file", self.write_cron("# nothing\n")); self.assertEqual((code, out), (0, "No cron entries found\n"))
        old = rv.sh
        try:
            rv.sh = lambda *a, **k: None
            code, _, err = self.run_main("import-cron"); self.assertEqual(code, 1); self.assertIn("crontab is not available", err)
            rv.sh = lambda *a, **k: Proc(stderr="no crontab for me", returncode=1)
            self.assertEqual(self.run_main("import-cron")[:2], (0, "No cron entries found\n"))
            rv.sh = lambda *a, **k: Proc(stdout="0 3 * * * /bin/echo hi\n")
            self.assertIn("will import", self.run_main("import-cron")[1])
        finally: rv.sh = old


class CronDialogText(Base):
    def plan(self):
        return rv.crontab_plan("MAILTO=me@x\n# Nightly\n30 2 * * * /bin/echo a\n0 9 1 * 1 /bin/echo b\n61 * * * * /bin/echo c\n")

    def test_row_text_says_what_will_happen(self):
        p = self.plan()
        title, sub = rv.cron_row_texts(p[0])
        self.assertEqual(title, "Nightly")
        self.assertEqual(sub.splitlines()[0], f"Every day at 02:30 · next {p[0]['next']}")
        self.assertEqual(sub.splitlines()[1], "cron: 30 2 * * * /bin/echo a")
        self.assertIn("• day of month and weekday", rv.cron_row_texts(p[1])[1])
        self.assertTrue(rv.cron_row_texts(p[2])[1].startswith("Can't import: minute: '61' is out of range"))
        self.assertEqual(rv.cron_row_texts(p[2])[0], "Line 5")           # no name: the line number
        rv.import_crontab(p)
        again = rv.crontab_plan("30 2 * * * /bin/echo a\n")
        self.assertEqual(rv.cron_row_texts(again[0])[1].splitlines()[0], "Already a task with this command and schedule")

    def test_notes_and_summary(self):
        self.assertEqual(len(rv.cron_notes(self.plan())), 1)
        self.assertIn("MAILTO", rv.cron_notes(self.plan())[0])
        ok, bad = ({"name": "a"}, "a", None), ({"name": "b"}, "b", "no bus")
        self.assertEqual(rv.import_summary([ok, ok], True), "Imported 2 tasks")
        self.assertEqual(rv.import_summary([ok], False), "Imported 1 task (switched off)")
        self.assertEqual(rv.import_summary([ok, bad], True), "Imported 1 task; 1 had a problem: no bus")


class _M(type):
    def __getattr__(cls, n): return n if n.isupper() else _W        # Gtk.Align.CENTER, Gtk.StringList.new(...)

class _W(metaclass=_M):
    """Stands in for any GTK/Adw widget: remembers its arguments and signal handlers, so the real code in gui()
    can run without a display. This checks our own logic, not that the toolkit accepts the calls."""
    made = []
    def __init__(self, *a, **kw):
        self.kw, self.handlers = dict(kw), {}
        _W.made.append(self)
    def __getattr__(self, name):
        if name.startswith("get_"): return lambda *a: self.kw.get(name[4:])
        if name.startswith("set_"): return lambda v=None, *a: self.kw.__setitem__(name[4:], v)
        return lambda *a, **k: _W()
    def connect(self, sig, cb, *a): self.handlers.setdefault(sig, []).append(cb); return 1
    def emit(self, sig):
        for cb in self.handlers.get(sig, []): cb(self)

class _Sync:                                       # a thread that runs at once, so a test is not a race
    def __init__(self, target=None, daemon=None, args=(), **k): self.target, self.args = target, args
    def start(self): self.target(*self.args)


class GuiSmoke(Base):
    def run_gui(self):
        import sys, types
        def mod(**fns):
            m = types.ModuleType("fake"); cache = dict(fns)
            m.__getattr__ = lambda n: cache.setdefault(n, _M(n, (_W,), {}))
            return m
        class Application(_W):
            props = types.SimpleNamespace(active_window=None)
            def run(self, argv): self.do_activate(); return 0
        glib = mod(markup_escape_text=lambda t: t, idle_add=lambda f, *a: f(*a), timeout_add=lambda *a: 0,
                   timeout_add_seconds=lambda *a: 0, source_remove=lambda *a: None)
        adw = mod(Application=Application)
        repo = types.ModuleType("gi.repository"); repo.Adw, repo.Gio, repo.GLib, repo.Gtk = adw, mod(), glib, mod()
        gi = types.ModuleType("gi"); gi.require_version = lambda *a: None; gi.repository = repo
        saved = {k: sys.modules.get(k) for k in ("gi", "gi.repository")}
        sys.modules["gi"], sys.modules["gi.repository"] = gi, repo
        real_thread, real_sh = rv.threading.Thread, rv.sh
        rv.threading.Thread = _Sync
        _W.made.clear()
        try: rv.gui()
        finally:
            rv.threading.Thread = real_thread
            for k, v in saved.items():
                if v is None: sys.modules.pop(k, None)
                else: sys.modules[k] = v
        return [w for w in _W.made if type(w).__name__ == "Win"][0]

    def things(self, name): return [w for w in _W.made if type(w).__name__ == name]

    def test_menu_import_opens_the_review_and_imports_only_what_is_ticked(self):
        win = self.run_gui()
        real_sh = rv.sh
        rv.sh = lambda *a, **k: Proc(stdout="MAILTO=x\n# Nightly\n30 2 * * * /bin/echo a\n0 9 * * 1-5 /bin/echo b\n61 * * * * /bin/echo c\n")
        real_thread = rv.threading.Thread; rv.threading.Thread = _Sync
        try:
            win.import_cron()
            dlg = self.things("ImportCron")[0]
            self.assertEqual([c.get_active() for c in dlg.checks], [True, True, False])    # the bad line can't be chosen
            self.assertEqual(dlg.btn.kw["label"], "Import 2")
            dlg.checks[1].set_active(False); dlg.checks[1].emit("toggled")
            self.assertEqual(dlg.btn.kw["label"], "Import 1")
            dlg.btn.emit("clicked")
        finally:
            rv.sh = real_sh; rv.threading.Thread = real_thread
        self.assertEqual(rv.user_timers(), ["nightly.timer"])
        self.assertIn(("disable", "--now", "nightly.timer"), CALLS)                          # off unless asked
        self.assertEqual([t.kw["title"] for t in self.things("Toast")][-1], "Imported 1 task (switched off)")
        self.assertFalse(dlg.kw.get("sensitive") is False)                                   # not left stuck

    def test_switch_on_enables_the_timers(self):
        win = self.run_gui()
        real_sh = rv.sh; rv.sh = lambda *a, **k: Proc(stdout="30 2 * * * /bin/echo a\n")
        real_thread = rv.threading.Thread; rv.threading.Thread = _Sync
        try:
            win.import_cron(); dlg = self.things("ImportCron")[0]
            dlg.on.set_active(True); dlg.btn.emit("clicked")
        finally: rv.sh = real_sh; rv.threading.Thread = real_thread
        self.assertIn(("enable", "--now", "echo.timer"), CALLS)
        self.assertEqual([t.kw["title"] for t in self.things("Toast")][-1], "Imported 1 task")

    def test_nothing_to_import_and_unreadable_crontab_only_toast(self):
        win = self.run_gui()
        real_sh = rv.sh; real_thread = rv.threading.Thread; rv.threading.Thread = _Sync
        try:
            rv.sh = lambda *a, **k: Proc(stderr="no crontab for me", returncode=1)
            win.import_cron(); self.assertEqual(self.things("Toast")[-1].kw["title"], "No crontab entries found")
            rv.sh = lambda *a, **k: None
            win.import_cron(); self.assertIn("crontab is not available", self.things("Toast")[-1].kw["title"])
            self.assertEqual(self.things("ImportCron"), [])
            self.assertFalse(win.importing)                                                   # can be tried again
        finally: rv.sh = real_sh; rv.threading.Thread = real_thread


if __name__ == "__main__":
    try: unittest.main()
    finally: shutil.rmtree(TMP, ignore_errors=True)
