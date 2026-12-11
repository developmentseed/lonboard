"""The height of a map in JupyterLab, in the output of a cell and in a sidecar."""

from __future__ import annotations

import json
import secrets
import socket
import subprocess
import sys
import time
import urllib.request
from dataclasses import dataclass
from typing import TYPE_CHECKING

import pytest

from lonboard._environment import DEFAULT_HEIGHT

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

    from playwright.sync_api import Page

# A map with no layer and no basemap, so that the tests need no network.
MAP = """\
from lonboard import Map

m = Map([], basemap=None)
"""

SHOW_IN_SIDECAR = """\
from sidecar import Sidecar

with Sidecar(title="Map", anchor="split-right"):
    display(m)
"""

# The most height of the sidecar under the map. The outputs for errors are under the
# map, and they have a height of about 20 pixels when they are empty.
MAX_HEIGHT_UNDER_MAP = 40

# Whether the kernel of the notebook that JupyterLab shows is idle.
KERNEL_IS_IDLE = """
() => globalThis.jupyterapp?.shell.currentWidget?.sessionContext?.session?.kernel
  ?.status === "idle"
"""

# Run each cell of the notebook that JupyterLab shows.
RUN_ALL_CELLS = """
async () => {
  await globalThis.jupyterapp.commands.execute("notebook:run-all-cells");
}
"""


@dataclass(frozen=True)
class JupyterLab:
    """A JupyterLab server that the tests start."""

    url: str
    """The URL of the server."""

    token: str
    """The token of the server."""

    root: Path
    """The folder of the notebooks of the server."""


@pytest.fixture(scope="module")
def jupyter_lab(tmp_path_factory: pytest.TempPathFactory) -> Iterator[JupyterLab]:
    """Start a JupyterLab server in the environment of the tests."""
    root = tmp_path_factory.mktemp("notebooks")
    state = tmp_path_factory.mktemp("jupyterlab")
    port = _free_port()
    token = secrets.token_hex(16)
    log_path = state / "server.log"
    with log_path.open("w") as log:
        server = subprocess.Popen(  # noqa: S603
            [
                sys.executable,
                "-m",
                "jupyterlab",
                "--no-browser",
                f"--port={port}",
                f"--IdentityProvider.token={token}",
                # So that the tests can run the cells of a notebook.
                "--LabApp.expose_app_in_browser=True",
                f"--ServerApp.root_dir={root}",
                # Keep the workspaces and the settings out of the home folder.
                f"--LabApp.workspaces_dir={state / 'workspaces'}",
                f"--LabApp.user_settings_dir={state / 'user-settings'}",
            ],
            stdout=log,
            stderr=subprocess.STDOUT,
        )
        try:
            _wait_for_server(port, token, log_path)
            yield JupyterLab(url=f"http://localhost:{port}", token=token, root=root)
        finally:
            server.terminate()
            server.wait(timeout=30)


def _free_port() -> int:
    """Return a TCP port that no process uses."""
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def _wait_for_server(port: int, token: str, log_path: Path) -> None:
    """Wait until the server answers on its status endpoint."""
    url = f"http://127.0.0.1:{port}/api/status?token={token}"
    deadline = time.monotonic() + 120
    while time.monotonic() < deadline:
        try:
            with urllib.request.urlopen(url, timeout=2):
                return
        except OSError:
            time.sleep(0.5)

    raise TimeoutError(f"JupyterLab did not start. Its log is in {log_path}")


def _run_notebook(page: Page, lab: JupyterLab, cells: list[str]) -> None:
    """Write a notebook of the cells, open it in JupyterLab, and run each cell."""
    workspace = secrets.token_hex(4)
    name = f"{workspace}.ipynb"
    notebook = {
        "cells": [
            {
                "cell_type": "code",
                "execution_count": None,
                "metadata": {},
                "outputs": [],
                "source": source,
            }
            for source in cells
        ],
        "metadata": {
            "kernelspec": {
                "display_name": "Python 3",
                "language": "python",
                "name": "python3",
            },
        },
        "nbformat": 4,
        "nbformat_minor": 5,
    }
    (lab.root / name).write_text(json.dumps(notebook))
    page.goto(
        f"{lab.url}/lab/workspaces/{workspace}/tree/{name}?reset&token={lab.token}",
    )
    page.wait_for_function(KERNEL_IS_IDLE, timeout=120_000)
    page.evaluate(RUN_ALL_CELLS)


def _height_under_map(page: Page) -> float:
    """Return the height of the sidecar under the bottom of the map."""
    sidecar = page.locator(".jupyterlab-sidecar").bounding_box()
    map_box = page.locator(".jupyterlab-sidecar div.lonboard").bounding_box()
    assert sidecar is not None
    assert map_box is not None
    return (sidecar["y"] + sidecar["height"]) - (map_box["y"] + map_box["height"])


def _wait_for_height_under_map(page: Page, timeout: float = 15) -> float:
    """Poll the height under the map until the map fills the sidecar, and return it."""
    deadline = time.monotonic() + timeout
    height = _height_under_map(page)
    while not 0 <= height <= MAX_HEIGHT_UNDER_MAP and time.monotonic() < deadline:
        page.wait_for_timeout(250)
        height = _height_under_map(page)
    return height


def test_map_fills_the_height_of_a_sidecar(page, jupyter_lab):
    page.set_viewport_size({"width": 1440, "height": 1000})
    _run_notebook(page, jupyter_lab, [MAP, SHOW_IN_SIDECAR])
    page.locator(".jupyterlab-sidecar div.lonboard canvas").wait_for(timeout=60_000)

    height = _wait_for_height_under_map(page)
    assert 0 <= height <= MAX_HEIGHT_UNDER_MAP, (
        f"The sidecar has {height} pixels under the map"
    )


def test_map_follows_the_height_of_a_sidecar_when_the_window_changes(
    page,
    jupyter_lab,
):
    page.set_viewport_size({"width": 1440, "height": 1000})
    _run_notebook(page, jupyter_lab, [MAP, SHOW_IN_SIDECAR])
    page.locator(".jupyterlab-sidecar div.lonboard canvas").wait_for(timeout=60_000)

    page.set_viewport_size({"width": 1000, "height": 1300})
    height = _wait_for_height_under_map(page)
    assert 0 <= height <= MAX_HEIGHT_UNDER_MAP, (
        f"The sidecar has {height} pixels under the map"
    )


def test_map_in_the_output_of_a_cell_has_the_default_height(page, jupyter_lab):
    page.set_viewport_size({"width": 1440, "height": 1000})
    _run_notebook(page, jupyter_lab, [f"{MAP}m"])
    page.locator(".jp-Notebook div.lonboard canvas").wait_for(timeout=60_000)

    box = page.locator(".jp-Notebook div.lonboard").bounding_box()
    assert box is not None
    assert box["height"] == float(DEFAULT_HEIGHT.removesuffix("px"))
