# Py Nuitka GUI

![Version 0.2.0](https://img.shields.io/badge/version-0.2.0-blue) ![Windows 10](https://img.shields.io/badge/Windows-10-0078D6) ![Windows 11](https://img.shields.io/badge/Windows-11-0078D6)

Configure Nuitka builds and compile Python scripts from a desktop interface.

![Py Nuitka GUI screenshot (v0.1)](screenshot.png)

*Screenshot of v0.1; v0.2 includes the improvements described below.*

## Requirements

- Supported operating systems: Windows 10 and Windows 11.
- Python 3.10 or newer with Tkinter. Use a Python version supported by your installed Nuitka release.
- Nuitka and its required native compiler/toolchain. Nuitka may require additional downloads for your project.

## Installation and launch

1. Install Python with Tcl/Tk support and make Python available through `py` or `python`.
2. Install dependencies in the Python environment you will use:
   ```powershell
   py -3 -m pip install -r requirements.txt
   ```
If the `py` launcher is unavailable, use `python -m pip install -r requirements.txt` instead.

3. Double-click **run.bat** to launch the GUI. It works from another working directory, uses the Windows `py` launcher, falling back to `python` on PATH. It does not install dependencies automatically. Launch errors remain visible in its console.

You can also run `python py_nuitka_gui.py` from the project folder. The GUI invokes Nuitka with the same Python interpreter used to launch it.

## Building a project

1. Choose an existing `.py` source file.
2. Choose an output folder, or leave it blank to use `output` beside the source. New output folders are created when the build starts.
3. Choose a build mode:

   | Mode | Result |
   | --- | --- |
   | Accelerated | Executable that still depends on the Python environment |
   | Standalone | Distributable folder containing the executable and dependencies |
   | Onefile | A single executable bundling the application |
   | Module | A Python extension module |

4. Tkinter support is detected automatically from imports in the source and reachable local modules, including package initializers and relative imports. The Tkinter Nuitka plugin is enabled when detected; no checkbox is needed. Known Tkinter wrappers (`customtkinter`, `ttkbootstrap`, and `turtle`) are recognized too. Detection does not execute your code or inspect arbitrary installed dependency internals; dynamic imports may need the plugin added to a copied command. Expand **Show advanced options** for compiler jobs, optimization, Windows console behavior, icons, and diagnostic settings. Blank optional fields use Nuitka defaults.
5. Use **Preview Command** to inspect and copy the command. On Windows the preview targets **cmd.exe**; actual builds use a subprocess argument list.
6. Click **Compile** and review the confirmation. The activity bar shows that the compiler is running; it does not estimate a percentage. The status line shows compiler messages and elapsed time.
7. Use **Cancel** to terminate the running build and its compiler processes. Closing during a build offers cancellation and waits for cleanup. Cancelled or failed builds may leave partial output.
8. After a successful build, use **Open Output Folder**. The output folder belongs to the build that completed, even if you subsequently edit the form.

The options and log panels have a draggable divider. Options support mouse-wheel scrolling. The log includes error highlighting, **Copy Log**, **Save Log**, and an **Auto-scroll** toggle. Settings can be edited while a build runs; those edits apply to the next build.

**Run after compilation** keeps the build session active until the launched application exits. Module builds cannot use it. **Run in debugger** requires Run after compilation.

## Settings

Use **File → Save Settings** or **Load Settings** for JSON project profiles. Version 0.2.0 writes schema version 2 and can load version 0.1 profiles, including conversion of legacy mode checkboxes and static-library settings. Invalid settings are rejected before changing the form. Missing options reset to defaults; unknown options are ignored. Invalid combinations of legacy module and executable modes are rejected.

**File → Reset to Defaults** clears paths and options and selects Standalone mode. Missing paths in a loaded profile are validated when previewing or compiling.

## Troubleshooting

- Missing Nuitka: install requirements using the interpreter selected by the launcher.
- A native compiler or dependency download is required: copy the preview command and run it in cmd.exe to complete interactive setup, then retry. The GUI supplies no interactive stdin to compiler processes.
- Invalid fields: see the inline error; the GUI focuses the affected field and reveals advanced options when needed.
- Compiler failures: save the log and check the exit code in the status line. Option availability depends on the Nuitka version and toolchain.

See the [Nuitka user manual](https://nuitka.net/user-documentation/user-manual.html) for packaging dependencies, compiler setup, signing, and option details.

## Changes in 0.2.0

- Version and Windows support badges beneath the README title.
- Compact 600×650 default window with no in-app heading or badges, resizable options/log panels, persistent project controls, and collapsed advanced settings.
- Single build-mode selector, constrained choices, inline validation, and automatic Tkinter plugin selection.
- Thread-safe build feedback, elapsed time, cancellation, and close-time cleanup.
- Shared command generation and shell-formatted preview.
- Copyable/exportable logs and an output-folder shortcut.
- Validated settings loading, legacy profile migration, and reset defaults.
- Double-click Windows launcher (`run.bat`).

## Development

Run focused checks with `python -m unittest discover -s tests -v`. These include Tk widget checks and require a working Tk installation/display. No test invokes Nuitka or compiles a project.

## License and acknowledgments

GPL licensed; see [LICENSE](LICENSE). Created by non-npc. Built with [Nuitka](https://nuitka.net/) and Python's Tkinter.
