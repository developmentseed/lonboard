# Agent instructions

These are the rules of this repository for a coding agent. `DEVELOP.md` has the setup and the commands.

## Design

- **An option that a user can change is a trait.** Put it in `lonboard/traits/`, in the form of the traits there, and validate it in the trait. The constructor and a later assignment then take one path and give one error, and a refused value changes nothing. Make the page follow a change of the value, so that a map on the screen updates. Do not make the option a keyword that only `__init__` reads, or a Python property. Kyle's words, on 2026-12-11: "one of the core pieces of Lonboard we need to work is updating an existing map".
- **Keep the name that deck.gl or deck.gl-raster has for a thing.** Kyle's words, on 2026-12-10, of the source of a GeoTIFF: "I wonder whether we should call this `COGSource` like deck.gl-raster calls it", and then: "Let's call it `COGSource`."
- **Copy the data one time, from Python to the browser, and add no other copy.** That one copy must happen, because the data goes from the memory of Python to the memory of the browser. Do not copy or transform the data a second time, in Python, in the page or for the rendering of deck.gl. Lonboard began with this idea: it uses Arrow so that the data needs no transformation between Python, the browser and deck.gl. Kyle's words, on 2026-12-15: "we can't avoid _all_ copies, because there always has to be one copy from Python memory to the browser memory, but we should avoid any other copies. The original advancement of Lonboard was to use Arrow so that we could avoid unnecessary data transformations across Python, the browser, and deck.gl rendering." And on 2026-12-10, of the arrays of a raster tile: "we should ensure we are zero-copy".
- **An error on the page does not change the size of the map.** Kyle's words, on 2026-12-11: "I just don't want the map to need an expensive reload/rerender if an error causes the map element to change size".

## Raster

- **Raster data comes to a layer as a `RasterSource`.** For a new kind of data, add a source, as `COGSource` is one, and draw it with `RasterLayer(source, render=...)`. Do not add a new `RasterLayer.from_*` constructor. Kyle's words, on 2026-12-11: "should a `RasterLayer` have a `source` that it stores? So that `source` is a class that manages all these pieces?" And on 2026-12-14, of a source and a constructor for the same data: "creating `XarraySource` and then using `from_xarray` seems duplicative".
- **A source reads a tile with async code.** Where a backend is only synchronous, run it in a thread pool. Kyle's words, on 2026-12-14: "We should prefer an async backend but if the only backend supported is synchronous, ideally we would still work with it inside a threadpool".
- **Change the raster API with a hard break while it is new.** Do not keep the old name beside the new one. Mark the break with `!` in the title of the PR, such as `refactor!:`, so that the release notes show it. Kyle's words, on 2026-12-11, of `render_tile`, which became `render`: "I don't want to have both. This can be a hard change to `render` that we mark as a breaking change in the changelog".

## Tests

- **Conserve the browser tests.** The tests in `tests/ui/` drive a real page in Chromium. Each one takes about 3 seconds, and together they are nearly all of the time of a test run. So add one only with intent.
- **Before you add a browser test, say what it tests that only a page can show:** what the map draws, or what the page and Python send to each other. Write that in the docstring of the test, or in a comment on its case.
- **Test the rest outside `tests/ui/`:** a value that Python computes, an error, the state of a trait, or what a trait serializes.
- **One browser test for one behavior of the page.** Do not add a browser test for a case that differs only in Python. Where two checks need the same page, make them one test.
- Kyle's words, on 2026-12-14: "we should conserve ui tests; we should be intentional about what those tests are actually testing".
- **For a second run of the browser tests at the same time on one machine, set `PORT`.** The test servers take their ports from one fixed base, so two runs at the same time fail with "address already in use". `PORT=19765 uv run pytest tests/ui/` moves each server of that run.

## Examples and docs

- **Do not pass `view_state` to `Map` only to center the map.** The map centers on its layers. Kyle's words, on 2026-12-11: "that should be unnecessary to explicitly set the view_state".
- **In a notebook that a reviewer runs in JupyterLab, show the map in a sidecar.** The map then stays in view on the right while the cells run: `with Sidecar(title="Map", anchor="split-right"): display(m)`. `sidecar` is a dev dependency. Kyle's words, on 2026-12-11: "when creating examples in jupyterlab you should use the `sidecar` package so that the map displays on the right side".
- **Write "Lonboard" with a capital letter in prose.** A path, a package name and a command keep the lower case, such as `pip install lonboard`.

## Pull requests

- **Give a PR a conventional commit title,** such as `feat: ...` or `fix: ...`. A check of CI refuses another title, and the release notes are made from the titles. The types are `feat`, `fix`, `docs`, `test`, `ci`, `refactor`, `perf`, `chore` and `revert`.
