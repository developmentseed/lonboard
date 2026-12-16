# `XarraySource` design

**Date:** 2026-11-13
**PRs:** [#1357](https://github.com/developmentseed/lonboard/pull/1357) (step 1), [#1358](https://github.com/developmentseed/lonboard/pull/1358) (step 2), [#1359](https://github.com/developmentseed/lonboard/pull/1359) (step 3), [#1360](https://github.com/developmentseed/lonboard/pull/1360) (step 4), [#1428](https://github.com/developmentseed/lonboard/pull/1428) (the CF CRS finder of "Later steps").
**Status:** Step 1 is implemented in #1357, and step 2 in #1358, which are merged. Step 3 is implemented in #1359, step 4 in #1360 and the CF CRS finder in #1428, in review. Steps 2 to 4 are the design that Kyle decided on 2026-12-14.
**Scope:** Tile grids as affine levels, and `XarraySource` for `RasterLayer`. Not in scope: animation over extra dimensions, Zarr read in the browser, changes to deck.gl-raster.
**Amended:** 2026-11-16: affine levels became the only grid (`_tile_matrix_set` removed), given as a tileset, and a level of a multiscale tree must be a group.
**Amended:** 2026-12-11: the names of `main` after the layer of an expression: `render`, `RasterLayer._from_tiles` and `RasterSource._tileset`.
**Amended:** 2026-12-14: checked again against #1357 at `e416775`. `AffineTileset.from_tms` replaces `TileMatrixSetAdaptor` ("Let's prefer this to a new `TileMatrixSetAdaptor` public object"), a tileset has no `bounds`, and Python sorts the levels. `XarraySource` replaces `from_xarray`, so drawing data pixels on the GPU, a non-goal on 2026-11-13, is in scope.
**Amended:** 2026-12-15: #1358 implements step 2. `XarraySource` takes `crs`, `transform` and `dtype`, and no `tile_size`: a tile follows the chunks of the array. The dims are `(y, x)` or `(band, y, x)`, with the dim of the bands named `band`, and NaN and `_FillValue` have the strict form of step 2 until Kyle decides.
**Amended:** 2026-12-15: #1359 implements step 3. `XarraySource` takes a `Dataset` too, and a source of a `Dataset` or of a tree has an array for each variable, which `source["name"]` gives, as Kyle asked in the review of #1358. A tile of an expression reads only the arrays that the shader of the page reads. A tree is a class method, `XarraySource.from_datatree(tree)`, with no `transform=`, because each level has its transform in the tree. Whether a tree stays a class method is open for Kyle (step 3).
**Amended:** 2026-12-15: #1428 builds the CF CRS finder of "Later steps". A CRS that the metadata states comes before the guess from the names of longitude and latitude, and the GeoZarr attrs and a CF grid mapping must state one CRS. A source of a `Dataset` or of a tree reads the grid mapping that a variable names also where xarray keeps it as a data variable. For a `DataArray`, a grid mapping that it names and does not have raises an error that names `decode_coords="all"`.

Updates the April design in [#1179](https://github.com/developmentseed/lonboard/pull/1179). Its reasoning on why Python fetches still
holds. Its architecture section is replaced by this document. `RasterTileLayer`
has landed, and `main` has the Python class `RasterSource` and its subclass
`COGSource`, for the layer of an expression. `XarraySource` is one more
`RasterSource`, so no `TileSource` class is added.

## Goal

```python
source = XarraySource(da)
layer = RasterLayer(source, render=color)        # a color of raster-expr
layer = RasterLayer(source, render=render_tile)  # a Python callback
```

A 2-D `(y, x)` `xarray.DataArray` on a regular grid, a `Dataset` of such
arrays, or a `DataTree` that holds a GeoZarr multiscale pyramid, becomes a
`RasterSource`, as a COG does with `COGSource`. The browser asks for a tile,
Python reads that window, and `render` draws it in one of two ways:

- **A color of raster-expr**, such as `rx.rgb(...)`. Python sends the arrays
  of the tile, and the GPU draws the color. This needs WebGPU and the
  package raster-expr.
- **A Python callback** that turns the loaded tile into an `EncodedImage`.
  Python encodes each tile. This needs neither.

`xarray` stays an optional dependency.

## What exists, checked at `e416775` (#1357, with step 1)

- Python: `RasterLayer(source, /, *, render, **kwargs)` takes a
  `RasterSource`, such as `COGSource`, and a color. The source holds
  `_tileset`, `_bounds` and `_center`, fetches a tile (`_fetch_tile`) and
  gives its arrays (`_tile_arrays`). `RasterLayer._from_tiles(*, _tileset,
  _fetch_tile, _render_tile, _bounds, _center, _crs, **kwargs)` takes a
  callback; `from_geotiff` and `from_pmtiles` use it. The reply to a tile
  request is a tagged union (`empty`, `encoded-image`, `arrays`, error).
- Browser: `RasterModel` builds a memoized `AffineTileset` from `_tileset`
  and draws it with `RasterTileLayer`, for a color and for a callback, else
  Web Mercator XYZ tiles with a deck.gl `TileLayer`.
- deck.gl-raster 0.10.0 (`^0.10.0` in `package.json`, 0.10.0 in
  `pnpm-lock.yaml`) exports `AffineTileset` and `AffineTilesetLevel`. A
  level is `{affine: [a,b,c,d,e,f], arrayWidth, arrayHeight, tileWidth,
  tileHeight, mpu}` (`AffineTilesetLevelOptions`), affine maps pixel edges
  to CRS, levels ordered coarsest first. Tile size is free per level, so the
  grid does not need to match any internal chunking.
- Traversal: with a single level, every visible level-0 tile is selected no
  matter how far out the view is. `minZoom` returns no tiles below a viewport
  zoom. Edge tiles may be smaller than the tile size; `RasterTileLayer` uses
  the width and height of the tile data, which Lonboard takes from the
  returned image, as `from_geotiff` already does.
- The lock has no xarray yet. The facts below were checked with xarray
  2026.12.0, zarr 3.4.2 and dask 2026.11.0, the versions of the lock of
  #1358, and rioxarray 0.25.2.
- xarray: `DataArray.load_async` exists since 2025.8.0. It is only truly
  async for lazily indexed backend arrays whose backend overrides
  `async_getitem`, which today is Zarr alone; netCDF backends raise
  `NotImplementedError`, and dask data is computed synchronously on the event
  loop. A strided `isel` on a lazy Zarr array stays lazy and loads only the
  selected samples' chunks.
- Lonboard: `WindowLoader` awaits `window.load_async()`, and at the first
  `NotImplementedError` it switches for good to `asyncio.to_thread`. A dask
  array takes the thread from the start. #1358 wrote it for `from_xarray`,
  and it carries over to `XarraySource` (step 2, "Loading").
- rioxarray refuses dims named `lat`/`lon` (`MissingSpatialDimensionError`;
  it accepts `latitude`/`longitude`) and writes the CRS as a CF
  `spatial_ref` coordinate with `grid_mapping` in `encoding`. When xarray
  reads such a file, `grid_mapping` is in `encoding` with
  `decode_coords="all"`; otherwise it is in `attrs`, and the `spatial_ref`
  variable is not attached to the DataArray at all.

## Approaches considered

Approaches 1 to 4 are from 2026-11-13, when the plan was a callback only.

1. **Extend the existing callables and send an affine grid (chosen for the
   grid).** A private trait (`_tileset`) carries the levels; the browser
   builds an `AffineTileset` from it; `from_xarray` was a constructor of the
   levels, a `_fetch_tile` and a `_render_tile` (replaced, see 5). Smallest
   diff, nothing new to learn. #1357 also moved `from_geotiff` and
   `COGSource` to affine levels, so a grid has one description.
2. **A `TileSource` protocol class** (the April design). Adds a class
   hierarchy and a refactor of `from_geotiff` for no behavior the callables
   don't already give. Rejected. Since then, `main` has added the Python
   `RasterSource`, which is that kind of class, and approach 5 builds on it.
3. **Generalize `_tile_matrix_set`** (the grid trait then; #1357 removes it)
   by generating a TMS from the array. Would work for axis-aligned grids but
   forces every future source through morecantile and the TMS model.
   Rejected; the affine grid is the simpler, more general description and
   deck.gl-raster already has it.
4. **A browser-side `RasterSource`**: the TypeScript class of deck.gl-raster
   0.10, not the Python `RasterSource` of Lonboard. It holds a
   `tilesetDescriptor` and `geographicBounds`, and its subclasses
   (`COGSource` of deck.gl-geotiff, `ZarrSource` of deck.gl-zarr) open data
   in the browser. Lonboard opens data in Python, so its browser construct
   is a descriptor plus a `getTileData` that round-trips through the widget,
   which `RasterTileLayer` takes as props. Nothing to wrap now; if a later
   layer only accepts a browser `RasterSource`, a two-field subclass can hold
   the same descriptor and bounds without changing the Python side.
5. **A callback-only `RasterLayer.from_xarray(data, render=...)`, built
   first and then replaced.** #1358 to #1360 built it on `_from_tiles`, so
   Python encoded every tile. On 2026-12-14 Kyle chose a source: "I think we
   should have a single `XarraySource` constructor; that should be the main
   way to render xarray data. But `render` should be able to take in either
   a Python callback or a raster-expr expression. But creating
   `XarraySource` and then using `from_xarray` seems duplicative". Its grid
   code carries over.

## Design

### Step 1: affine levels (no user-facing change)

#1357 implements this step. Python, in `lonboard/raster/_models.py`
(abridged: in the code each field has a docstring, and a size that is not a
positive `int` raises):

```python
@dataclass(frozen=True)
class AffineLevel:
    """One resolution level of a raster grid, from pixel edges to CRS coordinates."""
    transform: Affine   # affine.Affine
    width: int          # array width in pixels
    height: int
    tile_width: int
    tile_height: int
```

`transform` is an [`affine.Affine`](https://github.com/rasterio/affine), the
type rasterio, rioxarray and async-geotiff already use. The `affine` package
is pure Python and BSD-licensed. It is not a core dependency: the `geotiff`
extra brings it through async-geotiff, and step 2 adds it to the `xarray`
extra. It is imported only where levels are built.

A tile grid is an `AffineTileset(levels, crs=...)`, with the CRS in place of
the projection functions of deck.gl-raster's `AffineTileset`. There is no
protocol for a tileset: this PR had `RasterTileset`, with `AffineTileset` as
its one implementation, until Kyle removed it in the review: "it's better to
not define a public protocol until we're sure the exact shape of input we
want as a public API". A protocol cannot carry the order of the levels,
which the browser relies on. `AffineTileset` sorts the levels coarsest first
when it is made, by the pixel size `sqrt(|a * e|)` of each transform, as
deck.gl-raster measures a level, and keeps them as a tuple. Two levels of one
pixel size raise a `ValueError`. The index of a level in that order is the
`z` of a tile. Kyle: "it would be good for the Python side to sort the
levels, because then the Python side is consistent for attribute access and
it can error if there's any problem with sorting".

`AffineTileset.from_tms(tms)` makes one level for each tile matrix of a
morecantile `TileMatrixSet`. It reads `pointOfOrigin` in the axis order of
the CRS, as morecantile does, and refuses `variableMatrixWidths`, which an
affine level cannot describe. So the `_tile_matrix_set` trait is removed.
`RasterLayer._from_tiles` takes `_tileset: AffineTileset | None` and reads
`_crs` from it; `None` means standard Web Mercator XYZ tiles, the PMTiles
case, which passes `_crs` directly. A `RasterSource` keeps its grid as
`_tileset`. `from_geotiff` and `COGSource` build an `AffineTileset` from the
image and its overviews, and put the images in the order of its levels; the
`geotiff` extra drops morecantile. The TiTiler example passes
`AffineTileset.from_tms(tms)`.

`RasterTilesetTrait` in `lonboard/traits/_raster.py` accepts an
`AffineTileset` and serializes each level as `{affine,
arrayWidth, arrayHeight, tileWidth, tileHeight, mpu}`, the exact field names
of `AffineTilesetLevelOptions`, with `affine` as the first six coefficients
of the transform, the `[a, b, c, d, e, f]` the browser's `Affine` type is.
The browser constructs levels with no mapping. `mpu` (meters per CRS unit)
is computed in Python from the tileset's CRS (`meters_per_unit`), with the
unit conversion factor that pyproj gives for the first axis, and no unit
names: the factor itself for a length unit, and for an angle, the factor in
radians times the semi-major axis of the ellipsoid, which for a degree is
morecantile's 2πa/360. That avoids importing morecantile. Each level carries
its `mpu`, as in deck.gl-raster.

Browser, `src/model/layer/raster/index.ts`: `render()` builds a memoized
`new AffineTileset({levels: levels.map((level) => new
AffineTilesetLevel(level)), ...projectionFns(converters)})` when `_tileset`
is set, else the Web Mercator fallback. The levels come in the order of
Python, so the browser has no sort and no map of indices. The browser's
`TileMatrixSetAdaptor` and the direct dependency on
`@developmentseed/morecantile` go (deck.gl-raster still depends on it).

Tests: Python for the serialized keys, `mpu`, the order of the levels, each
refusal, `from_tms` and the level order of `from_geotiff` and `COGSource`;
Vitest for the model building an `AffineTileset` from a serialized level
list with the fake widget model; browser tests of a solid-color tileset and
of the latitude of each row, also where `e > 0`.

### Step 2: `XarraySource` for one `DataArray`

#1358 implements this step.

`XarraySource(data, ...)` is a `RasterSource`, as `COGSource` is: it holds
`_tileset` (an `AffineTileset`), `_bounds` and `_center`, reads the window of
a tile (`_fetch_tile`), and gives the arrays of a tile for the GPU
(`_tile_arrays`, `to_expr`, `_inputs`). `RasterLayer.__init__` takes a
color or a callback. The arguments of `XarraySource` are not decided. #1358
builds `crs` and `transform`, which describe the grid as in `from_xarray`,
and `dtype` (below). It has no `tile_size`, because a tile follows the
chunks, and `variable` is for step 3.

Decided by Kyle on 2026-12-14:

- **`render` can change from a color to a callback, or back, after the layer
  is made.** "I guess yes although it's not recommended usage". The docs say
  that the kind of `render` is normally chosen once.
- **A source takes each data type that Lonboard can give to the GPU, and the
  user chooses the cast of the others.** "we should accept any source we know
  how to handle. For int64 I feel like we should have some way for users to
  cast to float32 or int32 as they desire". `COGSource` takes `int8` to
  `uint32` and `float32`, and reads `float64` as `float32`. #1358 builds the
  choice as `dtype=`, an argument of `XarraySource` that casts each tile
  after its window is read.
- **A `RasterSource` gives a default `min_zoom`** (below), and the layer
  takes it where the caller gives none. "this implies that `RasterSource`
  should offer up a default min_zoom". #1358 adds `RasterSource._min_zoom`, 0
  by default, which `RasterLayer(source, ...)` takes where the caller gives
  no `min_zoom`.

Open questions for Kyle:

- How do NaN and `_FillValue` become pixels that are not valid, for a color?
  Until Kyle decides, #1358 builds the strict form: a pixel that is not finite
  is not valid, and the value of the attribute `_FillValue` or `missing_value`
  is the nodata value of the input. Two values of these attributes raise an
  error at `to_expr()`.
- What are a `(band, y, x)` array and other extra dims? Proposed: the user
  selects them first, except a band dim. Until Kyle decides, #1358 takes this
  form, with the dim of the bands named `band`.
- `from_geotiff` with a callback then duplicates `COGSource` with a callback.
  That is for Kyle to decide, and not in this stack. #1358 changes neither
  `from_geotiff` nor `from_pmtiles`.

The grid code is in `lonboard/raster/_source/_xarray_grid.py`, and
`from_xarray` and `build_from_xarray` are gone. The paragraphs below describe
that code in #1358. The new extra is
`xarray = ["xarray>=2025.8", "affine>=2.4"]`, imported lazily: 2025.8.0 is
the first xarray with `load_async` (the `from_xarray` form of #1358 had
`xarray>=2025.1`).

**Spatial dims.** The last two dims are `(y, x)`, the numpy and rasterio
convention. The dims are `(y, x)` or `(band, y, x)`, and the dim of the bands
is named `band`, as rioxarray names it. Each other dim raises a `ValueError`
that says to select one value of it first, such as with `.isel(time=0)`, and
a dim `band` after the spatial dims raises one that gives
`.transpose('band', ...)`. No `x_dim`/`y_dim` kwargs;
`transpose` is the escape hatch, and last two dims that look like
(longitude, latitude) raise an error that gives the `transpose` call.

**Transform.** From the two 1-D coordinates: `step = (last - first) /
(n - 1)`, origin `first - step/2` (CF coordinates are cell centers), and a
regularity check `np.allclose(np.diff(coord), step, rtol=1e-6, atol=...)`,
whose `atol` follows the precision of the coordinate's dtype, so a float32
coordinate passes. A descending `y` gives `e < 0` (north-up); ascending gives
`e > 0`, which `AffineTilesetLevel` handles as any other affine (bounds come
from the four corners). A missing or irregular coordinate raises a
`ValueError` that names it and says to pass `transform=`. `transform=`
overrides all of this.

**CRS.** `crs=` (anything `pyproj.CRS.from_user_input` accepts) wins
outright. Otherwise a private list of finders (`CRS_FINDERS`), each
`(da) -> CRS | None`, is tried in order and the first hit wins. Each
metadata model is one function in that list, so supporting another model is
adding a function, and no model is built into the rest of the code. The
first iteration ships two:

1. GeoZarr attrs on the array: `proj:code`, else `proj:wkt2`, else
   `proj:projjson`, read with pyproj. This is the model deck.gl-zarr's
   `ZarrSource` reads.
2. Geographic heuristic: the x dim is named `lon` or `longitude` (in any
   case) or its coordinate has `units` `degrees_east`, and y likewise with
   `lat`/`latitude`/`degrees_north`: `EPSG:4326`.

No hit raises `ValueError` naming `crs=`. #1428 adds a CF finder, and makes
the geographic heuristic a fallback (see "Later steps").

**Longitude 0 to 360.** If the CRS is geographic, no `transform=` is given,
and the x coordinate exceeds 180, the array is rolled lazily:
`da.assign_coords(x=((x + 180) % 360) - 180).sortby(x)`. If the rolled
coordinate is not evenly spaced (a region that straddles 180), the array is
left alone. `sortby` is an integer indexer that stays lazy on Zarr and dask:
it reads no chunk, and a tile of the rolled array reads only its own
chunks. ERA5 and xarray's tutorial `air_temperature` are 0 to 360, so this
is worth the few lines.

**Levels.** The source holds `_arrays`, a list of `xr.DataArray` with one
`AffineLevel` each, in the order of its `AffineTileset`, coarsest first. In
#1358 the list has one array. Python builds no
pyramid of its own: decimating or coarsening a lazy store in Python would
read every chunk under a coarse tile, up to the whole array for the coarsest
one, which is the unintended fetch this design must avoid. Coarse levels
come from the data (a multiscale tree, step 3). `_fetch_tile(x, y, z)`
slices `_arrays[z]` by the tile window and loads it, the same code for one
level or ten.

**Zoomed-out views and `min_zoom`.** With a single level, deck.gl-raster
requests every visible level-0 tile however far out the view is, so a
default `min_zoom` applies when the caller passes none. It is the Web
Mercator viewport zoom at which one coarsest-level tile covers at least a
quarter of its pixel size on screen, computed at the data's center latitude,
and never below 0:

```
screen_mpp(z) = 156543.03 * cos(lat_center) / 2**z
min_zoom = max(0, ceil(log2(156543.03 * cos(lat_center) / (coarsest_mpp * 4))))
```

where `coarsest_mpp` is the coarsest level's meters per pixel (its pixel
size `sqrt(|a * e|)` times `mpu`). A 512 px tile is then at least 128 screen
pixels, so a 1920 by 1080 viewport asks for at most about 15 by 9 tiles. The
DEM of step 4 gets `min_zoom` 0: its coarsest level is 77 by 32 pixels of
0.76 degree. Below `min_zoom` deck.gl-raster draws nothing; `min_zoom=`
overrides the default.

**Tile size follows the chunks.** The chunk size on each spatial axis is
the dask chunk (`da.chunksizes`) of an array with dask chunks, if all but a
smaller last chunk have one size; else the store's chunk that xarray records
on a lazily opened array (`da.encoding["preferred_chunks"]`). For a sharded
Zarr v3 array, xarray 2026.12.0 records the shard there, and xarray 2026.9.0
the inner chunk. The tile on an axis is the chunk size times the smallest
whole number that makes it at least 256 px, so a 64 px chunk does not become
a 64 px tile. If that exceeds 2048 px, or the axis has no chunk size, the
tile is 512 px on that axis. Tiles may be non-square, and each level picks
its own tile size from its own chunks. The tile size is recorded on each
`AffineLevel`; `RasterLayer`'s `_tile_size` trait is the rendering hint
deck.gl uses for zoom and is left alone.

**Loading.** Two paths, chosen with public API only, in `WindowLoader`. If
`da.chunks is None` on every level, the array is in memory or lazily indexed
by a backend, and `_fetch_tile` starts with `await window.load_async()`: a
no-op for in-memory data, native async for Zarr. If that raises
`NotImplementedError` (netCDF and any backend without `async_getitem`), the
loader records it, and that tile and every later one use
`await asyncio.to_thread(window.load)`. Dask-backed arrays (`da.chunks` set)
always take the thread path, because `load_async` computes dask on the event
loop. Rendering stays on the loop as it does today.

**Bounds and center.** The coarsest level's corners through its transform,
reprojected to WGS84 with pyproj, as `COGSource` does.

**Missing values.** Edge tiles are partial, same as today. Values are
whatever xarray decoded: NaN for masked floats, or raw integers with
`_FillValue` in `attrs` when `mask_and_scale=False`. A callback owns
transparency. For a color, this is an open question, and #1358 builds the
strict form of the answer (above) until Kyle decides.

Tests: the tests of the grid code are in `tests/test_raster_xarray.py`
(transforms, each CRS finder, the roll and its guards, tile sizes from each
kind of chunks, `min_zoom`, and the three paths of `WindowLoader` with a stub
window). The tests of the source are in `tests/test_raster_xarray_source.py`:
the grid, the windows of `_fetch_tile`, the input of an expression, the
pixels that are not valid, and a layer with each kind of `render`. The browser
tests of `tests/ui/test_raster_xarray.py` draw an in-memory array through a
color and through a callback, and the browser test of
`tests/ui/test_raster_render.py` draws a new value of `render` of the other
kind, in each direction.

### Step 3: a `Dataset`, and a multiscale `DataTree`

#1359 implements this step.

Kyle's words, on the review of #1358, of the example `kelvin =
source.to_expr()`: "Same as the `COGSource` I don't want to have a manual
`to_expr`. Can we allow indexing into `XarraySource`?", and "I kinda imagined it
would be `ds = xr.tutorial.open_dataset("air_temperature").isel(time=0)` /
`source = XarraySource(ds)` / `air_temp = source["air"]` — But I suppose that would
fetch all variables for each data chunk loaded?" After the answer that a source
reads only the variables of an expression: "So `XarraySource` would kinda be like a
`dict` where every variable is its own key?", and of `from_datatree(tree)["DEM"]`
in place of `variable="DEM"`: "I like that".

**A `Dataset`.** `XarraySource(ds)` has an array for each data variable with the
dims `(y, x)` or `(band, y, x)`, and `source["air"]` is the expression of the
variable `air`. A band is an index of that expression: `source["rgb"][0]`.
`"air" in source` says whether the source has the variable. The variables of a
source are on one grid: a data variable with two dims or more must end with the
spatial dims of the others, and a data variable with fewer dims is not a variable
of the source, such as a grid mapping that xarray decodes as a data variable. Two
grids, another dim such as `time`, and a name that is not a string raise a
`ValueError` that says what to select. The `crs`, `transform` and `dtype` of the
constructor apply to each array: one grid has one CRS and one transform, and
`dtype` casts each array. The CRS comes from `crs=`, else from the GeoZarr attrs
of the Dataset, else from each variable as for a `DataArray`, and two variables of
two CRSs raise an error. A tile is a whole number of chunks of the first variable.

**A `DataArray`** keeps the form of step 2: one array, which `to_expr()` gives,
with its bands by index and by unpacking. A `(y, x)` `DataArray` still needs
`to_expr()`, because raster-expr refuses an index of a `(y, x)` input. The class
docstring shows the form of a `Dataset`, so its example has no `to_expr()`.

One class holds the two forms: a private union of `_OneArray` and `_Variables`,
which the type of the data chooses. Each call of one form raises a `TypeError` on
the other form that names the call that it has: `to_expr()`, `source[0]`,
unpacking and `len()` on a source of a `Dataset` name `source['air']`, and
`source["air"]` on a source of a `DataArray` names `XarraySource(ds)`. Inside, the
level of a `DataArray` is a `Dataset` of its one array, so the code of the tiles is
one code. `XarraySource` is generic in the tile of a callback, a `DataArray` or a
`Dataset`, with an overload of `__init__` for each, so a type checker sees a
callback of the wrong type.

**What a layer asks of a source.** A tile of an expression has only the arrays
that the shader reads. The page names them in the request of the tile, from the
inputs of the shader of its runner, so the reply fits that shader also when
`render` changes while the request is in flight. `RasterSource._fetch_arrays(x, y,
z, names)` replaces `_tile_arrays` of step 2: `XarraySource` loads the window of
the named variables only, and `COGSource` fetches its tile as before.
`RasterSource._input(name)` replaces `_inputs()`, so a program is checked against
the arrays that it reads, and a variable that the browser does not read, such as
`int64`, does not stop an expression of the other variables.

**A callback** gets the window of the data: a `DataArray` for a source of a
`DataArray`, and a `Dataset` of each variable for a source of a `Dataset` or of a
tree. Python loads the window off the event loop before the callback runs, as in
step 2, because a callback that loads a lazy window would block the loop. So a
callback reads each variable of the window. To load fewer, the user selects the
variables first, such as `ds[["air"]]`.

**A tree.** `XarraySource.from_datatree(tree)` makes a source of a `DataTree`
opened with `xr.open_datatree(store, engine="zarr")` from a GeoZarr multiscale
group, the layout deck.gl-zarr's `ZarrSource` reads (checked on 2026-11-13
against `@developmentseed/geozarr` 0.10 and a store built by hand): the root
group's attrs hold `spatial:dimensions`, `proj:*` and `multiscales.layout`, a
finest-first list of items with an `asset` (the child group's path) and optional
`spatial:transform` and `spatial:shape`; each child group holds the variables at
that resolution with their own coordinates and chunks. Checked again on a store
built in memory: the root's attrs and children come through, and each level's
`encoding["preferred_chunks"]` is the store's chunking.

Each layout item's `asset` names a child group, and the variables of a level are
those of the `Dataset` of the group, by the rule of a `Dataset`. Each level has
the variables of the others, with the same dims, bands, data type and missing
values. The array-based form the convention also allows (bare arrays as levels)
cannot be opened by xarray when the levels share dimension names, because a
Dataset cannot hold two sizes for one dimension, so it is left to a reader of Zarr
(see "Later steps"), and an asset that names an array raises an error. The levels
are those Datasets in the order of the `AffineTileset`, coarsest first by pixel
size. Each level's transform is the layout item's `spatial:transform` if present,
else from its coordinates as for a `Dataset`; a level with neither is an error
naming both. A `spatial:transform` is six numbers of the registration `"pixel"`.
Tile size comes from each level's own chunks. The CRS is `crs=`, else the GeoZarr
finder on the root's attrs (the DEM has `proj:code`), else the CRS of the group of
the first level of the layout, as for a `Dataset`. `from_datatree` has no
`transform=`, and the longitude roll is for a `Dataset` and a `DataArray` only.
Everything after that, the tiles, loading, bounds and `min_zoom`, is the code of a
`Dataset` over a longer list: both constructors end in `_init_levels`. A tree with
no `multiscales` attr is an error naming the convention.

Open questions for Kyle:

- The form of a tree: the class method `from_datatree(tree)`, or a `DataTree` in
  the constructor. With the `Dataset` in the constructor, the constructor would
  then take each of the three, and `transform=` would be refused for a tree.
- How much of a `dict` a source of a `Dataset` is. #1359 builds `source["name"]`
  and `"name" in source`. `keys()`, iteration and `len()` over the names are not
  built: iteration of a source of a `DataArray` gives its bands, as for a
  `COGSource`, and iteration of the other form would give names.
- Whether a named `DataArray` answers to its name, so that `XarraySource(da)
  ["air"]` is `XarraySource(da).to_expr()`. #1359 refuses it.
- `dtype` for each variable, such as `dtype={"counts": "int32"}`, as
  `DataFrame.astype` takes. #1359 builds one `dtype` for each array.
- #1359 builds the other choices in the strict form, until Kyle decides: a
  variable on another grid is refused and not skipped, the levels of a tree agree
  on their variables, and a `spatial:transform` has the registration `"pixel"`.

Tests: the tests of a `Dataset` are in `tests/test_raster_xarray_dataset.py`:
the variables, the calls of each form, the data types, the CRS, and the tiles. One
test opens a Zarr store in memory that keeps the key of each read, and a tile of an
expression of one variable reads the chunks of that variable only. The tests of a
tree are in `tests/test_raster_xarray_datatree.py`: trees of two levels built in
memory and in a Zarr store in memory; level order, per-level transforms from
coordinates and from `spatial:transform`, tile sizes from chunks, the CRS rules,
each error, and a tile at each level. The browser test of
`tests/ui/test_raster_xarray.py` checks that the map draws the coarse level of a
tree at zoom 1, and its fine level at zoom 4. Each browser test of an expression
checks the request that names the arrays: without the names, Python replies with
an error and the page draws no tile.

### Step 4: example notebook and docs page

#1360 implements this step. Its `examples/raster-xarray.ipynb` drew the DEM
with a callback through `from_xarray`. It now draws `source["DEM"]` of
`XarraySource.from_datatree(tree)`, and it shows the map in a sidecar, as the
rule of `AGENTS.md` asks for a notebook that a reviewer runs in JupyterLab.

The demo dataset is carbonplan's USGS CONUS 10 m DEM pyramid, the default
dataset of carbonplan/zarr-layer (MIT):
`https://carbonplan-share.s3.us-west-2.amazonaws.com/zarr-layer-examples/USGS-CONUS-DEM-10m.zarr`.
Checked on 2026-11-13, and again on 2026-12-14: Zarr v3 with consolidated
metadata, so `xr.open_datatree(store, engine="zarr", consolidated=True)`
works over plain HTTP with no listing and no credentials. The root holds
`proj:code` EPSG:4326 and a `multiscales.layout` in the current convention
(finest first, relative scales, no `spatial:transform`), with fourteen child
groups `0` to `13`. Each level has `DEM`, `hillshade`, `aspect` and `slope`
as float32 over `(latitude, longitude)`, descending latitude, evenly spaced
coordinates, a CF `spatial_ref` coordinate, and its own chunking (chunks of
362 by 362 in shards of 1448 by 1448 at level 0, which is 262913 by 636928
pixels; the coarsest level is one chunk). It exercises every rule in steps 2
and 3 without a CF finder: `proj:code` at the root, transform from
coordinates, tiles from chunks, and a variable by its name, because each group
has four.

The notebook draws `DEM` with a color of raster-expr:
`rx.colormap(Normalize(vmin=0.0, vmax=4000.0)(source["DEM"]), table=table)`, with
`Normalize` from `raster_expr.color`, and a table of the land part of the
colormap `terrain` of matplotlib. A tile reads the chunks of `DEM`, and no chunk
of the other three variables. This needs `raster-expr>=0.1.0a4`,
published on 2026-12-14, and #1360 raises the `raster` extra and the `dev`
group to it. The DEM is NaN outside the United States. In the strict form of
step 2, such a pixel is not valid, and the map draws no color there.

Two other public stores were checked on 2026-11-13 and are not usable as-is:
the geozarr-examples Sentinel-2 store lacks `dimension_names`, which xarray
requires (the draft PR developmentseed/geozarr-examples#36 fixes that), and
carbonplan's older ndpyramid stores use another layout.
Docs: the notebook is in the nav of `mkdocs.yml`, after
`raster-pmtiles.ipynb`, and `XarraySource` appears on the `lonboard.raster`
API page through mkdocstrings. The examples index, `docs/examples/index.md`,
gives each example a thumbnail, which is media in the repository, so #1360
adds no entry there.

### Later steps

These were "step 5, if time remains". Only the CF CRS finder is built, in
#1428.

**CF CRS finder.** Built in #1428, as `cf_crs` in
`lonboard/raster/_source/_xarray_grid.py`. The grid mapping is the coordinate
that `da.encoding["grid_mapping"]` or `da.attrs["grid_mapping"]` names, else
one called `spatial_ref`, and `pyproj.CRS.from_cf` reads its attrs. pyproj
does the convention work. rioxarray writes the grid mapping as `spatial_ref`,
with `grid_mapping` in the encoding of the array; GDAL names it for its
projection, such as `transverse_mercator` or `crs`; xarray writes it to a
netCDF or a Zarr file and reads it back. xarray keeps it as a coordinate of an
array only with `decode_coords="all"`: by default it is a data variable of the
Dataset, and `grid_mapping` is in `attrs`. A source of a `Dataset` or of a tree
makes each grid mapping that a variable names a coordinate, so
`XarraySource(xr.open_dataset(path))` needs no `decode_coords="all"`. A
`DataArray` does not hold the data variable, so a grid mapping that it names and
does not have raises an error that names `decode_coords="all"`, also when the
dims are named `lat` and `lon`. The GeoZarr attrs and a CF grid
mapping must state one CRS, compared with no regard to the order of its axes,
or the source raises an error that names `crs=`; the guess from the names of
longitude and latitude comes only with no CRS in the metadata. For a tree, the
GeoZarr attrs of the root or of a group come first, as in step 3. rioxarray
itself is not consulted: it would add an optional import for data the CF
finder handles, and its `rio.x_dim` raises `MissingSpatialDimensionError` for
dims named `lat` and `lon` (rioxarray 0.25.2). Tests on data in the form that
rioxarray and GDAL write, made with `pyproj.CRS.to_cf`, and on a Zarr store
that xarray writes; rioxarray is not a dependency of the tests: its releases
from 0.20 need Python 3.12 or later, and the CI of Lonboard tests 3.11, and
its releases from 0.24 need rasterio 1.5 and affine 3.

**Default renderer.** `render` becomes optional for 2-D arrays: a colormap
from the min to the max of the coarsest level, which is cheap to load, with
NaN and `_FillValue` transparent.

**A reader of Zarr arrays** (`from_zarr` in the plan of 2026-11-13) wraps a
`zarr.Array` or group with the same levels, using GeoZarr
`spatial:transform` and `proj:code` attrs for the grid, `arr.chunks` for
tile size, and `AsyncArray.getitem` for a native async read. Whether it is a
source too is open. Decided by Kyle on 2026-12-15: "when we have a direct Zarr
source that source should support either Zarr-python or Zarrista arrays".
[Zarrista](https://github.com/developmentseed/zarrista) is a low-level Zarr API
for Python, which binds to the Rust crate zarrs. Nothing is built for it yet.

**Zoom notice.** A small overlay in the widget when the view is below the
layer's `min_zoom`, like deck.gl-raster's example `ZoomNotice`.

**Sub-chunk tiles.** A tile is a whole number of chunks, except that a chunk
larger than 2048 px gives a 512 px tile. Whether a tile should instead be a
fraction of a large chunk, and how that interacts with the browser's tile
size hint, is a follow-up decision once real stores have been tried. With
xarray 2026.12.0, the 1448 px shards of the DEM give 1448 px tiles at
level 0.

## Forward compatibility

Fetching and drawing stay separate: a source fetches a tile, and `render`
draws it. The reply stays a tagged union; `arrays` is its variant for a
color. The grid trait says nothing about xarray: `XarraySource` gives an
`AffineTileset`, as `COGSource` does.

## Left to the builder

Exact error wording and test fixtures. Whether `mpu` is sent per level or
once is settled: each level carries it (step 1).
