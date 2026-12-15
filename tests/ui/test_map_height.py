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
from playwright.sync_api import expect

from lonboard._environment import DEFAULT_HEIGHT

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

    from playwright.sync_api import Locator, Page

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

# Write an error into the output of the errors of the map.
WRITE_ERROR = """\
m._error_output.append_stderr("Tile 12/1206/1539 did not load: the server gave 503.")
"""

# The most height of the sidecar under the map.
MAX_HEIGHT_UNDER_MAP = 10

# Whether the kernel of the notebook that JupyterLab shows is idle.
KERNEL_IS_IDLE = """
() => globalThis.jupyterapp?.shell.currentWidget?.sessionContext?.session?.kernel
  ?.status === "idle"
"""

# Define `withLimit(work, name)` on the page. It settles as `work` does, and it
# rejects when `work` does not settle in two minutes. A kernel that reads no request
# would else hold the test with no end.
WITH_LIMIT = """
globalThis.withLimit = (work, name) =>
  Promise.race([
    work,
    new Promise((_, reject) => {
      setTimeout(() => reject(new Error(`${name} did not end in 2 minutes`)), 120_000);
    }),
  ]);
"""

# Run each cell of the notebook that JupyterLab shows.
RUN_ALL_CELLS = """
async () => {
  await withLimit(
    globalThis.jupyterapp.commands.execute("notebook:run-all-cells"),
    "The run of the cells",
  );
}
"""

# Run code in the kernel of the notebook that JupyterLab shows, with no cell.
RUN_CODE = """
async (code) => {
  const panel = globalThis.jupyterapp.shell.currentWidget;
  await withLimit(
    panel.sessionContext.session.kernel.requestExecute({ code }).done,
    "The run of the code",
  );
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
            try:
                server.wait(timeout=30)
            except subprocess.TimeoutExpired:
                # JupyterLab can take longer to stop its kernels on a busy machine.
                # The tests are over, so stop it at once.
                server.kill()
                server.wait()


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
    page.add_init_script(WITH_LIMIT)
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


def _height(locator: Locator) -> float:
    """Return the height of the element of a locator."""
    box = locator.bounding_box()
    assert box is not None
    return box["height"]


def test_an_error_does_not_change_the_height_of_a_map_in_a_sidecar(page, jupyter_lab):
    page.set_viewport_size({"width": 1440, "height": 1000})
    _run_notebook(page, jupyter_lab, [MAP, SHOW_IN_SIDECAR])
    map_element = page.locator(".jupyterlab-sidecar div.lonboard")
    map_element.locator("canvas").wait_for(timeout=60_000)
    _wait_for_height_under_map(page)
    before = _height(map_element)

    page.evaluate(RUN_CODE, WRITE_ERROR)
    expect(page.locator(".jupyterlab-sidecar")).to_contain_text("did not load")

    assert _height(map_element) == before


def test_an_error_does_not_change_the_height_of_the_output_of_a_cell(
    page,
    jupyter_lab,
):
    page.set_viewport_size({"width": 1440, "height": 1000})
    _run_notebook(page, jupyter_lab, [f"{MAP}m"])
    map_element = page.locator(".jp-Notebook div.lonboard")
    map_element.locator("canvas").wait_for(timeout=60_000)
    output = page.locator(".jp-Notebook .jp-OutputArea-output").filter(
        has=page.locator("div.lonboard"),
    )
    before = _height(output)

    page.evaluate(RUN_CODE, WRITE_ERROR)
    expect(output).to_contain_text("did not load")

    assert _height(output) == before
