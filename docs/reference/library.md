# The file library

Indexing and searching your files by what's in them. Generated from the code by `docs/code-map/build.py`: edit the code's docstrings, or `docs/code-map/guide.json`, not this page.

[All reference pages](README.md) · [Code map](../code-map/index.html)

## atlas/library/

The local file library: indexes folders of documents, images, audio and notes into one SQLite file and searches them by meaning. It runs its heavy models in a separate process.

| File | What it's for |
|---|---|
| [__init__.py](#atlas-library) | Local multimodal library: index folders of documents, images and notes into one SQLite database (FTS5 keywords + sqlite-vec text and image spaces) and search them by meaning. |
| [config.py](#atlas-library-config) | Library settings. The text and image model ids are recorded in the database; opening it with different ones is refused (vectors from different models can't be compared), so change them with a rebuild. The other models only affect new extractions and can change freely. |
| [extract.py](#atlas-library-extract) | Turn one file into atoms (no database here). |
| [folders.py](#atlas-library-folders) | Which folders the library indexes and how: kinds of file, exclusions and caps per folder, plus the indexing preferences. Saved as `<data_dir>/library.json`, so they can be read without loading any model. |
| [indexer.py](#atlas-library-indexer) | Incremental indexing. |
| [jobs.py](#atlas-library-jobs) | Background indexing: one thread does all library writes, in batches, and can be paused, resumed or cancelled at any file boundary. |
| [layout.py](#atlas-library-layout) | Layout repair for OCR'd pages and borderless tables. |
| [manager.py](#atlas-library-manager) | The library as the desktop app runs it: folders and preferences (library.json), background indexing (in its own process, see worker.py; or a thread with ATLAS_LIBRARY_PROCESS=false), a file watcher, and the search tool's shared Library. The API and the Atlas tools both go through here. Opening the Library (torch, the models) waits until there is something to index or search. |
| [media.py](#atlas-library-media) | Audio and video through ffmpeg (must be on PATH): probe, decode speech audio, cut keyframes. |
| [models.py](#atlas-library-models) | The models behind the library, loaded lazily (each is only loaded when first needed) and shared: a text embedder, a SigLIP 2 image-text model, Florence-2 captions, Whisper speech recognition, a cross-encoder reranker and RapidOCR. On a GPU the vision and speech models run in float16. |
| [office.py](#atlas-library-office) | Word, PowerPoint and Excel (the OOXML formats: .docx, .pptx, .xlsx). |
| [search.py](#atlas-library-search) | Hybrid retrieval over the library. |
| [service.py](#atlas-library-service) | The library facade used by the CLI, the Atlas tool plugin and the demo server. |
| [store.py](#atlas-library-store) | SQLite storage for the library: one file holds everything. |
| [watch.py](#atlas-library-watch) | Keep the index current: watch the roots and re-index files after they stop changing. |
| [worker.py](#atlas-library-worker) | Indexing in its own process, so the models it runs (torch, OCR, Whisper, Florence-2) can't stall or crash the app, and the OS schedules it below everything the user is doing. |

<a id="atlas-library"></a>

### library

[`backend/src/atlas/library/__init__.py`](../../backend/src/atlas/library/__init__.py) · 16 lines

> Local multimodal library: index folders of documents, images and notes into one SQLite
> database (FTS5 keywords + sqlite-vec text and image spaces) and search them by meaning.
>
>     from atlas.library import Library, LibraryConfig
>     lib = Library(LibraryConfig(db_path=..., roots=[...]))
>     lib.index()                      # incremental: new, changed, renamed and deleted files
>     lib.search("security deposit")   # hybrid retrieval, rank fusion, cross-encoder rerank
>     lib.watch()                      # keep the index current while files change
>
> Needs the `library` extra: pip install -e ".[library]"

Uses: [library.config](library.md#atlas-library-config), [library.service](library.md#atlas-library-service)

Used by: [cli](entry-points.md#atlas-cli), [library.extract](library.md#atlas-library-extract), [library.manager](library.md#atlas-library-manager), [library.worker](library.md#atlas-library-worker)

<a id="atlas-library-config"></a>

### library.config

[`backend/src/atlas/library/config.py`](../../backend/src/atlas/library/config.py) · 58 lines

> Library settings. The text and image model ids are recorded in the database; opening it with
> different ones is refused (vectors from different models can't be compared), so change them with
> a rebuild. The other models only affect new extractions and can change freely.

#### class `LibraryConfig`

| Name | Arguments | What it does |
|---|---|---|
| [`__post_init__`](../../backend/src/atlas/library/config.py#L47) | `() → None` | Expand the paths, and take the roots from the folders when there are folders. |
| [`model_ids`](../../backend/src/atlas/library/config.py#L53) | `() → dict[str, str]` | The model behind each job (text, image, caption, rerank, speech), as recorded in the database. |

Constants: `PDF_EXT`, `IMAGE_EXT`, `TEXT_EXT`, `OFFICE_EXT`, `AUDIO_EXT`, `VIDEO_EXT`, `SUPPORTED_EXT`

Uses: [library.folders](library.md#atlas-library-folders)

Used by: [library](library.md#atlas-library), [library.extract](library.md#atlas-library-extract), [library.folders](library.md#atlas-library-folders), [library.indexer](library.md#atlas-library-indexer), [library.manager](library.md#atlas-library-manager), [library.models](library.md#atlas-library-models), [library.service](library.md#atlas-library-service)

<a id="atlas-library-extract"></a>

### library.extract

[`backend/src/atlas/library/extract.py`](../../backend/src/atlas/library/extract.py) · 384 lines

> Turn one file into atoms (no database here).
>
> Images go through the router first: metadata -> zero-shot labels from the image embedding ->
> text-area detector. Every image gets an image-space vector whatever the router decides; the
> route only chooses the extras (OCR, captions). PDFs are parsed from their text layer and only
> pages without one are OCR'd (with a recovery pass for missed lines and table rebuilding).
> Office files are parsed structurally; audio is transcribed; video becomes keyframes + transcript.

#### class `Draft`

#### class `Extracted`

#### class `Extractor`

| Name | Arguments | What it does |
|---|---|---|
| [`__init__`](../../backend/src/atlas/library/extract.py#L71) | `(cfg, hub) → None` | – |
| [`extract`](../../backend/src/atlas/library/extract.py#L76) | `(path, label) → Extracted` | Turn one file into atoms, by its kind: PDF, image, text, Word, PowerPoint, Excel, audio or video. |
| [`caption_figures`](../../backend/src/atlas/library/extract.py#L94) | `() → bool` | Figures inside documents are captioned only on a GPU (on CPU it would dominate indexing). |
| [`text`](../../backend/src/atlas/library/extract.py#L120) | `(path, label) → Extracted` | A plain text file, in chunks. |
| [`image`](../../backend/src/atlas/library/extract.py#L127) | `(path, label) → Extracted` | An image: sorted into photo, document, screenshot or chart, then captioned or read by OCR, with tags and camera details. |
| [`route`](../../backend/src/atlas/library/extract.py#L158) | `(path, img, vec, exif) → dict[str, Any]` | Decide what kind of image this is from its metadata, its file name, zero-shot labels and how much text it has: the kind, and the signals behind it. |
| [`router_prompts`](../../backend/src/atlas/library/extract.py#L188) | `() → tuple[np.ndarray, list[str]]` | The image-text vectors for the kinds of image, made once. |
| [`tags`](../../backend/src/atlas/library/extract.py#L195) | `(vec, k) → list[str]` | The labels that best describe an image, from its vector. |
| [`pdf`](../../backend/src/atlas/library/extract.py#L202) | `(path, label) → Extracted` | pypdfium2 reads the text layer, renders scanned pages for OCR and hands over embedded figures; pdfplumber (word positions, ruling lines) looks for tables on pages that can hold one. |
| [`docx`](../../backend/src/atlas/library/extract.py#L245) | `(path, label) → Extracted` | A Word document: sections under their heading path, tables, and pictures. |
| [`pptx`](../../backend/src/atlas/library/extract.py#L263) | `(path, label) → Extracted` | A PowerPoint deck: each slide with its speaker notes, and pictures. |
| [`xlsx`](../../backend/src/atlas/library/extract.py#L284) | `(path, label) → Extracted` | An Excel workbook: each sheet as markdown tables, the header row repeated in every block. |
| [`audio`](../../backend/src/atlas/library/extract.py#L310) | `(path, label) → Extracted` | An audio file: a time-stamped transcript (Whisper), in windows. |
| [`video`](../../backend/src/atlas/library/extract.py#L319) | `(path, label) → Extracted` | A video: a keyframe per shot (captioned and OCR'd) and a time-stamped transcript, so results jump to the moment. |

<details><summary>4 internal methods</summary>

| Name | Arguments | What it does |
|---|---|---|
| [`_figure`](../../backend/src/atlas/library/extract.py#L98) | `(label, img, page, where) → list[Draft]` | – |
| [`_ocr_document`](../../backend/src/atlas/library/extract.py#L104) | `(label, img, page, prefix, locator) → tuple[list[Draft], int, int]` | OCR a document image with the recovery pass, plus any tables rebuilt from the boxes. |
| [`_transcript`](../../backend/src/atlas/library/extract.py#L298) | `(path, label) → tuple[list[Draft], int]` | – |
| [`_meta`](../../backend/src/atlas/library/extract.py#L305) | `(label, info, kind) → Draft` | – |

</details>

#### Functions

| Name | Arguments | What it does |
|---|---|---|
| [`exif_info`](../../backend/src/atlas/library/extract.py#L363) | `(img) → dict[str, str]` | An image's camera make, model and date taken, from its EXIF data. |
| [`chunk`](../../backend/src/atlas/library/extract.py#L370) | `(text, size) → list[str]` | Split by paragraphs into ~size-character chunks; very long paragraphs get a small overlap. |

<details><summary>2 internal functions</summary>

| Name | Arguments | What it does |
|---|---|---|
| [`_jpeg`](../../backend/src/atlas/library/extract.py#L62) | `(img, max_side) → bytes` | – |
| [`_pdf_images`](../../backend/src/atlas/library/extract.py#L350) | `(page) → Iterator[Any]` | Embedded pictures big enough to be figures (not icons or rules), as RGB PIL images. |

</details>

Constants: `ROUTER_PROMPTS`, `TAGS`, `CAPTIONED`

Uses: [library](library.md#atlas-library), [library.config](library.md#atlas-library-config), [library.models](library.md#atlas-library-models)

Used by: [library.indexer](library.md#atlas-library-indexer)

<a id="atlas-library-folders"></a>

### library.folders

[`backend/src/atlas/library/folders.py`](../../backend/src/atlas/library/folders.py) · 197 lines

> Which folders the library indexes and how: kinds of file, exclusions and caps per folder, plus the
> indexing preferences. Saved as `<data_dir>/library.json`, so they can be read without loading any model.
>
> Also the one place that decides whether a file is eligible, shared by the indexer and the estimates.

#### class `Folder`

| Name | Arguments | What it does |
|---|---|---|
| [`root`](../../backend/src/atlas/library/folders.py#L50) | `() → Path` | The folder's path. |
| [`eligible`](../../backend/src/atlas/library/folders.py#L54) | `(path, size, default_max_mb) → bool` | Whether a file in this folder should be indexed: its kind, its size, and the folder's exclusions. |
| [`walk`](../../backend/src/atlas/library/folders.py#L67) | `(default_max_mb) → Iterator[tuple[Path, os.stat_result]]` | Eligible files with their stat, before the max_files cap. |

#### class `Preferences`

#### class `FolderStore`

library.json: the folders, the preferences and whether a scan was left unfinished.

| Name | Arguments | What it does |
|---|---|---|
| [`__init__`](../../backend/src/atlas/library/folders.py#L94) | `(path, seed_roots) → None` | – |
| [`save`](../../backend/src/atlas/library/folders.py#L113) | `() → None` | Write the folders and preferences to library.json (atomically). |
| [`get`](../../backend/src/atlas/library/folders.py#L122) | `(folder_id) → Folder \| None` | A folder by id, or None. |
| [`folder_of`](../../backend/src/atlas/library/folders.py#L126) | `(path) → Folder \| None` | The folder a path is in, or None. |

#### Functions

| Name | Arguments | What it does |
|---|---|---|
| [`kind_of`](../../backend/src/atlas/library/folders.py#L28) | `(path) → str \| None` | Which kind of file this is (document, image, audio…), by its extension; None if the library doesn't read it. |
| [`blocked`](../../backend/src/atlas/library/folders.py#L34) | `(name) → bool` | Hidden and system folders are never indexed. |
| [`check_folder`](../../backend/src/atlas/library/folders.py#L131) | `(raw, existing, data_dir) → Path` | A folder the user may add: exists, isn't a whole drive, isn't Atlas's data, doesn't overlap another. |
| [`estimate`](../../backend/src/atlas/library/folders.py#L156) | `(folder, default_max_mb, time_limit_s) → dict[str, Any]` | How much a folder holds, counted quickly (stops after time_limit_s with a lower bound). |
| [`download_mb`](../../backend/src/atlas/library/folders.py#L181) | `(kinds, model_ids) → int` | About how much a first scan of these kinds downloads: the models not yet in the Hugging Face cache. |
| [`rough_seconds`](../../backend/src/atlas/library/folders.py#L194) | `(by_kind) → float` | A rough guess at how long indexing takes, from how many files of each kind and how many megabytes. |

Constants: `PRIORITY`, `FORMAT`, `BLOCKED_DIRS`, `NEEDS_MODELS`, `MODEL_MB`, `_SECONDS`

Uses: [library.config](library.md#atlas-library-config)

Used by: [library.config](library.md#atlas-library-config), [library.indexer](library.md#atlas-library-indexer), [library.manager](library.md#atlas-library-manager), [library.worker](library.md#atlas-library-worker)

<a id="atlas-library-indexer"></a>

### library.indexer

[`backend/src/atlas/library/indexer.py`](../../backend/src/atlas/library/indexer.py) · 203 lines

> Incremental indexing.
>
> For each supported file under the roots:
>     same size and mtime as stored          -> unchanged (no work)
>     changed metadata but same sha256       -> touch (no work)
>     new path, content of a vanished record -> rename (atoms and vectors kept)
>     otherwise                              -> extract, embed, and replace in one transaction
> Records whose files are gone (or no longer match their folder's rules) are removed. A failing file is
> recorded and retried next scan. Each file commits on its own, so an interrupted scan resumes where it stopped.
> Which files count is decided by the folder rules (folders.py); `plan()` lists them for the job runner.

#### class `ScanReport`

| Name | Arguments | What it does |
|---|---|---|
| [`summary`](../../backend/src/atlas/library/indexer.py#L41) | `() → str` | The scan in one line: added, updated, renamed, removed, unchanged and failed, and how long it took. |

#### class `Planned`

#### class `Indexer`

| Name | Arguments | What it does |
|---|---|---|
| [`__init__`](../../backend/src/atlas/library/indexer.py#L66) | `(cfg, store, hub) → None` | – |
| [`folders`](../../backend/src/atlas/library/indexer.py#L72) | `() → list[Folder]` | The folders to index: the configured ones, or the roots with the default rules. |
| [`folder_of`](../../backend/src/atlas/library/indexer.py#L76) | `(path) → Folder \| None` | The folder a path is in, or None. |
| [`eligible`](../../backend/src/atlas/library/indexer.py#L80) | `(path) → bool` | Whether a file should be indexed (in a folder, a regular file, and allowed by the folder's rules). |
| [`root_of`](../../backend/src/atlas/library/indexer.py#L88) | `(path) → Path \| None` | The folder root a path is in, or None. |
| [`label`](../../backend/src/atlas/library/indexer.py#L93) | `(path) → str` | A file's name as results show it: its path inside its folder. |
| [`plan`](../../backend/src/atlas/library/indexer.py#L98) | `() → list[Planned]` | Every file the folders' rules include (each folder capped to its newest max_files), quick kinds first and newest first within a kind, so the most useful files are searchable soonest. |
| [`walk`](../../backend/src/atlas/library/indexer.py#L110) | `() → Iterator[Path]` | Every file the next scan would look at. |
| [`is_current`](../../backend/src/atlas/library/indexer.py#L115) | `(f) → bool` | Indexed already with this size and mtime (the cheap check; no hashing). |
| [`scan`](../../backend/src/atlas/library/indexer.py#L121) | `(progress) → ScanReport` | Index every planned file that changed, then remove what's gone; the report. |
| [`prune`](../../backend/src/atlas/library/indexer.py#L131) | `(seen) → list[str]` | Drops records under the folders that a complete plan didn't include (deleted, or now excluded). |
| [`remove_under`](../../backend/src/atlas/library/indexer.py#L138) | `(root) → int` | Forgets every file under a folder that was removed from the library. |
| [`index_path`](../../backend/src/atlas/library/indexer.py#L145) | `(path, progress) → ScanReport` | One path changed (from the watcher): index it, or drop it if it's gone. |
| [`index_file`](../../backend/src/atlas/library/indexer.py#L155) | `(p, report, progress) → None` | Index one file: skipped if unchanged, a rename if its content is already known, otherwise extracted and stored. |

<details><summary>1 internal method</summary>

| Name | Arguments | What it does |
|---|---|---|
| [`_embed`](../../backend/src/atlas/library/indexer.py#L193) | `(drafts) → list[AtomRow]` | – |

</details>

#### Functions

| Name | Arguments | What it does |
|---|---|---|
| [`sha256`](../../backend/src/atlas/library/indexer.py#L56) | `(path) → str` | A file's SHA-256, read in blocks. |

Uses: [library.config](library.md#atlas-library-config), [library.extract](library.md#atlas-library-extract), [library.folders](library.md#atlas-library-folders), [library.models](library.md#atlas-library-models), [library.store](library.md#atlas-library-store)

Used by: [library.jobs](library.md#atlas-library-jobs), [library.service](library.md#atlas-library-service), [library.watch](library.md#atlas-library-watch)

<a id="atlas-library-jobs"></a>

### library.jobs

[`backend/src/atlas/library/jobs.py`](../../backend/src/atlas/library/jobs.py) · 248 lines

> Background indexing: one thread does all library writes, in batches, and can be paused, resumed or
> cancelled at any file boundary.
>
>     plan     list what the folders' rules include and which of those need work (cheap: size + mtime)
>     index    work through them in batches, quick kinds first. Every file commits on its own, so stopping,
>              a crash or quitting the app loses at most the file in progress; the next scan carries on.
>     prune    after a complete pass, drop records of files that are gone or no longer included
>
> Between files it honours pause and cancel, waits while on battery (when asked to), and in gentle mode
> rests as long as the last file took, so the computer stays responsive. Changed files reported by the
> watcher are indexed one by one while no scan runs.

#### class `Engine(Protocol)`

What the runner needs from the library (the Indexer has all of it).

| Name | Arguments | What it does |
|---|---|---|
| [`plan`](../../backend/src/atlas/library/jobs.py#L32) | `() → list[Planned]` | The files a scan should look at, in order. |
| [`is_current`](../../backend/src/atlas/library/jobs.py#L34) | `(f) → bool` | Whether a planned file is already indexed as it is now. |
| [`index_file`](../../backend/src/atlas/library/jobs.py#L36) | `(p, report, progress) → None` | Index one file into the report. |
| [`index_path`](../../backend/src/atlas/library/jobs.py#L38) | `(path, progress) → ScanReport` | Index one path (a file that changed); the report. |
| [`prune`](../../backend/src/atlas/library/jobs.py#L40) | `(seen) → list[str]` | Remove indexed files that weren't seen in the scan; their paths. |
| [`remove_under`](../../backend/src/atlas/library/jobs.py#L42) | `(root) → int` | Remove everything indexed under a folder; how many files. |

#### class `Progress`

#### class `Cancelled(Exception)`

#### class `IndexRunner`

| Name | Arguments | What it does |
|---|---|---|
| [`__init__`](../../backend/src/atlas/library/jobs.py#L71) | `(open_engine, *, prefs, on_battery, on_state, debounce_s) → None` | – |
| [`start`](../../backend/src/atlas/library/jobs.py#L89) | `() → None` | Start the indexing thread. |
| [`stop`](../../backend/src/atlas/library/jobs.py#L94) | `(timeout) → None` | Stop the indexing thread, waiting up to `timeout` seconds. |
| [`scan`](../../backend/src/atlas/library/jobs.py#L101) | `() → None` | Ask for a scan. |
| [`remove`](../../backend/src/atlas/library/jobs.py#L107) | `(root) → None` | Ask for everything under a folder to be removed from the index. |
| [`pause`](../../backend/src/atlas/library/jobs.py#L111) | `() → None` | Pause at the next file boundary. |
| [`resume`](../../backend/src/atlas/library/jobs.py#L116) | `() → None` | Carry on after a pause. |
| [`cancel`](../../backend/src/atlas/library/jobs.py#L121) | `() → None` | Stop the current scan at the next file boundary. |
| [`touch`](../../backend/src/atlas/library/jobs.py#L127) | `(path) → None` | Note that a file changed, to index it once it stops changing. |
| [`reload`](../../backend/src/atlas/library/jobs.py#L132) | `() → None` | Folders or preferences changed: nothing to do, this thread shares the manager's objects. |
| [`running`](../../backend/src/atlas/library/jobs.py#L136) | `() → bool` | Whether the indexing thread has started. |
| [`paused`](../../backend/src/atlas/library/jobs.py#L141) | `() → bool` | Whether indexing is paused. |
| [`snapshot`](../../backend/src/atlas/library/jobs.py#L145) | `() → dict[str, Any]` | The job's progress for the app: state, counts, batch and ETA. |
| [`engine`](../../backend/src/atlas/library/jobs.py#L153) | `() → Engine` | The indexing engine, opened (and its models loaded) on first use. |

<details><summary>5 internal methods</summary>

| Name | Arguments | What it does |
|---|---|---|
| [`_loop`](../../backend/src/atlas/library/jobs.py#L160) | `() → None` | – |
| [`_scan`](../../backend/src/atlas/library/jobs.py#L185) | `() → None` | – |
| [`_changed_files`](../../backend/src/atlas/library/jobs.py#L219) | `() → None` | – |
| [`_checkpoint`](../../backend/src/atlas/library/jobs.py#L229) | `() → None` | Between files: stop if cancelled; wait while paused or (if asked) on battery. |
| [`_rest`](../../backend/src/atlas/library/jobs.py#L246) | `(seconds) → None` | – |

</details>

Uses: [library.indexer](library.md#atlas-library-indexer)

Used by: [library.manager](library.md#atlas-library-manager), [library.worker](library.md#atlas-library-worker)

<a id="atlas-library-layout"></a>

### library.layout

[`backend/src/atlas/library/layout.py`](../../backend/src/atlas/library/layout.py) · 185 lines

> Layout repair for OCR'd pages and borderless tables.
>
> recover_lines   OCR detectors miss lines (low contrast, a line squeezed against the next one).
>                 Find horizontal bands of ink that no OCR box covers and read just those strips.
> ocr_tables      Rebuild tables from OCR boxes on scans: group boxes into rows by height, keep runs
>                 of rows whose cells line up in the same columns, emit markdown.
> pdf_tables      Digital PDFs (pdfplumber pages): ruled tables from their lines, borderless ones by aligning
>                 text segments with the same row/column logic as ocr_tables. Cheap checks gate both.

#### Functions

| Name | Arguments | What it does |
|---|---|---|
| [`respace`](../../backend/src/atlas/library/layout.py#L21) | `(text, min_run) → str` | OCR models often drop the spaces between words ("Thedepositwillbereturned"), which breaks keyword search and confuses embeddings. Re-split long letter runs with English word frequencies. Codes (digits mixed with capitals, no lowercase: GSTIN29ABCDE1234F1Z5) are left untouched. |
| [`markdown_table`](../../backend/src/atlas/library/layout.py#L36) | `(rows) → str` | Rows as a markdown table, the first row as the header, short rows padded. |
| [`recover_lines`](../../backend/src/atlas/library/layout.py#L49) | `(image, lines, read, min_band_px) → list[dict[str, Any]]` | Return OCR lines for ink bands the first pass missed (empty if it missed nothing). Only meaningful on light pages (scans, page renders); dark photos are ink everywhere. |
| [`ocr_tables`](../../backend/src/atlas/library/layout.py#L81) | `(lines, min_rows) → list[list[list[str]]]` | Tables hidden in OCR output: runs of >= min_rows rows that split into the same columns. |
| [`horizontal_rules`](../../backend/src/atlas/library/layout.py#L121) | `(page, min_width) → int` | Long horizontal lines on the page (tables from Word, Excel and LaTeX draw them). |
| [`pdf_tables`](../../backend/src/atlas/library/layout.py#L128) | `(page) → list[list[list[str]]]` | Tables on a digital PDF page, ruled or borderless. Only pages that can hold a table are searched: 3+ horizontal rules, or rows that split into 3+ columns. |
| [`text_segments`](../../backend/src/atlas/library/layout.py#L150) | `(page, gap_pt) → list[dict[str, Any]]` | Words joined into runs on each line, split where the gap is wider than a space or two: in a borderless table each run is one cell. Shaped like OCR lines, so ocr_tables can rebuild the rows. |
| [`looks_tabular`](../../backend/src/atlas/library/layout.py#L173) | `(page, min_rows, gap_pt) → bool` | Cheap check before the alignment search: at least `min_rows` text rows that split into 3+ columns (two wide gaps). Two-column page layouts have one gap per row, so they don't count. |

<details><summary>2 internal functions</summary>

| Name | Arguments | What it does |
|---|---|---|
| [`_y_range`](../../backend/src/atlas/library/layout.py#L44) | `(box) → tuple[float, float]` | – |
| [`_same_columns`](../../backend/src/atlas/library/layout.py#L115) | `(a, b, tol) → bool` | – |

</details>

Constants: `_WORDISH`

Used by: [library.models](library.md#atlas-library-models), [library.office](library.md#atlas-library-office)

<a id="atlas-library-manager"></a>

### library.manager

[`backend/src/atlas/library/manager.py`](../../backend/src/atlas/library/manager.py) · 235 lines

> The library as the desktop app runs it: folders and preferences (library.json), background indexing
> (in its own process, see worker.py; or a thread with ATLAS_LIBRARY_PROCESS=false), a file watcher, and
> the search tool's shared Library. The API and the Atlas tools both go through here. Opening the Library
> (torch, the models) waits until there is something to index or search.

#### class `LibraryUnavailable(RuntimeError)`

#### class `LibraryManager`

| Name | Arguments | What it does |
|---|---|---|
| [`__init__`](../../backend/src/atlas/library/manager.py#L31) | `(settings) → None` | – |
| [`start`](../../backend/src/atlas/library/manager.py#L47) | `() → None` | Start background indexing and watching for changes, as the preferences say. |
| [`stop`](../../backend/src/atlas/library/manager.py#L58) | `() → None` | Stop watching and indexing. |
| [`get`](../../backend/src/atlas/library/manager.py#L67) | `() → Any` | The shared Library (for search and for the runner), opened on first use. |
| [`overview`](../../backend/src/atlas/library/manager.py#L79) | `() → dict[str, Any]` | Everything the Library screen shows: folders with their counts, preferences, the job's progress. |
| [`failures`](../../backend/src/atlas/library/manager.py#L88) | `() → list[dict[str, Any]]` | Files that couldn't be indexed, and why. |
| [`suggestions`](../../backend/src/atlas/library/manager.py#L95) | `() → list[dict[str, Any]]` | Usual folders on this computer worth indexing (Documents, Pictures…), and whether each is added. |
| [`browse`](../../backend/src/atlas/library/manager.py#L102) | `(raw) → dict[str, Any]` | Sub-folders of a folder, for picking one in the browser (no files are listed). |
| [`estimate`](../../backend/src/atlas/library/manager.py#L114) | `(path, kinds, exclude, max_files) → dict[str, Any]` | How many files of each kind a folder has, and roughly how long indexing it would take. |
| [`add_folder`](../../backend/src/atlas/library/manager.py#L124) | `(path, *, kinds, exclude, max_files, max_file_mb, scan) → Folder` | Add a folder to index, with its rules, and start scanning it. |
| [`update_folder`](../../backend/src/atlas/library/manager.py#L137) | `(folder_id, changes, *, scan) → Folder` | Change a folder's file kinds, exclusions or limits, and rescan. |
| [`remove_folder`](../../backend/src/atlas/library/manager.py#L148) | `(folder_id, *, forget) → None` | Stop indexing a folder; by default, also remove what was indexed from it. |
| [`set_preferences`](../../backend/src/atlas/library/manager.py#L156) | `(changes) → Preferences` | Change how indexing runs (gentle or fast, only on power, watching, rescan interval). |

<details><summary>7 internal methods</summary>

| Name | Arguments | What it does |
|---|---|---|
| [`_require`](../../backend/src/atlas/library/manager.py#L168) | `() → None` | – |
| [`_folder`](../../backend/src/atlas/library/manager.py#L172) | `(folder_id) → Folder` | – |
| [`_changed`](../../backend/src/atlas/library/manager.py#L178) | `() → None` | – |
| [`_remember`](../../backend/src/atlas/library/manager.py#L185) | `(state) → None` | – |
| [`_max_mb`](../../backend/src/atlas/library/manager.py#L189) | `() → int` | – |
| [`_indexed_counts`](../../backend/src/atlas/library/manager.py#L193) | `() → dict[str, int]` | – |
| [`_watch`](../../backend/src/atlas/library/manager.py#L198) | `() → None` | (Re)starts the file watcher on the current folders, if watching is on. |

</details>

#### Functions

<details><summary>1 internal function</summary>

| Name | Arguments | What it does |
|---|---|---|
| [`_kinds`](../../backend/src/atlas/library/manager.py#L228) | `(kinds) → list[str]` | – |

</details>

Constants: `NEEDS`, `SUGGESTED`

Uses: [infra.system](infra.md#atlas-infra-system), [library](library.md#atlas-library), [library.config](library.md#atlas-library-config), [library.folders](library.md#atlas-library-folders), [library.jobs](library.md#atlas-library-jobs), [library.worker](library.md#atlas-library-worker)

Used by: [api.v1.library](entry-points.md#atlas-api-v1-library), [plugins.library](integrations-and-plugins.md#atlas-plugins-library)

<a id="atlas-library-media"></a>

### library.media

[`backend/src/atlas/library/media.py`](../../backend/src/atlas/library/media.py) · 87 lines

> Audio and video through ffmpeg (must be on PATH): probe, decode speech audio, cut keyframes.
>
> Keyframes: one at the start, one at every shot change (ffmpeg's scene score), and at least one
> every `max_gap_s` inside long shots, capped at `max_frames`.

#### Functions

| Name | Arguments | What it does |
|---|---|---|
| [`probe`](../../backend/src/atlas/library/media.py#L26) | `(path) → dict[str, Any]` | An audio or video file's length, tags, and whether it has sound and pictures (ffprobe). |
| [`load_audio`](../../backend/src/atlas/library/media.py#L42) | `(path, sr) → np.ndarray` | Mono float32 PCM at `sr` Hz. |
| [`keyframes`](../../backend/src/atlas/library/media.py#L51) | `(path, *, threshold, max_gap_s, max_frames) → list[tuple[float, Any]]` | [(seconds, PIL image)] for the start, each shot change, and long shots every max_gap_s. |
| [`clock`](../../backend/src/atlas/library/media.py#L71) | `(seconds) → str` | Seconds as a clock time: m:ss, or h:mm:ss. |
| [`windows`](../../backend/src/atlas/library/media.py#L77) | `(segments, window_s) → list[dict[str, Any]]` | Merge Whisper segments into ~window_s windows that keep their start and end times. |

<details><summary>1 internal function</summary>

| Name | Arguments | What it does |
|---|---|---|
| [`_tool`](../../backend/src/atlas/library/media.py#L19) | `(name) → str` | – |

</details>

<a id="atlas-library-models"></a>

### library.models

[`backend/src/atlas/library/models.py`](../../backend/src/atlas/library/models.py) · 189 lines

> The models behind the library, loaded lazily (each is only loaded when first needed) and
> shared: a text embedder, a SigLIP 2 image-text model, Florence-2 captions, Whisper speech
> recognition, a cross-encoder reranker and RapidOCR. On a GPU the vision and speech models run
> in float16.

#### class `ModelHub`

| Name | Arguments | What it does |
|---|---|---|
| [`__init__`](../../backend/src/atlas/library/models.py#L16) | `(cfg) → None` | – |
| [`text`](../../backend/src/atlas/library/models.py#L40) | `() → Any` | The text embedding model, loaded on first use. |
| [`text_dim`](../../backend/src/atlas/library/models.py#L49) | `() → int` | The length of the text model's vectors. |
| [`embed_text`](../../backend/src/atlas/library/models.py#L55) | `(texts, *, query) → np.ndarray` | Normalised text vectors; `query` adds the retrieval instruction bge models expect for searches. |
| [`image_dim`](../../backend/src/atlas/library/models.py#L73) | `() → int` | The length of the image model's vectors. |
| [`embed_images`](../../backend/src/atlas/library/models.py#L82) | `(images, batch) → np.ndarray` | Normalised image vectors (SigLIP 2), in batches. |
| [`embed_image_queries`](../../backend/src/atlas/library/models.py#L93) | `(texts) → np.ndarray` | Vectors for texts in the image space, to find pictures by description. |
| [`match_prob`](../../backend/src/atlas/library/models.py#L101) | `(cos) → np.ndarray` | SigLIP is trained with a sigmoid loss: p(text matches image) = sigmoid(scale * cos + bias). |
| [`caption`](../../backend/src/atlas/library/models.py#L108) | `(image, *, fast) → str` | Photos get the configured detail; `fast` (figures inside documents) uses the quick settings. |
| [`transcribe`](../../backend/src/atlas/library/models.py#L124) | `(audio, sr) → list[dict[str, Any]]` | Whisper with timestamps: [{start, end, text}] in seconds. |
| [`rerank`](../../backend/src/atlas/library/models.py#L144) | `(query, docs) → np.ndarray` | A relevance score for each document against the query (cross-encoder). |
| [`ocr`](../../backend/src/atlas/library/models.py#L157) | `() → Any` | The OCR engine, loaded on first use. |
| [`read_text`](../../backend/src/atlas/library/models.py#L165) | `(image, offset) → list[dict[str, Any]]` | The text in an image: each line with its box, shifted by `offset`, run-together words re-split. |
| [`text_boxes`](../../backend/src/atlas/library/models.py#L174) | `(image, max_side) → tuple[float, int]` | Detection only (no reading): share of the image covered by text, and how many boxes. |

<details><summary>3 internal methods</summary>

| Name | Arguments | What it does |
|---|---|---|
| [`_half`](../../backend/src/atlas/library/models.py#L32) | `(inputs) → Any` | – |
| [`_vision`](../../backend/src/atlas/library/models.py#L64) | `() → tuple[Any, Any]` | – |
| [`_features`](../../backend/src/atlas/library/models.py#L79) | `(out) → Any` | – |

</details>

#### Functions

<details><summary>1 internal function</summary>

| Name | Arguments | What it does |
|---|---|---|
| [`_poly_area`](../../backend/src/atlas/library/models.py#L186) | `(pts) → float` | – |

</details>

Uses: [library.config](library.md#atlas-library-config), [library.layout](library.md#atlas-library-layout)

Used by: [library.extract](library.md#atlas-library-extract), [library.indexer](library.md#atlas-library-indexer), [library.search](library.md#atlas-library-search), [library.service](library.md#atlas-library-service)

<a id="atlas-library-office"></a>

### library.office

[`backend/src/atlas/library/office.py`](../../backend/src/atlas/library/office.py) · 121 lines

> Word, PowerPoint and Excel (the OOXML formats: .docx, .pptx, .xlsx).
>
> Word        paragraphs grouped under their heading path ("Report › Costs › Labour"), tables as
>             markdown, embedded pictures as figures.
> PowerPoint  one unit per slide: title, body text, tables, speaker notes; pictures as figures.
> Excel       each sheet as markdown tables of N rows with the header row repeated, so every
>             chunk still says what its columns mean.

#### Functions

| Name | Arguments | What it does |
|---|---|---|
| [`docx`](../../backend/src/atlas/library/office.py#L28) | `(path) → dict[str, Any]` | A Word document's metadata, sections (under their heading path), tables and pictures. |
| [`pptx`](../../backend/src/atlas/library/office.py#L60) | `(path) → dict[str, Any]` | A PowerPoint deck's slides, each with its text, tables, speaker notes and pictures. |
| [`xlsx`](../../backend/src/atlas/library/office.py#L92) | `(path, max_rows, rows_per_atom) → dict[str, Any]` | An Excel workbook's sheets, as blocks of rows (up to `max_rows` per sheet). |

<details><summary>1 internal function</summary>

| Name | Arguments | What it does |
|---|---|---|
| [`_picture`](../../backend/src/atlas/library/office.py#L19) | `(blob) → Any` | – |

</details>

Uses: [library.layout](library.md#atlas-library-layout)

<a id="atlas-library-search"></a>

### library.search

[`backend/src/atlas/library/search.py`](../../backend/src/atlas/library/search.py) · 101 lines

> Hybrid retrieval over the library.
>
> 1. The query is embedded twice: into the text space (bge) and the image space (SigLIP text tower).
> 2. Three ranked lists: text-space KNN, image-space KNN, FTS5 keywords. Each space keeps its own
>    list because raw scores aren't comparable across spaces (the modality gap).
> 3. Reciprocal rank fusion, then atoms are grouped by file (best atom + a capped bonus).
> 4. The top candidates are reranked by a cross-encoder reading the query next to each file's best
>    evidence (chunk, OCR text, caption); the final score blends rerank and fusion.

#### class `Searcher`

| Name | Arguments | What it does |
|---|---|---|
| [`__init__`](../../backend/src/atlas/library/search.py#L28) | `(store, hub) → None` | – |
| [`search`](../../backend/src/atlas/library/search.py#L31) | `(query, k, *, rerank, candidates) → dict[str, Any]` | Find files by what's in them: keywords, text meaning and image meaning merged, then reranked; each result points inside its file. |

<details><summary>1 internal method</summary>

| Name | Arguments | What it does |
|---|---|---|
| [`_evidence`](../../backend/src/atlas/library/search.py#L93) | `(file_id, f) → str` | What the reranker reads for a file: its matched text atoms, plus caption/tags for images. |

</details>

Constants: `TEXT_MIN_COS`, `IMAGE_MIN_PROB`, `RRF_K`, `EVIDENCE_KINDS`

Uses: [library.models](library.md#atlas-library-models), [library.store](library.md#atlas-library-store)

Used by: [library.service](library.md#atlas-library-service)

<a id="atlas-library-service"></a>

### library.service

[`backend/src/atlas/library/service.py`](../../backend/src/atlas/library/service.py) · 57 lines

> The library facade used by the CLI, the Atlas tool plugin and the demo server.

#### class `Library`

| Name | Arguments | What it does |
|---|---|---|
| [`__init__`](../../backend/src/atlas/library/service.py#L16) | `(cfg, *, rebuild) → None` | – |
| [`from_settings`](../../backend/src/atlas/library/service.py#L29) | `(settings, **kw) → Library` | The library as Atlas's settings describe it. |
| [`index`](../../backend/src/atlas/library/service.py#L33) | `(progress) → ScanReport` | Scan and index the folders; the report. |
| [`search`](../../backend/src/atlas/library/service.py#L37) | `(query, k, **kw) → dict[str, Any]` | Search the library. |
| [`watch`](../../backend/src/atlas/library/service.py#L41) | `(*, initial_scan, on_change, rescan_s) → Watcher` | Watch the folders and index files after they stop changing, with a periodic rescan. |
| [`stats`](../../backend/src/atlas/library/service.py#L48) | `() → dict[str, Any]` | How much is indexed, which folders, and which device the models run on. |
| [`close`](../../backend/src/atlas/library/service.py#L52) | `() → None` | Stop watching and close the database. |

Uses: [library.config](library.md#atlas-library-config), [library.indexer](library.md#atlas-library-indexer), [library.models](library.md#atlas-library-models), [library.search](library.md#atlas-library-search), [library.store](library.md#atlas-library-store), [library.watch](library.md#atlas-library-watch)

Used by: [library](library.md#atlas-library)

<a id="atlas-library-store"></a>

### library.store

[`backend/src/atlas/library/store.py`](../../backend/src/atlas/library/store.py) · 325 lines

> SQLite storage for the library: one file holds everything.
>
>     files       one row per indexed file (path, size, mtime, sha256, how it was routed)
>     atoms       searchable parts of a file: text chunk, table, OCR text, caption, tags, photo,
>                 figure. Locators (page, OCR boxes) and figure images are stored with them.
>     atoms_fts   FTS5 keyword index over atoms.text, kept in sync by triggers
>     vec_text    sqlite-vec cosine index for the text space    (atom_id -> float[d])
>     vec_image   sqlite-vec cosine index for the image space   (atom_id -> float[d])
>     meta        schema version, model ids and vector sizes
>
> Writes for one file happen in one transaction, so a crash never leaves half a file indexed.

#### class `ModelMismatch(RuntimeError)`

The database was built with other models; its vectors can't be compared with new ones.

#### class `AtomRow`

#### class `FileRow`

#### class `LibraryStore`

| Name | Arguments | What it does |
|---|---|---|
| [`__init__`](../../backend/src/atlas/library/store.py#L65) | `(db_path, model_ids, dims) → None` | – |
| [`exists`](../../backend/src/atlas/library/store.py#L129) | `(db_path) → bool` | Whether a library database exists there and isn't empty. |
| [`tx`](../../backend/src/atlas/library/store.py#L134) | `() → Iterator[sqlite3.Connection]` | A write transaction (one at a time). |
| [`close`](../../backend/src/atlas/library/store.py#L145) | `() → None` | Close the database. |
| [`file_by_path`](../../backend/src/atlas/library/store.py#L157) | `(path) → FileRow \| None` | An indexed file by path, or None. |
| [`file_by_id`](../../backend/src/atlas/library/store.py#L163) | `(file_id) → FileRow \| None` | An indexed file by id, or None. |
| [`files_by_sha`](../../backend/src/atlas/library/store.py#L169) | `(sha) → list[FileRow]` | Indexed files with this content hash (to spot renames). |
| [`count_under`](../../backend/src/atlas/library/store.py#L174) | `(root) → int` | Files indexed inside a folder (the root plus a separator prefixes each path). |
| [`files`](../../backend/src/atlas/library/store.py#L181) | `() → list[FileRow]` | Every indexed file, by path. |
| [`replace_file`](../../backend/src/atlas/library/store.py#L186) | `(*, path, size, mtime, sha256, kind, route, notes, seconds, atoms) → int` | Insert or fully replace one file and all its atoms, vectors and keywords, atomically. |
| [`mark_failed`](../../backend/src/atlas/library/store.py#L210) | `(*, path, size, mtime, sha256, kind, error) → None` | Remember a failure (so the UI can show it); the next scan retries the file. |
| [`touch`](../../backend/src/atlas/library/store.py#L219) | `(file_id, mtime) → None` | Record a file's new modification time (its content didn't change). |
| [`rename`](../../backend/src/atlas/library/store.py#L224) | `(file_id, new_path, mtime) → None` | Same content at a new path: keep every atom and vector, just move the record. |
| [`delete_path`](../../backend/src/atlas/library/store.py#L230) | `(path) → bool` | Remove a file and everything indexed from it; whether it was there. |
| [`atom`](../../backend/src/atlas/library/store.py#L250) | `(atom_id) → dict[str, Any] \| None` | One indexed piece of a file (a chunk, a page, a frame…), or None. |
| [`atoms`](../../backend/src/atlas/library/store.py#L257) | `(ids) → dict[int, dict[str, Any]]` | Indexed pieces by id. |
| [`file_atoms`](../../backend/src/atlas/library/store.py#L267) | `(file_id, kinds) → list[dict[str, Any]]` | A file's indexed pieces of the given kinds. |
| [`blob`](../../backend/src/atlas/library/store.py#L276) | `(atom_id) → bytes \| None` | The image stored with a piece (a thumbnail, a frame), or None. |
| [`knn`](../../backend/src/atlas/library/store.py#L283) | `(space, vec, k) → list[tuple[int, float]]` | (atom_id, cosine similarity), best first. |
| [`keyword`](../../backend/src/atlas/library/store.py#L291) | `(query, k) → list[tuple[int, float]]` | (atom_id, bm25 score — higher is better), best first. Any query term may match. |
| [`stats`](../../backend/src/atlas/library/store.py#L302) | `() → dict[str, Any]` | Counts of files and pieces, and the models the index was built with. |

<details><summary>3 internal methods</summary>

| Name | Arguments | What it does |
|---|---|---|
| [`_init`](../../backend/src/atlas/library/store.py#L81) | `(model_ids, dims) → None` | – |
| [`_file`](../../backend/src/atlas/library/store.py#L152) | `(r) → FileRow` | – |
| [`_delete_file`](../../backend/src/atlas/library/store.py#L239) | `(c, file_id) → None` | – |

</details>

#### Functions

<details><summary>2 internal functions</summary>

| Name | Arguments | What it does |
|---|---|---|
| [`_f32`](../../backend/src/atlas/library/store.py#L318) | `(v) → bytes` | – |
| [`_atom`](../../backend/src/atlas/library/store.py#L322) | `(r) → dict[str, Any]` | – |

</details>

Constants: `SCHEMA_VERSION`, `_STOP`

Used by: [library.indexer](library.md#atlas-library-indexer), [library.search](library.md#atlas-library-search), [library.service](library.md#atlas-library-service)

<a id="atlas-library-watch"></a>

### library.watch

[`backend/src/atlas/library/watch.py`](../../backend/src/atlas/library/watch.py) · 89 lines

> Keep the index current: watch the roots and re-index files after they stop changing.
>
> The OS watcher (watchdog: ReadDirectoryChangesW on Windows, FSEvents, inotify) can drop
> events when many files change at once, so the service also runs a full catch-up scan at
> startup and every `rescan_s` seconds. Index work runs on one background thread.

#### class `Watcher`

| Name | Arguments | What it does |
|---|---|---|
| [`__init__`](../../backend/src/atlas/library/watch.py#L22) | `(indexer, *, debounce_s, rescan_s, on_change) → None` | – |
| [`start`](../../backend/src/atlas/library/watch.py#L31) | `(initial_scan) → None` | Start watching the folders (after an initial scan, by default). |
| [`touch`](../../backend/src/atlas/library/watch.py#L53) | `(path) → None` | Note that a file changed; it's indexed once it stops changing. |
| [`stop`](../../backend/src/atlas/library/watch.py#L58) | `() → None` | Stop watching. |

<details><summary>2 internal methods</summary>

| Name | Arguments | What it does |
|---|---|---|
| [`_run`](../../backend/src/atlas/library/watch.py#L67) | `(initial_scan) → None` | – |
| [`_report`](../../backend/src/atlas/library/watch.py#L86) | `(r) → None` | – |

</details>

Uses: [library.indexer](library.md#atlas-library-indexer)

Used by: [library.service](library.md#atlas-library-service)

<a id="atlas-library-worker"></a>

### library.worker

[`backend/src/atlas/library/worker.py`](../../backend/src/atlas/library/worker.py) · 234 lines

> Indexing in its own process, so the models it runs (torch, OCR, Whisper, Florence-2) can't stall or crash
> the app, and the OS schedules it below everything the user is doing.
>
>     the app    IndexProcess: the same controls as IndexRunner (scan, pause, touch, ...), sent as messages;
>                owns library.json, shows the child's latest progress, restarts the child if it dies
>     the child  run_child: an IndexRunner over the real Library, at below-normal priority; reads the
>                folders and preferences from library.json and reports progress and state back
>
> Both open library.db (SQLite in WAL mode): the child writes, the app's search reads.

#### class `IndexProcess`

| Name | Arguments | What it does |
|---|---|---|
| [`__init__`](../../backend/src/atlas/library/worker.py#L33) | `(data_dir, *, on_state, engine) → None` | – |
| [`start`](../../backend/src/atlas/library/worker.py#L48) | `() → None` | Start the indexing process, and the thread that restarts it if it dies. |
| [`stop`](../../backend/src/atlas/library/worker.py#L54) | `(timeout) → None` | Stop the indexing process, waiting up to `timeout` seconds. |
| [`scan`](../../backend/src/atlas/library/worker.py#L65) | `() → None` | Ask the process for a scan. |
| [`remove`](../../backend/src/atlas/library/worker.py#L70) | `(root) → None` | Ask the process to remove everything under a folder. |
| [`pause`](../../backend/src/atlas/library/worker.py#L74) | `() → None` | Pause indexing. |
| [`resume`](../../backend/src/atlas/library/worker.py#L80) | `() → None` | Carry on indexing. |
| [`cancel`](../../backend/src/atlas/library/worker.py#L86) | `() → None` | Stop the current scan. |
| [`touch`](../../backend/src/atlas/library/worker.py#L92) | `(path) → None` | Tell the process a file changed. |
| [`reload`](../../backend/src/atlas/library/worker.py#L96) | `() → None` | library.json changed (folders or preferences). |
| [`running`](../../backend/src/atlas/library/worker.py#L101) | `() → bool` | Whether the process has been started. |
| [`paused`](../../backend/src/atlas/library/worker.py#L106) | `() → bool` | Whether indexing is paused. |
| [`snapshot`](../../backend/src/atlas/library/worker.py#L110) | `() → dict[str, Any]` | The job's progress as the process last reported it, showing a pause or resume at once. |

<details><summary>4 internal methods</summary>

| Name | Arguments | What it does |
|---|---|---|
| [`_send`](../../backend/src/atlas/library/worker.py#L120) | `(cmd, arg) → None` | – |
| [`_spawn`](../../backend/src/atlas/library/worker.py#L124) | `() → None` | – |
| [`_supervise`](../../backend/src/atlas/library/worker.py#L132) | `() → None` | – |
| [`_restart`](../../backend/src/atlas/library/worker.py#L148) | `(code) → None` | – |

</details>

#### Functions

| Name | Arguments | What it does |
|---|---|---|
| [`open_library`](../../backend/src/atlas/library/worker.py#L167) | `(data_dir) → tuple[Callable[[], Any], Any, Callable[[], str \| None]]` | (open the engine, the folder store, the device once loaded) for the real library. |
| [`run_child`](../../backend/src/atlas/library/worker.py#L194) | `(data_dir, engine, commands, events) → None` | The indexing process itself: runs the indexing thread and answers commands from the app, pausing on battery when asked to. |

<details><summary>1 internal function</summary>

| Name | Arguments | What it does |
|---|---|---|
| [`_below_normal`](../../backend/src/atlas/library/worker.py#L183) | `() → None` | – |

</details>

Constants: `RESTARTS`

Uses: [infra.system](infra.md#atlas-infra-system), [library](library.md#atlas-library), [library.folders](library.md#atlas-library-folders), [library.jobs](library.md#atlas-library-jobs)

Used by: [library.manager](library.md#atlas-library-manager)
