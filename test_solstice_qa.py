"""QA workspace regression tests. All runner and VM storage fixtures are disposable."""
from dataclasses import replace
import os
from pathlib import Path
import shlex
import socket
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

import solstice_import as vm_import
import solstice_launcher as core
import solstice_lineage as lineage
import solstice_qa as qa
import solstice_qa_pack as pack
from test_solstice_import import CHASSIS

BASE = '''# Disposable QA installation
release V5R2
media lic = "declared/lic.iso.bz2"
media tape = "declared/master.tap"
media generated = built from tape
machine --model 810 --feature 2466 --hardware-model 150 --main-store 512
chassis machine environment = "hardware"
grace 30s

phase 1 "LIC"
  boot plugin lic
  start panel keylock M; panel ipl-type D; panel power on
  budget 1h
  stall 20m
  step src "C6004300" 15m
    media load tape
  end standby
  keep lic-state

phase 2 "OS/400"
  boot continue
  step "CPA2055 # select; media" and not "failure" 2h
  end standby
'''

USAGE = """usage: solstice-qa run PACK [--media ROOT] [--solstice BIN] [--results DIR] [--phases N,N...] [--from DIR] [--repeat N] [--isolate] [--keep]
       solstice-qa check PACK
       solstice-qa summary RUN"""

MOCK = '''
import json
from pathlib import Path
import re
import signal
import sys
import time

args = sys.argv[1:]
if args == ["--version"]:
    print("solstice-qa synthetic")
    sys.exit(0)
if not args or args[0] == "--help":
    print(USAGE)
    sys.exit(2)
source = Path(args[1]).read_text()
if args[0] == "check":
    for line, value in enumerate(source.splitlines(), 1):
        if value.startswith("unsupported"):
            print(f"{args[1]}: line {line}: unknown pack statement")
            sys.exit(2)
    print("Native validation successful")
    sys.exit(0)
assert args[0] == "run"
runs = Path(args[args.index("--results") + 1])
count = int(args[args.index("--repeat") + 1]) if "--repeat" in args else 1
interrupted = False

def interrupt(*_):
    global interrupted
    interrupted = True

signal.signal(signal.SIGINT, interrupt)
for k in range(count):
    out = runs / f"fixture-{k + 1}"
    phase = out / "phase-1"
    phase.mkdir(parents=True)
    machine = out / "machine"
    storage = machine / "storage"
    storage.mkdir(parents=True)
    (machine / "cache").symlink_to(runs / "cache", target_is_directory=True)
    (machine / "chassis.toml").write_text(CHASSIS)
    (storage / "disk.hda").write_bytes(b"synthetic disk contents")
    session = machine / "sessions" / "test"
    session.mkdir(parents=True)
    session.with_name("current").symlink_to("test")
    event = '{"kind":"SRC","step":99,"text":"C6004300 hardware code"}'
    (session / "events.jsonl").write_text(event + "\\n")
    for name in ("console.txt", "operator.log", "trace.log", "boot.out", "events.jsonl"):
        (phase / name).write_text(name + "\\n")
    print(f"[2026-11-30T08:34:00] solstice-qa: the run's directory is {out}", flush=True)
    print("[2026-11-30T08:34:00] == phase 1 LIC ==", flush=True)
    print('[2026-11-30T08:34:00] phase 1: step 1 src "C6004300" reached at 3 s', flush=True)
    print("[2026-11-30T08:34:00] phase 1:   media load tape", flush=True)
    quote = re.search(r'media tape = (".*?")$', source, re.M)
    if quote:
        tape = Path(json.loads(quote[1]))
        if tape.exists():
            tape.write_bytes(b"synthetic guest write")
    if "WAIT_FOR_CANCEL" in source:
        until = time.monotonic() + 10
        while not interrupted and time.monotonic() < until:
            time.sleep(.03)
    failed = interrupted or "REPORT_FAILURE" in source
    verdict = "FAIL" if failed else "PASS"
    why = "INTERRUPTED" if interrupted else "UNEXPECTED SCREEN" if failed else None
    print(f"[2026-11-30T08:34:00] phase 1: {verdict} in 3 s", flush=True)
    if why:
        print("[2026-11-30T08:34:00]   |CPA2055", flush=True)
    (out / "summary.json").write_text(json.dumps({
        "release": "V5R2", "pack": "fixture.pack", "solstice": "solstice synthetic",
        "verdict": verdict, "started": "2026-11-30T08:34:00",
        "phases": [{"phase": 1, "title": "LIC", "verdict": verdict,
                    "failure_kind": why, "failure": why, "wall_s": 3}]
    }))
    (out / "report.html").write_text("<html><p>" + verdict + "</p></html>")
    (out / "junit.xml").write_text("<testsuites/>")
    if "--keep" not in args:
        import shutil
        shutil.rmtree(machine)
    if interrupted:
        break
sys.exit(1 if failed else 0)
'''


def wait_for(test, condition, timeout=8, pump=lambda: None):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        pump()
        result = condition()
        if result:
            return result
        time.sleep(.02)
    test.fail("Timed out waiting for QA fixture")


class QAFixture:
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.checkout = self.root / "emulator tree"
        self.packs = self.checkout / "qa" / "packs"
        self.packs.mkdir(parents=True)
        self.bin = self.checkout / "crates" / "target" / "release"
        self.bin.mkdir(parents=True)
        self.emulator = self.bin / "solstice"
        self.runner = self.bin / "solstice-qa"
        self.emulator.write_text("#!/bin/sh\n[ \"$1\" = --version ] && echo solstice-synthetic\n")
        self.runner.write_text(f"#!{sys.executable}\nUSAGE = {USAGE!r}\nCHASSIS = {CHASSIS!r}\n" + MOCK)
        self.emulator.chmod(0o700)
        self.runner.chmod(0o700)
        self.path = self.packs / "fixture.pack"
        self.path.write_text(BASE, encoding="utf-8")
        self.media_root = self.root / "media"
        self.media_root.mkdir()
        self.disc = self.media_root / 'LIC #再; café "special".iso'
        self.tape = self.media_root / "Archive 盤.tap"
        self.disc.write_bytes(b"disposable optical contents")
        self.tape.write_bytes(b"disposable tape contents")
        self.vm_root = self.root / "vms"
        self.vm_root.mkdir()
        self.state = self.root / "state"

    def request(self, source=BASE, **options):
        params = dict(state=self.state, id=qa.job_id(), pack_path=self.path, source=source,
                      mappings={"lic": str(self.disc), "tape": str(self.tape)},
                      media_root=str(self.media_root), result_root=self.root / "results",
                      capabilities=qa.probe(str(self.emulator), str(self.runner)), build_name="Fixture build")
        params.update(options)
        return qa.Request(**params)

    def run_request(self, request):
        qa.prepare(request)
        qa.launch(request)
        self.addCleanup(self.finish_runner, request.state, request.id)
        return wait_for(self, lambda: self.completed(request.state, request.id))

    @staticmethod
    def completed(state, job_id):
        job = qa.load_job(state / "jobs" / job_id)
        return job if job and job.status.get("finished") else None

    def finish_runner(self, state, job_id):
        job = qa.load_job(state / "jobs" / job_id)
        if job and job.active:
            job.cancel()
            wait_for(self, lambda: self.completed(state, job_id))


class PackTests(QAFixture, unittest.TestCase):
    def test_discovery_deduplicates_aliases_and_keeps_distinct_same_names(self):
        custom = self.root / "custom"
        nested = custom / "nested"
        nested.mkdir(parents=True)
        dupe = custom / self.path.name
        dupe.write_text(BASE.replace("V5R2", "V4R5"))
        alias = custom / "upstream-link.pack"
        alias.symlink_to(self.path)
        os.link(self.path, custom / "hard-link.pack")
        (nested / "additional.pack").write_text(BASE)
        found = pack.discover_packs([str(self.emulator)] * 2, [custom, nested], [alias, dupe])
        self.assertEqual(len(found), 3)
        self.assertEqual([x.path for x in found if x.upstream], [self.path])
        self.assertEqual({p.metadata.release for p in found}, {"V5R2", "V4R5"})
        dupe.write_text(BASE.replace("V5R2", "V7R1"))
        found = pack.discover_packs([str(self.emulator)], [custom])
        self.assertEqual(next(p.metadata.release for p in found if p.path == dupe), "V7R1")

    def test_metadata_and_rewrite_preserve_unknown_statements_comments_and_line_endings(self):
        source = BASE.replace('media lic = "declared/lic.iso.bz2"',
                              'media lic = "declared/lic.iso.bz2" # literal comment')
        source += '\nunsupported future syntax # must remain\n'
        source = source.replace("\n", "\r\n")
        info = pack.inspect(source)
        self.assertEqual(info.release, "V5R2")
        self.assertEqual(info.description, "Disposable QA installation")
        self.assertEqual(info.phases[0].budget, "1h")
        self.assertEqual(info.phases[0].keep, "lic-state")
        self.assertEqual(info.phases[1].steps[0][1], '"CPA2055 # select; media" and not "failure" 2h')
        self.assertEqual(info.required_media(info.phases), {"lic", "tape"})
        updated = pack.execution_source(source, info, {"lic": str(self.disc)})
        self.assertEqual(updated.count("\r\n"), source.count("\r\n"))
        self.assertEqual(pack.inspect(updated).media[0].location, str(self.disc))
        self.assertIn(' # literal comment\r\n', updated)
        self.assertIn("unsupported future syntax # must remain", updated)
        self.assertEqual(pack.execution_source(source, info, {}), source)
        self.assertEqual(self.path.read_text(), BASE)

    def test_native_forms_include_rotary_diskette_generated_dependencies_and_rules(self):
        source = '''release S38-CPF
media tape = "master.aws"
media disk = built from tape
media blank = built blank-diskette 2d-1k
media extra = "reel.tap"
machine --factory-from $tape
on "Request" media load extra
phase 1 "Manual IPL"
  diskette S1 blank
  boot 52 tape
  step "Prompt"
    every 10s media diskette M1 disk
  end stop OPERATOR
'''
        info = pack.inspect(source)
        self.assertEqual(info.required_media(info.phases), {"tape", "disk", "blank", "extra"})
        self.assertEqual(info.diskette_media, {"disk", "blank"})
        self.assertEqual(info.media[1].dependency, "tape")

    def test_resolve_no_basename_guess_and_http_support(self):
        medium = pack.inspect(BASE).media[0]
        (self.media_root / "lic.iso.bz2").touch()
        value, status = pack.resolve_medium(medium, {}, str(self.media_root))
        self.assertIn("declared/lic.iso.bz2", value)
        self.assertEqual(status, "Missing or unreadable file")
        value, status = pack.resolve_medium(medium, {}, "https://host.test/OS media")
        self.assertEqual(value, "https://host.test/OS%20media/declared/lic.iso.bz2")
        self.assertTrue(status.startswith("Remote"))
        self.assertEqual(pack.media_kind("https://host.test/tape.TAP.xz?x=1"), "Tape")
        self.assertEqual(pack.resolve_medium(medium, {"lic": "ftp://host/lic.iso"}, "")[1],
                         "Unsupported URL scheme")


@unittest.skipUnless(sys.platform.startswith("linux"), "Native managed runs use Linux")
class RunnerTests(QAFixture, unittest.TestCase):
    def test_capabilities_missing_version_unsupported_and_validation(self):
        self.assertEqual(qa.runner_for(str(self.emulator)), str(self.runner))
        capabilities = qa.probe(str(self.emulator), str(self.runner))
        self.assertEqual(capabilities.options, qa.OPTIONS)
        missing = qa.probe(str(self.emulator), str(self.bin / "missing"))
        self.assertIn("cargo build --release", missing.error)
        self.assertFalse(missing.run)
        unsupported = replace(capabilities, options=capabilities.options - {"keep"})
        with self.assertRaisesRegex(ValueError, "--keep"):
            qa.prepare(self.request(capabilities=unsupported))
        with self.assertRaisesRegex(ValueError, r"line \d+: unknown pack statement"):
            qa.prepare(self.request(BASE + "unsupported forward construct\n"))
        self.assertFalse(list((self.state / "jobs").iterdir()))

    def test_missing_media_and_unsafe_external_paths_refuse_before_run(self):
        with self.assertRaisesRegex(ValueError, "lic: Missing"):
            qa.prepare(self.request(mappings={}))
        for unsafe in (
            BASE.replace("release V5R2", "release ../other"),
            BASE.replace("keep lic-state", "keep ../../another"),
            BASE.replace("environment = \"hardware\"", 'image_file = "/archive/disk.img"'),
            BASE.replace("--model 810", "--chassis /archive/chassis.toml"),
            BASE.replace('media lic = "declared/lic.iso.bz2"', "media lic = future syntax"),
        ):
            with self.subTest(unsafe=unsafe):
                with self.assertRaisesRegex(ValueError, "Unsafe|unsafe|within|safely map"):
                    qa.prepare(self.request(unsafe))
        self.assertEqual(qa.jobs(self.state), [])

    def test_listener_conflict_phase_dependency_and_retained_input(self):
        with socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            listener.listen()
            port = listener.getsockname()[1]
            text = BASE.replace("--model 810", f"--model 810 --station 0.0=3179-2:{port}")
            with self.assertRaisesRegex(ValueError, str(port)):
                qa.prepare(self.request(text))
        with self.assertRaisesRegex(ValueError, "preceding continued phase"):
            qa.prepare(self.request(phases=(2,)))
        source = BASE.replace('  boot continue\n', '  from lic-state\n  boot A N\n')
        with self.assertRaisesRegex(ValueError, "retained-state directory"):
            qa.prepare(self.request(source, phases=(2,)))
        retained = self.root / "kept"
        machine = retained / "lic-state"
        (machine / "storage").mkdir(parents=True)
        (machine / "chassis.toml").write_text(CHASSIS)
        (machine / "storage" / "disk.hda").write_bytes(b"test")
        with patch.object(core, "port_is_available", return_value=True):
            request = self.request(source, phases=(2,), retained=retained, mappings={})
            qa.prepare(request)
        self.assertIn(str(retained), request.command())
        self.assertIn("--phases", request.command())

    def test_pass_preserves_images_and_results_then_imports(self):
        request = self.request(repeat=2)
        job = self.run_request(request)
        self.assertEqual(job.state, "passed")
        self.assertEqual(job.status["exit_code"], 0)
        self.assertEqual(shlex.split(request.command_text()), job.manifest["command"])
        self.assertEqual(self.path.read_text(), BASE)
        self.assertEqual(self.disc.read_bytes(), b"disposable optical contents")
        self.assertEqual(self.tape.read_bytes(), b"disposable tape contents")
        rewritten = pack.inspect(pack.read_pack(request.execution_pack))
        self.assertEqual(rewritten.media[0].location, str(self.disc))
        private_tape = Path(rewritten.media[1].location)
        self.assertTrue(private_tape.is_relative_to(request.media_dir))
        self.assertNotEqual(private_tape.stat().st_ino, self.tape.stat().st_ino)
        self.assertEqual(private_tape.read_bytes(), b"synthetic guest write")
        history = qa.results(qa.jobs(self.state))
        self.assertEqual(len(history), 2)
        result = history[0]
        self.assertEqual(result.outcome, "passed")
        self.assertTrue({"report.html", "junit.xml", "console.txt", "operator.log", "events.jsonl",
                         "trace.log", "runner.log"}.issubset({p.name for p in result.artifacts()}))
        self.check_import(result, "passed")

    def check_import(self, result, outcome):
        source, = result.retained
        original = source / "storage/disk.hda"
        cache = source / "cache"
        self.assertTrue(cache.is_symlink())
        (cache / "cache-record").write_text("shared")
        existing = self.vm_root / "existing"
        existing.mkdir()
        (existing / "chassis.toml").write_text(CHASSIS)
        with patch.object(core, "port_is_available", return_value=True):
            plan = vm_import.plan_import(source, self.vm_root, f"import-{outcome}")
            target = vm_import.import_vm(plan, qa_provenance=result.provenance(source))
        data = lineage.read(target)
        self.assertEqual(data["qa_run"]["outcome"], outcome)
        self.assertEqual(data["qa_run"]["release"], "V5R2")
        self.assertEqual(data["qa_run"]["run_id"], result.path.name)
        self.assertEqual(data["qa_run"]["emulator"], str(self.emulator))
        self.assertNotIn("target_os400_release", data)
        self.assertNotEqual(core.console_port(core.read_chassis(target)), 2325)
        self.assertFalse((target / "cache").is_symlink())
        self.assertFalse((target / "cache" / "cache-record").exists())
        self.assertEqual((cache / "cache-record").read_text(), "shared")
        (target / "storage/disk.hda").write_bytes(b"changed copy")
        self.assertEqual(original.read_bytes(), b"synthetic disk contents")

    def test_failure_exposes_report_and_importable_partial_machine(self):
        request = self.request(BASE + "# REPORT_FAILURE\n")
        job = self.run_request(request)
        self.assertEqual(job.state, "failed")
        result, = qa.results([job])
        self.assertEqual(result.outcome, "failed")
        self.assertEqual(result.phases[0]["failure"], "UNEXPECTED SCREEN")
        self.check_import(result, "failed")
        external, = qa.results([], [result.path])
        self.assertEqual(external.outcome, "failed")
        self.assertIsNone(external.job)

    def test_opt_out_of_retention_and_mistyped_tape_mapping(self):
        wrong = self.request(mappings={"lic": str(self.tape), "tape": str(self.disc)})
        with self.assertRaisesRegex(ValueError, "filename suffix"):
            qa.prepare(wrong)
        request = self.request(keep=False)
        job = self.run_request(request)
        result, = qa.results([job])
        self.assertEqual(result.outcome, "passed")
        self.assertEqual(result.retained, [])
        self.assertTrue((result.path / "summary.json").exists())
        self.assertEqual(self.tape.read_bytes(), b"disposable tape contents")

    def test_cancellation_reconnect_lock_reports_and_no_forced_stop(self):
        request = self.request(BASE + "# WAIT_FOR_CANCEL\n", repeat=2)
        qa.prepare(request)
        qa.launch(request)
        self.addCleanup(self.finish_runner, request.state, request.id)
        active = wait_for(self, lambda: self.running(request))
        self.assertEqual(qa.latest_job(self.state).id, active.id)
        competing = self.request()
        qa.prepare(competing)
        with self.assertRaisesRegex(ValueError, "already active"):
            qa.launch(competing)
        self.assertFalse(competing.results.exists())
        active.cancel()
        stopped = wait_for(self, lambda: self.completed(self.state, request.id))
        self.assertEqual(stopped.state, "cancelled")
        result, = qa.results([stopped])
        self.assertEqual(result.outcome, "cancelled")
        self.assertEqual(result.phases[0]["failure_kind"], "INTERRUPTED")
        self.assertTrue(result.retained)
        self.assertFalse(qa.latest_job(self.state).active)

    @staticmethod
    def running(request):
        job = qa.latest_job(request.state)
        if job and job.active and "reached at" in qa.tail_text(job.path / "runner.log"):
            return job
        return None

    def test_progress_only_uses_native_records_and_large_log_reads_are_bounded(self):
        path = self.root / "huge.log"
        with path.open("wb") as f:
            f.seek(2 * 1024**3)
            f.write(b"\nlast\n")
        preview = qa.tail_text(path, 100)
        self.assertTrue(preview.endswith("last\n"))
        self.assertLess(len(preview), 200)
        tail = qa.Tail()
        self.assertEqual(tail.read(path, 100), [])
        self.assertEqual(tail.offset, 100)
        path = self.root / "small.log"
        path.write_bytes(b'phase 1: ste')
        tail = qa.Tail()
        self.assertEqual(tail.read(path), [])
        with path.open("ab") as f:
            f.write(b'p 2 src "C6004300" reached at 3 s\n')
        progress = qa.Progress()
        lines = (
            "[2026-11-30T08:34:00] == phase 1 Licensed internal code ==",
            *tail.read(path), "unrelated phrase FAIL",
            "phase 1:   media load os1", "phase 1: FAIL after 3 s: UNEXPECTED SCREEN",
            "  |CPA2055", "phase 2: REFUSED: missing disk",
        )
        for line in lines[:6]:
            progress.feed(line)
        self.assertIn("Licensed internal code", progress.phase)
        self.assertIn("step 2", progress.step)
        self.assertEqual(progress.src, "C6004300")
        self.assertEqual(progress.media, "media load os1")
        self.assertIn("FAIL", progress.outcomes["1"])
        self.assertEqual(progress.screen, ["CPA2055"])
        progress.feed(lines[-1])
        self.assertIn("REFUSED", progress.outcomes["2"])
        self.assertEqual(qa.event_src('{"kind":"SRC_CHANGED","text":"C6004300 activated"}'), "C6004300")
        self.assertFalse(qa.event_src('{"kind":"NOTE","text":"C6004300"}'))


try:
    from PySide6.QtWidgets import QApplication, QFileDialog, QMessageBox
    from PySide6.QtCore import QCoreApplication, QEvent
    import solstice_gui as gui
except ImportError:
    QApplication = None


@unittest.skipUnless(QApplication is not None and sys.platform.startswith("linux"), "PySide6 on Linux")
class WorkspaceTests(QAFixture, unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        super().setUp()
        self.config = self.root / "settings.json"
        settings = core.load_settings(self.config)
        settings.update(vm_root=str(self.vm_root), media_root=str(self.media_root),
                        solstice=str(self.emulator), dialog_prompts={"routine_results": False})
        core.save_settings(self.config, settings)
        self.manager = gui.Manager(self.config)
        self.manager.show_qa_packs()
        self.workspace = self.manager.qa_workspace
        self.addCleanup(self.close_manager)
        self.job_state = qa.state_dir(self.config)
        self.wait(lambda: self.workspace.capabilities and self.workspace.packs)

    def wait(self, condition):
        return wait_for(self, condition, pump=self.app.processEvents)

    def close_manager(self):
        w = self.workspace
        if w.pending_id or w.active_job:
            job = qa.latest_job(self.job_state)
            if job and job.active:
                job.cancel()
                self.wait(lambda: self.completed(self.job_state, job.id))
                self.wait(lambda: not w.active_job)
        self.wait(lambda: not (w.worker or w.scanner or w.history_worker))
        w.editor.document().setModified(False)
        self.manager.close()
        self.manager.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        self.app.processEvents()

    def select_pack(self):
        self.workspace.inventory.selectRow(0)
        self.app.processEvents()

    def test_workspace_independent_search_source_edit_validation_and_themes(self):
        w = self.workspace
        self.assertIsNone(self.manager.selected())
        self.select_pack()
        self.assertTrue(w.editor.isReadOnly())
        self.assertIn("2466", w.overview.toPlainText())
        self.assertIn("512", w.overview.toPlainText())
        self.assertGreater(w.editor.gutter.sizeHint().width(), 0)
        self.assertTrue(w.editor.find_text("CPA2055"))
        w.search.setText("no match")
        self.assertEqual(w.inventory.rowCount(), 0)
        w.search.clear()
        w.origin.setCurrentText("User")
        self.assertEqual(w.inventory.rowCount(), 0)
        w.origin.setCurrentText("All packs")
        for theme in gui.appearance.THEMES:
            self.manager.theme_actions[theme].trigger()
            self.assertFalse(self.manager.actions["QA Packs"].icon().isNull())
            w.highlighter.rehighlight()
        copy = self.root / "editable.pack"
        with patch.object(QFileDialog, "getSaveFileName", return_value=(str(copy), "")):
            w.save_as()
        self.assertFalse(w.editor.isReadOnly())
        self.assertEqual(copy.read_text(), BASE)
        w.editor.appendPlainText("unsupported statement")
        self.assertTrue(w.editor.document().isModified())
        w.validate()
        self.wait(lambda: w.worker is None)
        self.assertIn("unknown pack statement", w.validation.toPlainText())
        self.assertTrue(w.error_line.isEnabled())
        w.goto_error()
        self.assertIn("unsupported statement", w.editor.textCursor().selectedText())
        w.save()
        self.assertFalse(w.editor.document().isModified())
        self.assertIn("unsupported statement", copy.read_text())
        self.assertEqual(self.path.read_text(), BASE)
        prefs = qa.read_json(w.pref_path)
        self.assertIn(str(copy), prefs["imported_packs"])

    def test_active_run_blocks_normal_manager_close_and_can_cancel(self):
        path = self.root / "cancel.pack"
        path.write_text(BASE + "# WAIT_FOR_CANCEL\n")
        w = self.workspace
        w.remember_pack(path)
        w.prefs["mappings"] = {str(path): {
            "lic": {"declared": "declared/lic.iso.bz2", "source": str(self.disc)},
            "tape": {"declared": "declared/master.tap", "source": str(self.tape)},
        }}
        with patch.object(gui, "yes", return_value=True):
            w.prepare_run()
            self.wait(lambda: w.cancel_button.isEnabled() and "reached at" in w.live_log.toPlainText())
            with patch.object(QMessageBox, "information") as close_prompt:
                self.assertFalse(self.manager.close())
            close_prompt.assert_called_once()
            w.close()
            self.assertTrue(qa.latest_job(w.state).active)
            self.manager.show_qa_packs()
            w.cancel_button.click()
        self.wait(lambda: w.result_list and not w.active_job and w.result_list[0].outcome == "cancelled")
        self.assertIn("Cancelled", w.live_status.text())

    def test_run_from_gui_hide_reopen_history_and_import(self):
        w = self.workspace
        self.select_pack()
        w.prefs["mappings"] = {str(self.path): {
            "lic": {"declared": "declared/lic.iso.bz2", "source": str(self.disc)},
            "tape": {"declared": "declared/master.tap", "source": str(self.tape)},
        }}
        w.render_media()
        self.assertTrue(w.keep.isChecked())
        w.copy_command()
        self.assertIn("--keep", self.app.clipboard().text())
        self.assertIn("Available · mapped", [w.media_table.item(row, 3).text()
                                            for row in range(w.media_table.rowCount())])
        with patch.object(gui, "yes", return_value=True):
            w.start_button.click()
        self.wait(lambda: (job := qa.latest_job(w.state)) and job.status.get("finished"))
        w.close()
        self.assertFalse(w.isVisible())
        self.manager.show_qa_packs()
        self.wait(lambda: w.result_list and not w.active_job)
        self.assertEqual(w.result_list[0].outcome, "passed")
        target = w.result_list[0].path
        for i in range(w.history.rowCount()):
            if w.history.item(i, 0).data(gui.Qt.ItemDataRole.UserRole) == str(target):
                w.history.selectRow(i)
                break
        self.assertIn("Phase 1", w.report.toPlainText())
        self.assertTrue(w.import_button.isEnabled())
        with patch.object(self.manager, "review_import") as review:
            w.import_button.click()
        self.assertEqual(review.call_args.args[0], target / "machine")
        self.assertEqual(review.call_args.kwargs["qa_provenance"]["outcome"], "passed")


if __name__ == "__main__":
    unittest.main()
