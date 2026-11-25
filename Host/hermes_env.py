"""Scoped environment for the materialized Hermes runtime."""
from __future__ import annotations

import os


def state_directory(component, target):
    return target.parents[1] / "States/System" / ("Temporal" if component == "temporal" else "Hermes")


def hermes_environment(target):
    state = state_directory("hermes", target)
    # Deliberately do not inherit provider credentials, Python/uv overrides or user config.
    env = {key: os.environ[key] for key in ("PATH", "LANG", "LC_ALL", "TMPDIR", "SYSTEMROOT") if key in os.environ}
    env["PATH"] = str(target / "no-system-packages") + os.pathsep + env.get("PATH", os.defpath)
    env.update({
        "HOME": str(state / "private-home"),
        "HERMES_HOME": str(state),
        "HERMES_RUNTIME_DIR": str(target / "tools"),
        "XDG_CACHE_HOME": str(target / "cache"),
        "XDG_CONFIG_HOME": str(state / "private-home/.config"),
        "XDG_DATA_HOME": str(state / "private-home/.local/share"),
        "UV_CACHE_DIR": str(target / "cache/uv"),
        "UV_PYTHON_INSTALL_DIR": str(target / "bootstrap-python"),
        "UV_PYTHON_BIN_DIR": str(state / "private-home/bin"),
        "UV_NO_CONFIG": "1",
        "NPM_CONFIG_CACHE": str(target / "cache/npm"),
        "NPM_CONFIG_USERCONFIG": str(state / "private-home/.npmrc"),
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_GLOBAL": os.devnull,
        "PYTHONNOUSERSITE": "1",
        "PYTHONDONTWRITEBYTECODE": "1",
    })
    return env
