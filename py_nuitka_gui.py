"""A small, responsive desktop front end for Nuitka."""
import ast
import json
import os
from pathlib import Path
import queue
import shlex
import signal
import subprocess
import sys
import threading
import time
import tokenize
import tkinter as tk
from tkinter import filedialog, messagebox, scrolledtext, ttk
import webbrowser

VERSION = "0.2.0"
MODES = ("Accelerated", "Standalone", "Onefile", "Module")
# flag, friendly name, type/choices, description
OPTION_SPECS = [
    ("--output-filename", "Output filename", str, "Optional name for the compiled result."),
    ("--jobs", "Parallel jobs", "int", "Positive number of compiler jobs; blank uses Nuitka's default."),
    ("--lto", "Link time optimization", ("", "auto", "yes", "no"), "Blank uses Nuitka's default."),
    ("--python-flag", "Python flag", str, "Optional Python runtime flag, for example no_asserts."),
    ("--python-debug", "Debug Python", bool, "Use a debug Python build."),
    ("--experimental", "Experimental feature", str, "Advanced: feature name accepted by your Nuitka version."),
    ("--run", "Run after compilation", bool, "Run the compiled program after a successful build."),
    ("--debugger", "Run in debugger", bool, "Use with Run after compilation."),
    ("--trace-execution", "Trace execution", bool, "Enable execution tracing."),
    ("--profile", "Enable profiling", bool, "Enable profiling in the result."),
    ("--unstripped", "Keep debug information", bool, "Keep symbols in the result."),
    ("--static-libpython", "Static Python library", ("", "auto", "yes", "no"), "Blank uses Nuitka's default."),
    ("--show-memory", "Show memory usage", bool, "Include memory information in the log."),
    ("--remove-output", "Remove intermediate build files", bool, "Remove the build directory after compilation."),
    ("--windows-console-mode", "Windows console", ("", "force", "disable", "attach", "hide"), "Blank uses Nuitka's default; disable is suitable for GUI apps."),
    ("--windows-icon-from-ico", "Windows icon (.ico)", "path", "Optional existing .ico file."),
    ("--windows-uac-admin", "Request administrator access", bool, "Request elevation when the compiled program starts."),
    ("--windows-uac-uiaccess", "Request UI access", bool, "Requires appropriate Windows signing and installation."),
]


class ValidationError(ValueError):
    def __init__(self, field, message):
        super().__init__(message)
        self.field = field


def validate_options(options):
    result = {}
    for flag, _, kind, _ in OPTION_SPECS:
        value = options.get(flag, False if kind is bool else "")
        if kind is bool:
            if type(value) is not bool:
                raise ValidationError(flag, "Expected a checkbox value for " + flag)
        else:
            if not isinstance(value, str):
                raise ValidationError(flag, "Expected text for " + flag)
            value = value.strip()
            if isinstance(kind, tuple) and value not in kind:
                raise ValidationError(flag, "Choose a listed value for " + flag)
            if kind == "int" and value and (not value.isdecimal() or int(value) < 1):
                raise ValidationError(flag, "Parallel jobs must be a positive whole number.")
        result[flag] = value
    return result


def normalize_settings(data):
    """Validate the complete document before changing any widgets; migrate v0.1."""
    if not isinstance(data, dict):
        raise ValueError("Settings must be a JSON object.")
    if data.get("schema_version", 1) not in (1, 2):
        raise ValueError("Unsupported settings schema version.")
    for key in ("file_path", "output_dir"):
        if not isinstance(data.get(key, ""), str):
            raise ValueError(key + " must contain text.")
    options = data.get("options", {})
    if not isinstance(options, dict):
        raise ValueError("Options must be a JSON object.")
    mode = data.get("build_mode")
    if mode is None:
        module = options.get("--module", False)
        standalone = options.get("--standalone", False)
        onefile = options.get("--onefile", False)
        if any(type(v) is not bool for v in (module, standalone, onefile)):
            raise ValueError("Legacy build modes must be checkbox values.")
        if module and (standalone or onefile):
            raise ValueError("Module mode cannot be combined with standalone or onefile.")
        mode = "Module" if module else "Onefile" if onefile else "Standalone" if standalone else "Accelerated"
    if mode not in MODES:
        raise ValueError("Unknown build mode.")
    # Old versions represented static-libpython as a checkbox.
    options = dict(options)
    if type(options.get("--static-libpython")) is bool:
        options["--static-libpython"] = "yes" if options["--static-libpython"] else ""
    return {"schema_version": 2, "file_path": data.get("file_path", ""),
            "output_dir": data.get("output_dir", ""), "build_mode": mode,
            "options": validate_options(options)}


def uses_tkinter(source):
    """Inspect reachable local imports without importing or running project code.

    Dynamic imports and arbitrary installed dependency internals are left to Nuitka.
    """
    source = Path(source).resolve()
    project_root = source.parent
    while (project_root / "__init__.py").is_file():
        project_root = project_root.parent
    roots = (source.parent, project_root)
    pending, visited = [source], set()
    tk_modules = {"tkinter", "Tkinter", "_tkinter", "customtkinter", "ttkbootstrap", "turtle"}

    def enqueue(module):
        parts = module.split(".")
        if not module or any(not part.isidentifier() for part in parts):
            return
        for root in roots:
            # Include package initializers: importing pkg.child also runs pkg.
            for index in range(1, len(parts) + 1):
                base = root.joinpath(*parts[:index])
                initializer = base / "__init__.py"
                if initializer.is_file():
                    pending.append(initializer)
                elif index < len(parts):
                    # Namespace packages can contain local modules too.
                    if not base.is_dir():
                        break
                else:
                    module_file = base.with_suffix(".py")
                    if module_file.is_file():
                        pending.append(module_file)

    while pending:
        path = pending.pop().resolve()
        if path in visited:
            continue
        visited.add(path)
        try:
            with tokenize.open(path) as handle:
                tree = ast.parse(handle.read(), filename=str(path))
        except (OSError, UnicodeError, SyntaxError):
            # Do not mask Nuitka's own source/encoding diagnostics.
            continue
        try:
            package = path.parent.relative_to(project_root).parts
        except ValueError:
            package = ()  # A local module may be a symlink outside the project.
        for node in ast.walk(tree):
            modules = []
            if isinstance(node, ast.Import):
                modules = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom):
                if node.level:
                    if node.level > len(package):
                        continue
                    prefix = package[:len(package) - node.level + 1]
                    module = ".".join((*prefix, *([node.module] if node.module else [])))
                else:
                    module = node.module or ""
                modules = [module] + [".".join(filter(None, (module, alias.name)))
                                      for alias in node.names if alias.name != "*"]
            for module in modules:
                if module.split(".")[0] in tk_modules:
                    return True
                enqueue(module)
    return False


def build_command(settings, executable=None):
    settings = normalize_settings(settings)
    source = Path(settings["file_path"]).expanduser()
    if not settings["file_path"].strip() or source.suffix.lower() != ".py" or not source.is_file():
        raise ValidationError("file_path", "Choose an existing Python (.py) source file.")
    source = source.resolve()
    output = Path(settings["output_dir"]).expanduser() if settings["output_dir"].strip() else source.parent / "output"
    output = output.resolve()
    ancestor = output
    while not ancestor.exists():
        ancestor = ancestor.parent
    if not ancestor.is_dir() or (output.exists() and not output.is_dir()):
        raise ValidationError("output_dir", "Output must be a directory, or a new folder inside a directory.")
    options = settings["options"]
    icon = options["--windows-icon-from-ico"]
    if icon:
        icon_path = Path(icon).expanduser()
        if icon_path.suffix.lower() != ".ico" or not icon_path.is_file():
            raise ValidationError("--windows-icon-from-ico", "Choose an existing .ico file.")
        options["--windows-icon-from-ico"] = str(icon_path.resolve())
    if options["--debugger"] and not options["--run"]:
        raise ValidationError("--debugger", "Enable Run after compilation to use the debugger.")
    if settings["build_mode"] == "Module" and options["--run"]:
        raise ValidationError("--run", "Run after compilation is unavailable for extension modules.")
    filename = options["--output-filename"]
    if filename and ("/" in filename or "\\" in filename or filename in (".", "..")):
        raise ValidationError("--output-filename", "Enter a filename without directories.")
    command = [executable or sys.executable, "-m", "nuitka"]
    mode = settings["build_mode"]
    if mode != "Accelerated":
        command.append("--" + mode.lower())
    for flag, value in options.items():
        if value is True:
            command.append(flag)
        elif isinstance(value, str) and value:
            command.append(flag + "=" + value)
    if uses_tkinter(source):
        command.append("--enable-plugin=tk-inter")
    command.extend(["--output-dir=" + str(output), str(source)])
    return command, output


def format_command(command, windows=None):
    """Windows preview targets cmd.exe; execution always uses an argument list."""
    if (windows if windows is not None else os.name == "nt"):
        return subprocess.list2cmdline(command)
    return shlex.join(command)


class ScrollableLabelFrame(ttk.LabelFrame):
    def __init__(self, parent, **kwargs):
        super().__init__(parent, **kwargs)
        self.canvas = tk.Canvas(self, highlightthickness=0)
        scrollbar = ttk.Scrollbar(self, command=self.canvas.yview)
        self.canvas.configure(yscrollcommand=scrollbar.set)
        scrollbar.pack(side="right", fill="y")
        self.canvas.pack(side="left", fill="both", expand=True)
        self.scrollable_frame = ttk.Frame(self.canvas, padding=10)
        self.window = self.canvas.create_window((0, 0), window=self.scrollable_frame, anchor="nw")
        self.scrollable_frame.bind("<Configure>", lambda e: self.canvas.configure(scrollregion=self.canvas.bbox("all")))
        self.canvas.bind("<Configure>", self.resize)
        self.bind_all("<MouseWheel>", self.wheel, add="+")
        self.bind_all("<Button-4>", self.wheel, add="+")
        self.bind_all("<Button-5>", self.wheel, add="+")

    def resize(self, event):
        self.canvas.itemconfigure(self.window, width=event.width)
        def wrap_labels(parent):
            for child in parent.winfo_children():
                if isinstance(child, ttk.Label):
                    child.configure(wraplength=max(160, event.width - 50))
                elif isinstance(child, ttk.Frame):
                    wrap_labels(child)
        wrap_labels(self.scrollable_frame)

    def wheel(self, event):
        widget = event.widget
        while widget is not None:
            if widget == self:
                delta = -1 if getattr(event, "num", None) == 4 else 1 if getattr(event, "num", None) == 5 else -int(event.delta / 120) if abs(event.delta) >= 120 else -1 if event.delta > 0 else 1
                self.canvas.yview_scroll(delta, "units")
                return "break"
            widget = getattr(widget, "master", None)


class NuitkaGUI:
    def __init__(self, root):
        self.root = root
        root.title("Py Nuitka GUI v" + VERSION)
        root.geometry("600x650")
        root.minsize(600, 600)
        root.protocol("WM_DELETE_WINDOW", self.close)
        self.queue = queue.Queue()
        self.cancel_event = threading.Event()
        self.running = False
        self.closing = False
        self.started = 0
        self.completed_output = None
        self.widgets = {}
        self.errors = {}
        self.options = {}
        self.file_path = tk.StringVar()
        self.output_dir = tk.StringVar()
        self.build_mode = tk.StringVar(value="Standalone")
        self.status = tk.StringVar(value="Ready")
        self.elapsed = tk.StringVar(value="Elapsed: 00:00")
        self.auto_scroll = tk.BooleanVar(value=True)
        self.advanced = tk.BooleanVar(value=False)
        self.create_menu()
        main = ttk.Frame(root, padding=8)
        main.pack(fill="both", expand=True)
        project = ttk.LabelFrame(main, text="Project", padding=6)
        project.pack(fill="x")
        project.columnconfigure(1, weight=1)
        self.path_row(project, 0, "Python source", "file_path", self.file_path, self.browse_file)
        self.path_row(project, 2, "Output folder", "output_dir", self.output_dir, self.browse_output)
        ttk.Label(project, text="Blank: output folder beside the source.", wraplength=350).grid(row=4, column=1, sticky="w")
        ttk.Label(project, text="Build mode").grid(row=5, column=0, sticky="w", padx=(0, 10), pady=6)
        ttk.Combobox(project, textvariable=self.build_mode, values=MODES, state="readonly").grid(row=5, column=1, sticky="ew", pady=6)
        ttk.Label(project, text="Standalone: distributable folder · Onefile: single executable · Module: Python extension", wraplength=540).grid(row=6, column=0, columnspan=3, sticky="w")
        actions = ttk.Frame(main)
        actions.pack(fill="x", pady=6)
        self.compile_button = ttk.Button(actions, text="Compile", command=self.confirm_compilation)
        self.compile_button.pack(side="left")
        self.cancel_button = ttk.Button(actions, text="Cancel", command=self.cancel, state="disabled")
        self.cancel_button.pack(side="left", padx=6)
        ttk.Button(actions, text="Preview Command", command=self.display_commands).pack(side="left")
        self.open_button = ttk.Button(actions, text="Open Output Folder", command=self.open_output, state="disabled")
        self.open_button.pack(side="right")
        status_row = ttk.Frame(main)
        status_row.pack(fill="x")
        ttk.Label(status_row, textvariable=self.status, width=1, anchor="w").pack(side="left", fill="x", expand=True)
        ttk.Label(status_row, textvariable=self.elapsed).pack(side="right")
        self.progress = ttk.Progressbar(main, mode="indeterminate")
        self.progress.pack(fill="x", pady=(4, 8))
        panes = ttk.Panedwindow(main, orient="vertical")
        panes.pack(fill="both", expand=True)
        configuration = ttk.Frame(panes)
        panes.add(configuration, weight=1)
        ttk.Checkbutton(configuration, text="Show advanced options", variable=self.advanced, command=self.toggle_advanced).pack(anchor="w")
        self.option_frame = ScrollableLabelFrame(configuration, text="Build options")
        self.option_frame.pack(fill="both", expand=True)
        frame = self.option_frame.scrollable_frame
        frame.columnconfigure(0, weight=1)
        self.advanced_rows = []
        row = 0
        for index, (flag, label, kind, description) in enumerate(OPTION_SPECS):
            var = tk.BooleanVar(value=False) if kind is bool else tk.StringVar()
            self.options[flag] = var
            group = ttk.Frame(frame)
            group.columnconfigure(0, weight=1)
            group.grid(row=row, column=0, sticky="ew", pady=4)
            if index > 0:
                self.advanced_rows.append(group)
            if kind is bool:
                widget = ttk.Checkbutton(group, text=label, variable=var)
                widget.grid(row=0, column=0, sticky="w")
            else:
                ttk.Label(group, text=label).grid(row=0, column=0, sticky="w")
                widget = ttk.Combobox(group, textvariable=var, values=kind, state="readonly") if isinstance(kind, tuple) else ttk.Entry(group, textvariable=var)
                widget.grid(row=1, column=0, sticky="ew")
                if kind == "path":
                    ttk.Button(group, text="Browse…", command=self.browse_icon).grid(row=1, column=1, padx=6)
            self.widgets[flag] = widget
            ttk.Label(group, text=description, wraplength=560, foreground="#555555").grid(row=2, column=0, columnspan=2, sticky="w")
            error = ttk.Label(group, foreground="#ad2020", wraplength=560)
            error.grid(row=3, column=0, sticky="w")
            error.grid_remove()
            self.errors[flag] = error
            row += 1
        self.toggle_advanced()
        logs = ttk.LabelFrame(panes, text="Build log", padding=6)
        panes.add(logs, weight=2)
        toolbar = ttk.Frame(logs)
        toolbar.pack(fill="x")
        ttk.Button(toolbar, text="Copy Log", command=self.copy_log).pack(side="left")
        ttk.Button(toolbar, text="Save Log…", command=self.save_log).pack(side="left", padx=6)
        ttk.Checkbutton(toolbar, text="Auto-scroll", variable=self.auto_scroll).pack(side="right")
        self.output_text = scrolledtext.ScrolledText(logs, height=7, wrap="word", state="disabled", font=("Consolas", 10))
        self.output_text.pack(fill="both", expand=True, pady=(6, 0))
        self.output_text.tag_configure("error", foreground="#b02020")
        self.output_text.tag_configure("success", foreground="#16733b")
        root.after(100, self.process_queue)

    def create_menu(self):
        menu = tk.Menu(self.root)
        self.root.configure(menu=menu)
        file_menu = tk.Menu(menu, tearoff=False)
        menu.add_cascade(label="File", menu=file_menu)
        file_menu.add_command(label="Save Settings…", command=self.save_settings)
        file_menu.add_command(label="Load Settings…", command=self.load_settings)
        file_menu.add_command(label="Reset to Defaults", command=self.reset_defaults)
        file_menu.add_separator()
        file_menu.add_command(label="Exit", command=self.close)
        help_menu = tk.Menu(menu, tearoff=False)
        menu.add_cascade(label="Help", menu=help_menu)
        help_menu.add_command(label="Nuitka Documentation", command=lambda: webbrowser.open("https://nuitka.net/user-documentation/user-manual.html"))
        help_menu.add_command(label="About", command=lambda: messagebox.showinfo("About", "Py Nuitka GUI v" + VERSION + "\nSupported OS: Windows 10 / 11\nCreated by non-npc\nGPL licensed", parent=self.root))

    def path_row(self, frame, row, label, key, variable, callback):
        ttk.Label(frame, text=label).grid(row=row, column=0, sticky="w", padx=(0, 10))
        entry = ttk.Entry(frame, textvariable=variable)
        entry.grid(row=row, column=1, sticky="ew", pady=3)
        ttk.Button(frame, text="Browse…", command=callback).grid(row=row, column=2, padx=(8, 0))
        error = ttk.Label(frame, foreground="#ad2020", wraplength=500)
        error.grid(row=row + 1, column=1, sticky="w")
        error.grid_remove()
        self.widgets[key], self.errors[key] = entry, error

    def toggle_advanced(self):
        for widget in self.advanced_rows:
            widget.grid() if self.advanced.get() else widget.grid_remove()

    def browse_file(self):
        path = filedialog.askopenfilename(parent=self.root, filetypes=[("Python source", "*.py")])
        if path:
            self.file_path.set(os.path.normpath(path))

    def browse_output(self):
        path = filedialog.askdirectory(parent=self.root, mustexist=False)
        if path:
            self.output_dir.set(os.path.normpath(path))

    def browse_icon(self):
        path = filedialog.askopenfilename(parent=self.root, filetypes=[("Windows icon", "*.ico")])
        if path:
            self.options["--windows-icon-from-ico"].set(os.path.normpath(path))

    def settings(self):
        return {"schema_version": 2, "app_version": VERSION, "file_path": self.file_path.get(),
                "output_dir": self.output_dir.get(), "build_mode": self.build_mode.get(),
                "options": {flag: var.get() for flag, var in self.options.items()}}

    def apply_settings(self, settings):
        self.file_path.set(settings["file_path"])
        self.output_dir.set(settings["output_dir"])
        self.build_mode.set(settings["build_mode"])
        for flag, value in settings["options"].items():
            self.options[flag].set(value)
        for error in self.errors.values():
            error.configure(text="")
            error.grid_remove()

    def save_settings(self):
        path = filedialog.asksaveasfilename(parent=self.root, defaultextension=".json", initialfile="project-settings.json", filetypes=[("JSON", "*.json")])
        if path:
            try:
                data = self.settings()
                normalize_settings(data)
                Path(path).write_text(json.dumps(data, indent=2), encoding="utf-8")
                self.status.set("Settings saved")
            except (OSError, ValueError) as exc:
                messagebox.showerror("Cannot save settings", str(exc), parent=self.root)

    def load_settings(self):
        path = filedialog.askopenfilename(parent=self.root, filetypes=[("JSON", "*.json")])
        if path:
            try:
                settings = normalize_settings(json.loads(Path(path).read_text(encoding="utf-8-sig")))
                self.apply_settings(settings)
                self.status.set("Settings loaded")
            except (OSError, ValueError) as exc:
                messagebox.showerror("Cannot load settings", str(exc), parent=self.root)

    def reset_defaults(self):
        self.apply_settings(normalize_settings({"build_mode": "Standalone"}))
        self.status.set("Defaults restored")

    def validated_command(self):
        for label in self.errors.values():
            label.configure(text="")
            label.grid_remove()
        try:
            return build_command(self.settings())
        except ValidationError as exc:
            self.errors[exc.field].configure(text=str(exc))
            self.errors[exc.field].grid()
            if exc.field.startswith("--"):
                self.advanced.set(True)
                self.toggle_advanced()
                self.option_frame.canvas.update_idletasks()
                widget = self.widgets[exc.field]
                group = widget.master
                height = max(1, self.option_frame.scrollable_frame.winfo_height())
                self.option_frame.canvas.yview_moveto(group.winfo_y() / height)
            self.widgets[exc.field].focus_set()
            self.status.set(str(exc))
            return None

    def display_commands(self):
        result = self.validated_command()
        if result is None:
            return
        command, _ = result
        popup = tk.Toplevel(self.root)
        popup.title("Command preview")
        popup.geometry("740x280")
        ttk.Label(popup, text="Shell: cmd.exe" if os.name == "nt" else "Shell: POSIX shell").pack(anchor="w", padx=10, pady=5)
        text = scrolledtext.ScrolledText(popup, wrap="word", height=7)
        text.pack(fill="both", expand=True, padx=10)
        rendered = format_command(command)
        text.insert("1.0", rendered)
        text.configure(state="disabled")
        ttk.Button(popup, text="Copy Command", command=lambda: self.copy_text(rendered)).pack(pady=10)

    def confirm_compilation(self):
        if self.running:
            return
        result = self.validated_command()
        if result is None:
            return
        command, output = result
        if messagebox.askokcancel("Compile", "Execute this command?\n\n" + format_command(command) + "\n\nOutput: " + str(output), parent=self.root):
            self.start_compilation(command, output)

    def start_compilation(self, command, output):
        self.running = True
        self.cancel_event.clear()
        self.started = time.monotonic()
        self.elapsed.set("Elapsed: 00:00")
        self.completed_output = None
        self.compile_button.configure(state="disabled")
        self.cancel_button.configure(state="normal")
        self.open_button.configure(state="disabled")
        self.output_text.configure(state="normal")
        self.output_text.delete("1.0", "end")
        self.output_text.configure(state="disabled")
        self.progress.configure(mode="indeterminate", value=0)
        self.progress.start(15)
        self.status.set("Starting compiler…")
        threading.Thread(target=self.compile, args=(command, output), daemon=True).start()

    def compile(self, command, output):
        """Worker owns the process; all Tk operations happen in process_queue."""
        process = None
        finished = threading.Event()
        result, code = "failed", None
        self.queue.put(("log", "Executing: " + format_command(command) + "\n\n"))
        try:
            output.mkdir(parents=True, exist_ok=True)
            kwargs = {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP} if os.name == "nt" else {"start_new_session": True}
            process = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                       stdin=subprocess.DEVNULL, text=True, encoding="utf-8", errors="replace",
                                       env={**os.environ, "PYTHONIOENCODING": "utf-8", "PYTHONUNBUFFERED": "1"}, **kwargs)

            def watch_cancel():
                while not finished.wait(0.1):
                    if self.cancel_event.is_set():
                        try:
                            if os.name == "nt":
                                stopped = subprocess.run(["taskkill", "/PID", str(process.pid), "/T", "/F"], capture_output=True, timeout=15,
                                                         creationflags=subprocess.CREATE_NO_WINDOW)
                                if stopped.returncode and process.poll() is None:
                                    process.kill()
                            else:
                                os.killpg(process.pid, signal.SIGKILL)
                        except (OSError, subprocess.SubprocessError) as exc:
                            self.queue.put(("log", "Cancellation warning: " + str(exc) + "\n"))
                            if process.poll() is None:
                                process.kill()
                        return

            watcher = threading.Thread(target=watch_cancel, daemon=True)
            watcher.start()
            for line in process.stdout:
                self.queue.put(("log", line))
            code = process.wait()
            result = "cancelled" if self.cancel_event.is_set() else "successful" if code == 0 else "failed"
        except Exception as exc:
            self.queue.put(("log", "Error: " + str(exc) + "\n"))
            if process is not None and process.poll() is None:
                process.kill()
                process.wait()
        finally:
            finished.set()
            if process is not None and process.stdout is not None:
                process.stdout.close()
            self.queue.put(("done", (result, code, output)))

    def cancel(self):
        if self.running:
            self.cancel_event.set()
            self.cancel_button.configure(state="disabled")
            self.status.set("Cancelling build…")

    def append_log(self, text):
        lower = text.lower()
        tag = "error" if any(word in lower for word in ("error", "failed", "traceback")) else "success" if "successful" in lower else ""
        self.output_text.configure(state="normal")
        self.output_text.insert("end", text, tag)
        if self.auto_scroll.get():
            self.output_text.see("end")
        self.output_text.configure(state="disabled")
        if self.running and not self.cancel_event.is_set() and text.startswith("Nuitka"):
            self.status.set(text.strip()[:140])

    def process_queue(self):
        # Bound each batch so large compiler logs cannot starve Tk's event loop.
        for _ in range(200):
            try:
                kind, payload = self.queue.get_nowait()
            except queue.Empty:
                break
            if kind == "log":
                self.append_log(payload)
            else:
                result, code, output = payload
                self.running = False
                self.progress.stop()
                self.progress.configure(mode="determinate", value=100 if result == "successful" else 0)
                self.compile_button.configure(state="normal")
                self.cancel_button.configure(state="disabled")
                self.status.set("Compilation " + result + (" (exit code " + str(code) + ")" if result == "failed" and code is not None else ""))
                self.append_log("\n" + self.status.get() + ".\n")
                if result == "successful":
                    self.completed_output = output
                    self.open_button.configure(state="normal")
                if self.closing:
                    self.root.destroy()
                    return
        if self.running:
            seconds = int(time.monotonic() - self.started)
            self.elapsed.set(f"Elapsed: {seconds // 60:02d}:{seconds % 60:02d}")
        self.root.after(100, self.process_queue)

    def copy_text(self, text):
        self.root.clipboard_clear()
        self.root.clipboard_append(text)

    def copy_log(self):
        self.copy_text(self.output_text.get("1.0", "end-1c"))

    def save_log(self):
        path = filedialog.asksaveasfilename(parent=self.root, defaultextension=".log", filetypes=[("Log", "*.log"), ("Text", "*.txt")])
        if path:
            try:
                Path(path).write_text(self.output_text.get("1.0", "end-1c"), encoding="utf-8")
            except OSError as exc:
                messagebox.showerror("Cannot save log", str(exc), parent=self.root)

    def open_output(self):
        if self.completed_output:
            try:
                os.startfile(str(self.completed_output))
            except OSError as exc:
                messagebox.showerror("Cannot open output folder", str(exc), parent=self.root)

    def close(self):
        if self.running:
            if not messagebox.askyesno("Build running", "Cancel the build and close the application?", parent=self.root):
                return
            self.closing = True
            self.cancel()
        else:
            self.root.destroy()


if __name__ == "__main__":
    root = tk.Tk()
    app = NuitkaGUI(root)
    root.mainloop()
