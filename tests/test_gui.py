import json
from pathlib import Path
import queue
import subprocess
import sys
import tempfile
import threading
import time
import tkinter as tk
import unittest
from unittest.mock import patch

from py_nuitka_gui import (NuitkaGUI, MODES, ValidationError, build_command,
                           format_command, normalize_settings, uses_tkinter)


class CommandTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="nuitka tests ")
        self.addCleanup(self.temp.cleanup)
        self.source = Path(self.temp.name).resolve() / "my app.py"
        self.source.write_text("print('hello')", encoding="utf-8")
        self.settings = {"file_path": str(self.source), "build_mode": "Standalone"}

    def test_modes_and_default_output(self):
        for mode in MODES:
            command, output = build_command({**self.settings, "build_mode": mode})
            self.assertEqual(output, self.source.parent / "output")
            self.assertFalse(output.exists())
            flags = [flag for flag in command if flag in ("--module", "--standalone", "--onefile")]
            self.assertEqual(flags, [] if mode == "Accelerated" else ["--" + mode.lower()])
            self.assertEqual(command[-1], str(self.source))

    def test_validation(self):
        for options in ({"--jobs": "0"}, {"--jobs": "1.5"}, {"--lto": "bad"},
                        {"--windows-icon-from-ico": "missing.ico"}, {"--debugger": True},
                        {"--output-filename": "../bad"}):
            with self.subTest(options=options), self.assertRaises(ValidationError):
                build_command({**self.settings, "options": options})
        with self.assertRaises(ValidationError):
            build_command({**self.settings, "file_path": ""})
        with self.assertRaises(ValidationError):
            build_command({**self.settings, "output_dir": str(self.source)})
        with self.assertRaises(ValidationError):
            build_command({**self.settings, "build_mode": "Module", "options": {"--run": True}})

    def test_quoting(self):
        command, _ = build_command(self.settings)
        self.assertEqual(format_command(command, windows=True), subprocess.list2cmdline(command))
        import shlex
        self.assertEqual(shlex.split(format_command(command, windows=False)), command)
        self.assertIn('"' + str(self.source) + '"', format_command(command, windows=True))

    def test_tkinter_detection(self):
        for content in ("import tkinter as tk", "from tkinter import ttk", "import tkinter.ttk",
                        "import customtkinter", "import ttkbootstrap", "import turtle"):
            with self.subTest(content=content):
                self.source.write_text(content, encoding="utf-8")
                command, _ = build_command(self.settings)
                self.assertEqual(command.count("--enable-plugin=tk-inter"), 1)
        for content in ("# import tkinter\nprint('tkinter')", "import json", "print('hi')"):
            self.source.write_text(content, encoding="utf-8")
            command, _ = build_command({**self.settings, "options": {"--enable-plugin=tk-inter": True}})
            self.assertNotIn("--enable-plugin=tk-inter", command)

    def test_local_import_graph(self):
        folder = self.source.parent
        package = folder / "ui"
        package.mkdir()
        (package / "__init__.py").write_text("from . import window")
        (package / "window.py").write_text("import helper\nfrom tkinter import ttk")
        (folder / "helper.py").write_text("import ui")  # Import cycle.
        self.source.write_text("import ui.window")
        self.assertTrue(uses_tkinter(self.source))
        self.assertTrue(uses_tkinter(package / "__init__.py"))
        (package / "window.py").write_text("import helper")
        (folder / "unrelated.py").write_text("import tkinter")
        self.assertFalse(uses_tkinter(self.source))
        # Relative subpackage imports and package initializers are followed.
        sub = package / "sub"
        sub.mkdir()
        (sub / "__init__.py").write_text("from .. import widgets")
        (package / "widgets.py").write_text("import tkinter")
        (package / "window.py").write_text("from .sub import missing")
        self.assertTrue(uses_tkinter(self.source))
        # Scanning must never execute user code.
        self.source.write_text("raise RuntimeError('must not execute')\nimport tkinter")
        self.assertTrue(uses_tkinter(self.source))

    def test_settings_migration(self):
        settings = normalize_settings({"options": {"--onefile": True, "--standalone": True, "--static-libpython": True}})
        self.assertEqual(settings["build_mode"], "Onefile")
        self.assertEqual(settings["options"]["--static-libpython"], "yes")
        self.assertEqual(normalize_settings(settings), settings)
        for data in ([], {"options": []}, {"file_path": 3}, {"options": {"--run": "yes"}},
                     {"build_mode": "bad"}, {"schema_version": 99},
                     {"options": {"--module": True, "--onefile": True}}):
            with self.subTest(data=data), self.assertRaises(ValueError):
                normalize_settings(data)


class LauncherTests(unittest.TestCase):
    @unittest.skipUnless(sys.platform == "win32", "Windows batch launcher")
    def test_launch_from_another_directory(self):
        with tempfile.TemporaryDirectory(prefix="launcher test ") as directory:
            folder = Path(directory).resolve()
            (folder / "run.bat").write_bytes(Path("run.bat").read_bytes())
            (folder / "py_nuitka_gui.py").write_text(
                "from pathlib import Path; Path('launched.txt').write_text(str(Path.cwd()))",
                encoding="utf-8")
            result = subprocess.run(["cmd.exe", "/c", str(folder / "run.bat")],
                                    cwd=folder.parent, capture_output=True, text=True, timeout=15)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertEqual((folder / "launched.txt").read_text(), str(folder))


class WorkerTests(unittest.TestCase):
    def worker(self):
        app = NuitkaGUI.__new__(NuitkaGUI)
        app.queue = queue.Queue()
        app.cancel_event = threading.Event()
        return app

    def test_success_and_failure(self):
        with tempfile.TemporaryDirectory() as directory:
            for code, expected in ((0, "successful"), (3, "failed")):
                app = self.worker()
                app.compile([sys.executable, "-c", f"print('hello'); raise SystemExit({code})"], Path(directory))
                events = list(app.queue.queue)
                self.assertTrue(any("hello" in str(payload) for kind, payload in events if kind == "log"))
                self.assertEqual(events[-1][1][:2], (expected, code))

    def test_launch_error_completes(self):
        app = self.worker()
        with tempfile.TemporaryDirectory() as directory:
            app.compile([str(Path(directory) / "missing.exe")], Path(directory))
        self.assertEqual(list(app.queue.queue)[-1][1][0], "failed")

    def test_cancel(self):
        app = self.worker()
        with tempfile.TemporaryDirectory() as directory:
            thread = threading.Thread(target=app.compile, args=([sys.executable, "-u", "-c", "import time; print('started', flush=True); time.sleep(60)"], Path(directory)))
            thread.start()
            deadline = time.monotonic() + 10
            while time.monotonic() < deadline:
                kind, payload = app.queue.get(timeout=10)
                if kind == "log" and payload.startswith("started"):
                    break
            app.cancel_event.set()
            thread.join(timeout=20)
            self.assertFalse(thread.is_alive())
            self.assertEqual(list(app.queue.queue)[-1][1][0], "cancelled")


class WidgetTests(unittest.TestCase):
    def setUp(self):
        self.root = tk.Tk()
        self.root.withdraw()
        self.app = NuitkaGUI(self.root)
        self.addCleanup(self.root.destroy)

    def test_defaults_and_done_states(self):
        self.assertEqual(self.app.build_mode.get(), "Standalone")
        self.app.options["--jobs"].set("2")
        self.app.reset_defaults()
        self.assertEqual(self.app.options["--jobs"].get(), "")
        for result in ("successful", "failed", "cancelled"):
            self.app.running = True
            self.app.queue.put(("done", (result, 0, Path.cwd())))
            self.app.process_queue()
            self.assertFalse(self.app.running)
            self.assertEqual(str(self.app.compile_button["state"]), "normal")
            self.assertIn(result, self.app.status.get())

    def test_invalid_load_does_not_modify_form(self):
        self.app.file_path.set("keep.py")
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "bad.json"
            path.write_text(json.dumps({"file_path": "replace.py", "options": {"--run": "invalid"}}))
            with patch("py_nuitka_gui.filedialog.askopenfilename", return_value=str(path)), patch("py_nuitka_gui.messagebox.showerror") as error:
                self.app.load_settings()
            error.assert_called_once()
            self.assertEqual(self.app.file_path.get(), "keep.py")


if __name__ == "__main__":
    unittest.main()
