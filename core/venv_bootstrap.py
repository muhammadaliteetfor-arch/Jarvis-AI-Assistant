"""Stdlib-only helper to relaunch entrypoints inside the workspace .venv Python 3.13 environment."""
from __future__ import annotations

import os
import subprocess
import sys
from typing import Optional


def ensure_project_venv(entry_file: str, module_name: Optional[str] = None) -> None:
    """Re-execute under the local .venv/venv interpreter when launched with a global Python."""
    bootstrapped = os.environ.pop("JARVIS_VENV_BOOTSTRAPPED", None) == "1"
    if bootstrapped or getattr(sys, "frozen", False):
        return

    entry_abs = os.path.abspath(entry_file)
    base_dir = os.path.dirname(entry_abs)
    use_pythonw = os.path.basename(sys.executable).lower().startswith("pythonw")
    if os.name == "nt":
        exe_names = ("pythonw.exe", "python.exe") if use_pythonw else ("python.exe",)
        scripts_dir = "Scripts"
    else:
        exe_names = ("python",)
        scripts_dir = "bin"

    for venv_name in (".venv", "venv"):
        venv_dir = os.path.join(base_dir, venv_name)
        try:
            if os.path.normcase(os.path.realpath(sys.prefix)) == os.path.normcase(os.path.realpath(venv_dir)):
                return
        except OSError:
            pass
        for exe_name in exe_names:
            venv_py = os.path.join(venv_dir, scripts_dir, exe_name)
            if os.path.isfile(venv_py):
                env = os.environ.copy()
                env["JARVIS_VENV_BOOTSTRAPPED"] = "1"
                cmd = [venv_py]
                unbuffered = bool(os.environ.get("PYTHONUNBUFFERED")) or bool(
                    getattr(sys.stdout, "write_through", False)
                )
                if unbuffered:
                    env["PYTHONUNBUFFERED"] = "1"
                    cmd.append("-u")
                if module_name:
                    cmd.extend(["-m", module_name])
                else:
                    cmd.append(entry_abs)
                cmd.extend(sys.argv[1:])
                raise SystemExit(subprocess.call(cmd, env=env))
