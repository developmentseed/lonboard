# Raster tile caching design

**Date:** 2026-12-15
**PRs:** [#1432](https://github.com/developmentseed/lonboard/pull/1432) (step 1), [#1433](https://github.com/developmentseed/lonboard/pull/1433) (step 2) and [#1434](https://github.com/developmentseed/lonboard/pull/1434) (step 3), one stack. [#1359](https://github.com/developmentseed/lonboard/pull/1359) goes on top of it.
**Status:** Kyle accepted the recommendations on 2026-12-15 ("all of those recommendations sound good for now"). The page memory is a prototype in the PRs above. The disk caches are not started.
**Scope:** The data of the tiles of a `RasterLayer`, on the GPU, in the page, in the browser's disk storage, in the Python kernel and on Python's disk. Not in scope: a public API for caching, a change to the public API of deck.gl-raster, animation.
**Amended:** 2026-12-16: the choices are decided. A sharded Zarr array is the work of the later `ZarrSource`. The page memory is written and measured. It needs a small change in Python, because only #1359 named the arrays of a tile request.

**Amended:** 2026-12-16, in the review of #1431: a disk cache lives for one session only. So it needs no version of the data, and each source can have one. The first version has a disk cache, with a preliminary switch. The browser disk comes before the two levels of Python, because it can move to deck.gl-raster. Each source has a UUID for the keys of its arrays. Python keeps no chunks in its memory: it keeps them in files, which it maps into memory.

## The question

> Shouldn't it be instant to just set a new expression on `render`. That's crucial for us.

How should Lonboard cache raster tile data so that a change of `render`, of a parameter or of the view is instant when the data is already close? Kyle named the levels: "We have GPU, CPU, browser disk, and, in the case of Lonboard, Python disk." The memory of the Python kernel is a fifth one.

His rules for the answer:

- **Never show old data.** "It's ok and proper for the map to go blank temporarily IF the frontend doesn't have the required data." A coarser tile of the correct data is fine while a fine tile loads.
- **Fetch only what is missing.** "It should ideally ONLY fetch the new bands/attributes, not all the data."
- **Keep it internal.** No public API and no promise about caching, so that the design can move to deck.gl-raster later. The one exception is a preliminary switch for the disk cache (choice 2).
- **The target is data that comes from an object store over a network.** Data in memory needs no cache in Python, and a local file needs no disk cache.

## Choices

Kyle took the recommendation of each one "for now", and the review of #1431 changed choices 1 to 3. The alternatives stay here for a later change. Only choices 4, 5 and 6 affect the first PRs.

1. **How does a disk cache know that its data is current?** An object can change at the same URL.
   - *Decided:* the cache lives for one session, and the next session starts with an empty one. Kyle's words: "if you close JupyterLab and reopen it tomorrow, it shouldn't render yesterday's data". Here, a session is the life of the Python kernel. Lonboard does not check an object again within a session.
   - *Not taken:* data that stays on disk between sessions, with a version that Lonboard checks, such as an Icechunk snapshot or an `ETag`.
2. **Can a user turn the disk cache off?** It writes data, which can be private, to the disk.
   - *Decided:* yes, with a preliminary API, "so that we can start with a disk cache supported. We'll just specify that it isn't a public API and could change".
   - *Decided:* one switch for the whole kernel, in `lonboard.experimental`, on by default. It covers the browser disk and the Python disk. Kyle's words, of this proposal: "Yes, I like the idea of having configs in `lonboard.experimental`". The limits of the caches can go there too, when a user needs to change one.
3. **Which sources get a Python disk cache?**
   - *Decided:* each source that reads from a network, also an `XarraySource`. Kyle's words: "We already have key-values for a source. Like when a given chunk is fetched through Python, we could cache that." The cache belongs to the source object, so it needs no store and no URL.
4. **How much memory?**
   - *Decided:* 1 GiB for each cache, "as long as it gets cleaned up when the session ends": the arrays of each map in the page, the files of the browser disk, and the files of each kernel. Python keeps no chunks in its own memory, because the user needs that for the analysis. The GPU keeps the limit that it has: the trait `max_cache_byte_size`, 256 MiB for each layer.
   - *Alternative:* less, such as 512 MiB each, for small laptops and shared hubs. On a computer whose GPU uses the main memory, an array on the GPU and in the page takes that memory two times.
5. **Is a source that is made again new data?** This happens when a user runs a cell with `XarraySource(ds)` again.
   - *Recommended:* yes. Nothing is reused, so to run the cell again is also the way to refresh the data. The docs then advise one cell for the source and another for `render`.
   - *The cost:* a new source reads only metadata, but the old expressions and the old layer read the old source. So the user makes the expressions and the layer again too, and opens the `Dataset` again if its shape changed. Kyle: "maybe that's too heavy-handed".
   - *Possible later:* a preliminary method that drops the data of a source, in the kernel and in the page, and keeps the source, its expressions and its layers. It can be added with no break, when a user needs it.
   - *Alternative:* reuse the data when the arrays of the `Dataset` are the same objects. This works for `ds["air"]`. It does not work for `ds.isel(time=0)["air"]`, which is a new object at each call.
6. **What does the map show while the page computes new colors?** This takes about 0.1 s when the page has the arrays.
   - *Decided:* the complete old picture, and then the whole map changes in one step. Kyle's words: "it's ok to render old data temporarily but never as a **mix** of old data and new data". In that step, a tile shows its new colors, or goes blank if it lacks an array. If the browser refuses the new shader, the map goes blank and shows the error. Today it keeps the old colors, which breaks the rule.
   - *Alternative:* go blank at once. The map then flashes at each change of `render`.

## Short answer

- **The page is the level that matters, and it has no cache of arrays today.** Its only cache is the tile cache of deck.gl, which holds the arrays on the GPU in the form that one shader reads. A shader that reads other arrays drops everything.
- **Keep each array in the memory of the page, by its name and its tile.** A new `render` then uploads the arrays that the page has, and asks Python only for those that it lacks. In #1359 the tile request names its arrays already, and the first PR brings that to `main`.
- **Change the tiles in place.** deck.gl can empty one tile, load it again and show a coarser tile meanwhile. It needs no change in deck.gl or deck.gl-raster.
- **Next, give the page a second level on the browser's disk,** in OPFS. The page memory and this level are the two that can move to deck.gl-raster.
- **Then, keep decoded chunks in files of the kernel.** Today, tiles that share a chunk each read it from the store. Python maps the files, so they take no memory that the analysis of the user needs. This level is only for Lonboard.

## Today

At `c3c0cb9`, the head of #1359. I measured these on a tree of two variables, `DEM` and `hillshade`, with two tiles in view:

| New `render` | Tile requests | Arrays asked | What is really missing |
|---|---|---|---|
| The same variable, another formula | 0 | none | nothing |
| `DEM` → `hillshade` | 2 | `hillshade` | `hillshade` |
| → both | **2** | `DEM`, `hillshade` | nothing: the page had both before |
| Both, in the other order | **2** | `DEM`, `hillshade` | nothing |
| → `DEM` only | **2** | `DEM` | nothing |

The cause is [`canRun`](https://github.com/developmentseed/lonboard/blob/c3c0cb972e3ded7965b19147f60c69692fbf2782/src/gpu/raster/tile-runner.ts), which accepts a new shader only if it reads the same arrays in the same order. If not, `reloadTiles` makes a new deck.gl layer with an empty cache. A `COGSource` does not have this problem, because all bands of the file are one array.

Python has no cache. For each tile request it reads the store again:

| Tiles asked | Reads of chunks | Distinct chunks |
|---|---|---|
| One tile, two times | 2 | 1 |
| 4 tiles of 300 px, on chunks of 400 px | **9** | 4 |
| 16 tiles of 512 px, inside one chunk of 4096 px | **16** | 1 |

With the page memory, on the same tree, the five changes make 2 requests in place of 10: each tile asks for `hillshade` one time.

## The levels

| Level | What it keeps | Key | Where it lives | Limit | Build it? |
|---|---|---|---|---|---|
| **GPU** | The arrays that the current shader reads, and the colors | The tile of a layer | The tile cache of deck.gl, as today | `max_cache_byte_size`, 256 MiB per layer | exists |
| **Page memory** | Each array of a tile, as Python sent it, with its mask | Source, array name, `z`, `x`, `y` | The map, shared by its layers | 1 GiB per map | **first** |
| **Browser disk** | The same arrays | Source, array name, tile | The origin of the page, shared by its maps | 1 GiB, below the quota of the browser | **second** |
| **Python disk** | Each decoded chunk | Source, level, array, chunk | A temporary directory of the kernel, shared by all maps | 1 GiB per kernel | third |

Each level evicts what was used least recently.

### GPU

The GPU keeps only what the current shader reads. It does not need to keep other arrays, because an upload from the page is fast. For 16 tiles of 512 px, one `float32` array uploads in 19 ms, and the shader runs and gives its colors back in 33 ms.

If that becomes too slow, an array can stay on the GPU when only the others change. The runtime of raster-expr takes all the inputs of a tile in one call, but its `TileInputs` is a plain object, and one that I composed from two uploads gave the same colors. This is not part of the first step.

A lost device frees this level. The page memory stays valid.

### Page memory

- **The unit is one array of one tile,** with its mask. It is the buffer of the message, with no copy. The JupyterLab code for both of its protocols gives each buffer its own memory, so an evicted array frees its bytes. Another front end could share one block of memory between buffers, and then the count of bytes is too low.
- **The UUID of the source and the name of the array are the identity.** Each source gets a random UUID when it is made (#1433). The names alone are not enough: they come from a counter, such as `xarray-3/DEM`, which starts again in each kernel. The grid, the data type and the nodata value belong to the source, and they do not change.
- **It lives in the map.** Each map loads its own copy of the page code, so two layers of one map share the cache, and two maps do not. The files of the kernel serve a second map.
- **Nothing else invalidates an entry.** A source is a snapshot: to see data that changed, make a new source. A new kernel makes new sources, so it finds nothing old.
- **An error is not cached,** so a later load of the tile asks Python again.

### Python disk

Python has one level, and not a cache in memory with a disk behind it. Kyle: "How will we know when Python's memory is full? The user could be doing other things with their notebook analysis."

- **The unit is one decoded chunk of one array,** after the selection that the user made, such as one time step. For a `COGSource`, it is an internal tile of the file.
- **Python maps each file into memory,** and cuts the tiles from it. The operating system keeps the parts that are in use, and takes them back when another program or the analysis needs the memory. Lonboard does not have to know when the memory is full. I measured this with chunks of 64 MiB:

  | Step | Time, or memory of the process |
  |---|---|
  | Decode one chunk, with no download | 189 ms |
  | Write it to a file | 83 ms |
  | Cut a tile of 512 px from the file, the first time | **5 ms** |
  | Cut the same tile again | **0.15 ms** |
  | 8 chunks as arrays in memory | 512 MiB more |
  | 8 chunks as mapped files, all of them read | **0 MiB more** |

- **One read for each chunk.** A tile that needs a chunk that is being read waits for that read, and Python holds the chunk only until those tiles have it. This matters as much as the cache: 16 tiles inside one large chunk start 16 reads and 16 decodes today. It works also when the disk cache is off.
- **It lives for one session.** The files are in a temporary directory of the kernel, which deletes it at its end. A kernel that is killed cannot do that, so Lonboard also deletes the directories of kernels that no longer run.
- **The key has the UUID of the source,** so it needs no URL and no version, and a source that is made again reads the store again (choice 5). A kernel that runs through the night keeps its data until then.
- **A missing chunk is data too.** A store that gets new chunks during the session shows them only in a new source.
- **Data in memory and local files are not cached.** xarray has only a private test for the first, `_in_memory`, so the PR must choose between that and a check of its own.
- **A callback uses it too.** A new callback as `render` makes Python draw each tile again, and then it does not read the store again.
- **Some systems have the temporary directory in memory.** There, the files take memory, so Lonboard must use another directory or leave this level out.

A later `ZarrSource` opens its own store, so it can keep the compressed bytes of the store in place of decoded chunks. They take less space, and two time steps of one chunk share them.

### Browser disk

This level is the second part of the page memory, in the origin private file system (OPFS), for one session too. Kyle: "I'd suggest supporting the OPFS cache sooner than later. We really want to design this in a way that can be upstreamed to deck.gl-raster at some point."

- **What it adds to the page memory:** it keeps more than 1 GiB, it survives a reload of the page, and the maps of one source share it. In Lonboard, it saves the way from the kernel to the browser. In deck.gl-raster, which has no kernel, it saves the request to the store.
- **The key has the UUID of the source.** A new kernel makes new sources, so it never finds old data, also if the old files are still there. The kernel ID of Jupyter does not give this, because it stays the same after a restart of the kernel. In deck.gl-raster, the application gives this part of the key.
- **A worker writes each array after its tile draws,** and not only when the memory is full. Otherwise a reload of the page finds nothing. The bundle of Lonboard starts the worker of maplibre from a string already, so there is a way to ship one.
- **A tile asks the memory, then the disk, then Python.** Where the disk does not work, the page goes on without it and shows no error.

**OPFS is private from other sites, and not from everything else.** I tested this in Chromium and in Firefox:

| Who reads the file | Result |
|---|---|
| A page of another port, or of `127.0.0.1` in place of `localhost` | Cannot read it |
| Another path of the same origin, such as `/user/other` after `/lab` | **Can read it** |
| A program on the computer, in the profile directory of the browser | **Can read it:** the bytes are not encrypted |

So each extension of JupyterLab and the JavaScript of each notebook of the server can read it. The temporary directory of Python has about the same protection: each program of the same user can read it.

It has these limits:

- **It can disappear.** Storage is "best-effort" at first, and the browser [should clear it under storage pressure](https://storage.spec.whatwg.org/#storage-pressure). It then clears all the storage of the origin, and not only the files of Lonboard. So Lonboard keeps its limit, and it writes nothing more when the browser says that the quota is full.
- **The browser does not delete the files at the end of a session.** They were still there after I closed the browser and opened it again. So Lonboard deletes them itself:
  - Each page holds a [lock](https://w3c.github.io/web-locks/) for each source that it draws. The browser frees the lock when the page closes.
  - Each browser that has WebGPU has Web Locks and OPFS too, by the [compatibility data of MDN](https://github.com/mdn/browser-compat-data). If one of them is missing, the page uses no browser disk, and the page memory still works.
  - When a map starts, the page deletes the files of each source with no lock. The files of another notebook that is open stay. I tested both in Chromium and in Firefox.
  - The files of the last session stay until the next map on that server starts, or until the browser needs the space or the user clears the data of the site. That is 1 GiB at most for one server address. No later session reads them, because the key has the source. Kyle accepted this on 2026-12-16.
- **It belongs to one origin,** and the port is part of an origin. Jupyter on another port starts with an empty cache.
- **Some pages have none.** A page with an opaque origin, such as a sandboxed frame, [gets no storage](https://storage.spec.whatwg.org/#obtain-a-storage-key).
- **The fast file API works [only in a dedicated worker](https://fs.spec.whatwg.org/#api-filesystemfilehandle-createsyncaccesshandle),** so this needs a worker in the bundle of Lonboard.

The Cache API is no shortcut for deck.gl-raster either: [`put` refuses a response with status 206](https://w3c.github.io/ServiceWorker/#cache-put), which is the answer to a range request.

## What each action costs

This is with the page memory and the Python disk in place, and with no browser disk. With the browser disk, a reload of the page also needs no data from the kernel. "Run" is the shader and its colors back from the GPU: 33 ms for 16 tiles of 512 px.

| Action | GPU | Page memory | Python disk | Store |
|---|---|---|---|---|
| A parameter changes | run | – | – | – |
| New `render`, same arrays | compile, run | – | – | – |
| New `render`, arrays that the page has | compile, upload, run | **hit** | – | – |
| New `render`, one new array | compile, upload, run | hit for the others | asked for **the new array only** | only its chunks |
| Pan or zoom back | nothing, or upload and run | hit | – | – |
| Pan or zoom to a new place | upload, run | miss | hit for a shared chunk | the other chunks |
| A second layer of the source, same map | upload, run | **hit** | – | – |
| A second map of the source | upload, run | empty | **hit** | – |
| The page reloads, the kernel runs | upload, run | empty | **hit** | – |
| The source is made again | upload, run | miss | miss | all chunks in view |
| The kernel restarts | upload, run | empty | empty | all chunks in view |

The compile of a shader took 0.3 to 23 ms, and 147 ms for the first one after the browser started.

**One cost here is not a cache miss.** A parameter runs the shader on each tile that deck.gl keeps, also on hidden ones. With one `float32` array, 256 MiB holds about 113 tiles of 512 px, so after a long pan a step of a slider does about 7 times the work of 16 visible tiles. So a change runs only the visible tiles and empties the hidden ones. A hidden tile runs when it comes back, on its arrays in the page memory.

## How a new `render` works in the page

1. Compile the new shader. A newer `render` replaces this one, as today.
2. Take the tiles in view, and their coarser ancestors. Where the page memory has each array, upload the arrays and run the shader.
3. In one step, show the new colors and empty each other tile that the layer keeps. An empty tile frees its memory on the GPU.
4. deck.gl loads the empty tiles in view again. It draws a coarser tile that has the new colors, or nothing.
5. For each of those tiles, the page asks Python for the missing arrays only.

A tile that was loading during the change is not emptied. When its arrays arrive, it checks the newest shader, and it asks for another array if that shader needs one. It appears only when the rest of the map shows the same shader and the same values of the parameters, so the map is never a mix.

**To empty a tile** is to set its `content` to `null` and to call `setNeedsReload()`, on the `Tile2DHeader` that `onTileLoad` gives. I ran this on the `Tileset2D` of deck.gl 9.4.2:

- The tiles in view load again, and the coarser tiles show meanwhile.
- A hidden tile loads only when the view comes back to it.
- **deck.gl counts the bytes of a reloaded tile again** and does not subtract the old ones. With a limit in bytes, it then drops tiles too early. The page must add the bytes of the emptied tiles to the `maxCacheByteSize` that it passes. With that, no tile was dropped.
- deck.gl does not call `onTileUnload` for the old content, so the page must free it first.

The simple alternative is to keep `reloadTiles`, and to answer it from the page memory. It is a smaller change, but the map flashes blank at each change, and it loses the coarser tiles.

## Chunks and tiles

The grid of the tiles follows the chunks of the first variable. Four cases do not fit:

| Case | Today | Proposal |
|---|---|---|
| Another variable has other chunks | 9 reads of 4 chunks | Python disk: 4 reads |
| A chunk is larger than 2048 px | Tiles of 512 px, and each one reads the whole chunk | Python disk: 1 read |
| **The array is sharded** | **A tile is a whole shard:** 2048 px for inner chunks of 512 px, because xarray gives the shard as the preferred chunk | The later `ZarrSource` knows the shards, and its tiles follow the inner chunks |
| A chunk has many time steps | The next time step reads the same chunks again | The later `ZarrSource` keeps the bytes of the store |

**Rechunk in the kernel, and not in the page or for the GPU.** The kernel reads whole chunks and cuts tiles from them. The page then has one array for each tile, which is what the GPU draws. To cut in the page would send data that the map does not show.

A cache cannot fix the first view of a store that is made for analysis, with small chunks in space and long ones in time. Such a store needs a second copy with other chunks, which is the work of the person who makes the data ([deck.gl-raster#601](https://github.com/developmentseed/deck.gl-raster/issues/601)). Lonboard must not write one without a request.

## What can move to deck.gl-raster

Everything above works with the public API of deck.gl-raster 0.10. The design of [deck.gl-raster#516](https://github.com/developmentseed/deck.gl-raster/issues/516) has the same two steps, and Lonboard keeps them apart from the start:

| In Lonboard | In the design of #516 |
|---|---|
| Get the arrays of a tile, from the page memory or Python | `getTileData` |
| Upload the arrays, run the shader, make the textures | `makeTileResources` |
| Free them | `releaseTileResources` |
| The page memory, by the name of the array | The cache on the source, instead of on the layer |

The cache of the page is a module of its own, `src/tile-cache/`. It imports no widget, no deck.gl and no raster-expr. The browser disk goes into the same module, behind the same two steps: get an array by its key, and keep one. That module is the part that moves. The Python disk stays in Lonboard.

Two things need a better form upstream than Lonboard can give them:

- **A way to empty one tile.** Lonboard writes to a field of `Tile2DHeader`. deck.gl v10 rewrites `Tileset2D` ([deck.gl-raster#846](https://github.com/developmentseed/deck.gl-raster/issues/846)), so a test must fail if this stops to work.
- **The arrays that a render needs.** #516 has one `getTileData` for all data of a tile. Upstream needs a way to say that a new `renderTile` reads other arrays.

## Order of the work

1. **The page names the arrays of a tile request.** This part of #1359 comes first, so that the page can ask for one array.
2. **The page memory, and the change in place.** #1359 goes on top of it.
   - A reply with a mask and more than one array is an error for now, because the message does not say which array a mask belongs to. No source sends one yet.
3. **Only visible tiles run** for a change of a parameter.
4. **The browser disk,** in OPFS, with the preliminary switch.
5. **One read for each chunk** in the kernel, for the tiles that share it.
6. **The Python disk,** with the same switch.

**After step 2, #1359 can merge.** This is the time from the new value of `render` in Python until each of 16 tiles of 512 px shows it. The data is in the memory of Python, so a store on a network adds its own time to each request:

| New `render` | #1359 alone | With steps 1 to 3 |
|---|---|---|
| An array that the page never had | 0.9 s, 16 requests | 0.9 s, 16 requests |
| One array that the page had before | 0.9 s, 16 requests | **0.12 s, no request** |
| Two arrays that the page had before | 1.7 s, 16 requests | **0.15 s, no request** |

## What I would not build yet

- **A cache in the memory of Python.** The operating system does this for the mapped files.
- **Data that stays on disk between sessions** (choice 1).
- **Loading arrays before an expression reads them.** It costs network and memory for data that a user may not draw.
- **A coarse tile that is loaded only as a placeholder** ([deck.gl-raster#748](https://github.com/developmentseed/deck.gl-raster/issues/748)). It belongs upstream.
- **Arrays shared between maps in the page.** Each map has its own GPU device and its own copy of the code. The Python disk serves this case.
- **A cache of GPU arrays apart from the tiles.** The upload is too fast to need it.
- **New traits for the limits.** They would be a promise about caching. The switch of the disk cache says that it can change.

## How I measured

- **GPU times:** the WebGPU runtime of raster-expr 0.1.0-alpha.3 in headless Chromium, on an NVIDIA GTX 950, the median of 9 runs. For 8 tiles of 1024 px, an array uploads in 27 ms and a run takes 59 ms.
- **Requests:** a script that counts the calls of Python at #1359, in Chromium with a software GPU.
- **Mapped files:** chunks of 4096 px of `float32`, with the default compression of Zarr, on an NVMe disk with Linux.
- **Reads of chunks:** a Zarr store that counts its reads, with zarr-python 3.4.2 and xarray 2026.12.0, on a local disk.
- **Privacy of OPFS:** a page that writes a marker, other origins that read it, and a search for the marker in the profile directory, in Chromium and Firefox on Linux.
- **Tiles of deck.gl:** the class `Tileset2D` alone, in Node.
- **Time of a new `render`:** the prototype on top of #1359, on the same GPU, the median of 6 changes.

**Not run:** the widgets after a reload of the page, and front ends other than the test page of Solara. The factor of 7 for hidden tiles is a calculation.
