# Cyclara extension implementation plan

## Baseline

The upstream `v0.9.1` tag resolves to `991e3f76bd1360c0055449cc7b9e43ff73e3b229` locally and on GitHub. The upstream Windows release evidence identifies that tag as the documentation successor to the source used for the installer, commit `668b3ad`. Phase 1 uses the exact release tag and changes documentation only.

The first full run used CPython 3.12.14 on Debian Linux, offscreen Qt, the optional native MPR reader, and pytest 9.2.0. It reported **1,063 passed, 3 failed and 3 skipped** in 358.24 seconds. All three failures were LANDT cases in `tests/test_readers_variants.py`. Pytest 9.2.0 raised a `TypeError` on the assertion's mixed numeric/string tuple. The same expression succeeds under pytest 9.1.1, which is the v0.9.1 installer pin. The reference audit independently passed **21 observation fixtures and 268 assertions** using the frozen synthetic inputs.

The full rerun with `installer/requirements-bundle.txt` and `requirements-native.txt` reported **1,066 passed and 3 skipped** in 358.26 seconds, exit code 0. The skips were the MinGW-dependent installer test, an impedance spectrum, and an absolute-timestamp reader fixture. Reproduce on Linux with those dependencies installed and `QT_QPA_PLATFORM=offscreen MPLBACKEND=Agg python -m pytest -ra`. The workspace logs are `../pytest-baseline.txt` and `../pytest-release-baseline.txt` relative to the checkout root.

## Architecture findings and proposed changes

| Area | What v0.9.1 does | Minimal extension |
| --- | --- | --- |
| Active and loaded datasets | `studio/app.py` stores ordered `MainWindow.records` and an active `MainWindow.rec`. Open Files, folder expansion, drops and startup arguments already support multiple files. `open_paths` deduplicates against previously opened resolved paths and creates an identity-based `studio/model.py:Record` per file. The sidebar and plots display one active record. Folder expansion also handles BioLogic binary/text siblings. | Keep this list and its active-record contract. Put a UUID, optional display name, and cell color on each record. Keep its file path and content hash as provenance. Two file copies with the same bytes can represent independently configured cells. Audit duplicate paths within a batch separately from reopening an existing record. |
| Answers, inputs, metadata and jobs | `Answers` belongs to each record, with charge polarity, configuration/reference, mass and area, molar mass/electrons, reference cycle, pairing order and instrument-dQ policy. `settings_for` produces `cycling.Settings`. `Loaded` holds path, normalized table, parsed metadata, header source and pending mapping proposal. `Run` holds the selected potential table, segmentation, analysis, differential parameters and warnings. The GUI caches answers as JSON in QSettings by source SHA-256 and keeps recent file paths and UI preferences there. Confirmed import profiles can also be saved externally by header fingerprint. `Record.current` compares the run's settings to the current answers. | Keep answers as the authoring state. Represent any additional per-dataset scientific options explicitly and include them and import/source revision in the analysis identity. Validate stored answers and profiles. An opened project supplies its own answers and mapping before analysis, independent of local caches. Preserve the distinction between an intentionally absent mass and an unanswered question. |
| Potential selection | `workflow.analyse_file` calls `table.with_potential` using `Settings.potential_role`. Full-cell answers request terminal voltage, half-cell answers with a reference request working potential. Known EC-Lab columns can switch or produce the defined Ewe−Ece derivation. Some input shapes retain their existing column. The resolved label is in `run.tab.labels`. Other instruments use profile mapping. | Persist the import profile, role/selection and resolved or derived source label. Require evidence that the resolved signal serves the selected role before a comparison overlay. Start with the established resolution workflow. Add a validated explicit override only if needed for a dataset the existing controls cannot represent. |
| Cycles | `Record.cycles_spec` and `focus_cycle` are already per file. `workflow.parse_cycles` supports lists, inclusive ranges, steps and end-relative negative indices. `studio/strip.py` supplies `CycleStrip` and `compress`. The current application falls back to the first five if nothing resolves, and the parser's missing reports cover single tokens and malformed tokens while ranges are clipped. | Reuse the parser and compact editing controls per comparison member, with an optional strip bound to the edited member. Preserve comparison expressions separately from the single-cell state. Keep requested expressions and resolved cycle IDs, with explicit empty/invalid/missing behavior and bounded reporting for clipped ranges or holes. Use Cyclara cycle IDs and include native IDs where available. |
| Import paths and legacy storage | `workflow.open_file` dispatches EC/BT-Lab to `table.py` and the BioLogic adapters, LANHE CEX to its native reader, and profile-driven text/workbook data through `readers`. `eclab_import/text.py`, `native.py` and `linkage.py` also support a separate CLI, `python -m eclab_import`, which creates reviewed scientific snapshots using the Pydantic `electrochem.models.Project` and `archive.py`. That ZIP verifies source size and SHA-256, disallows replacement and extraction, and has a 50 MiB uncompressed cap. Studio does not open that archive as a workspace. | Keep the existing dispatcher and legacy snapshot contract. Design a distinct workspace schema and extension (proposed `.cyclara-project`). Borrow the verified-manifest approach. Preserve source bytes, original names and sidecars needed for reopening, including an MPR's matching MPT header when used. Preserve exact profile content and workbook choices so reopening does not depend on the local registry. |
| Exported settings | `workflow.export` writes one run's `settings.json` with source hash, columns used, scientific settings, import details, segmentation and unsupported edges, selected cycles, figure style and checks, differential settings, methods and citation. `metadata.json` separately records declared data. `FigureStudio.options()` builds `workflow.ExportOptions`; figure ticks are held in memory by `id(record)`. | Use explicit JSON serializers for `Answers`, extra settings, profile, figure configuration and `ExportOptions`. Encode sets as sorted arrays and restore typed values with validation. Use the current settings export to define provenance fields and verify round trips. Keep its current single-run export contract. |

## Phase 2 — dataset state

- `MainWindow.records` owns the live records. A fresh UUID identifies each opening and survives label, color, answer and selection edits. Opening the same resolved path selects its existing record. A distinct path with identical bytes has its own UUID. Closing and reopening creates a new UUID. Answers restore from the path and source fingerprint when available, with the legacy hash cache as a fallback when another live record does not have those bytes.
- Scientific answers, confirmed mapping, the resolved potential, differential bin and peak-pair settings, cycle selection, and focus belong to each record. Figure presentation options such as journal and export formats remain window-wide. Labels, colors and differential inputs are in memory for this phase. Differential inputs can be set through the Studio API. Draft mappings must be checked again after switching away from their review page.
- Analysis jobs carry a UUID and revision. Each record runs one analysis at a time and queues only the latest requested inputs. Valid results can complete on an inactive record, while obsolete jobs and closed records discard callbacks. Global undo and redo look up the original dataset and skip commands whose dataset is closed.
- Phase 3 can use `open_records()`, `record_by_id()`, `available_cycles()`, `selected_cycles()`, `effective_settings()`, `analysis_status`, `warnings` and `valid_run()` without switching tabs or files. Treat records and returned runs as borrowed, read-only objects. Stale and failed runs are unavailable through `valid_run()`. Valid runs retain the existing withheld values and diagnostics.

## Phase 3 — Comparison

- Open **Comparison** with two or more analysed files. Enable the cells to overlay, set each cycle expression and branch, and choose a metric and capacity basis. The complete-history checkbox applies to cycle performance; leave it clear to use the expressions. Click a legend sample to toggle a trace in the interactive plot. Disable a dataset in the table to exclude it from exports.
- Comparison requires a declared cell configuration. It blocks mixed half/full configurations and incompatible voltage references for potential curves. Gravimetric and areal traces require positive mass and area respectively. Default retention overlays require a common reference-cycle number. Phase 5 adds explicit per-cell references. Warnings report missing cycles, withheld curves and differing dQ/dE bin widths.
- **Publication figure** opens Cyclara's existing Figures workspace with the same series and journal/format controls. Export writes PDF, SVG and/or PNG, CSV with units and source provenance, and diagnostics. Comparison Origin automation is deferred. Dataset selections and presentation are serializable by UUID for Phase 4.

## Phase 4 — portable projects

- Use **File → New project**, add measurements, and press **Ctrl+S**. **Project** provides named comparisons, named figures and notes. Work on a comparison independently, then save it under a name. A saved figure keeps the dataset or comparison selection it was created from, with journal controls, measured dimensions when available and an optional annotation. Opening it leaves single-cell cycle selections intact. Regenerated figures with changed scientific inputs are flagged.
- Version 1 uses a ZIP with a strict `project.json` manifest and content-addressed `data/<sha256>` entries. It embeds original sources, the BioLogic header sidecars actually used, and confirmed import mappings. Identical bytes share one ZIP entry. Opening verifies references and bytes, stages only validated names in a private temporary directory, and reruns the current analysis with the saved settings. Scientific arrays, absolute source paths, undo history and machine-specific folders are omitted.
- Save writes and flushes a temporary archive beside the destination before replacing it. It rejects changes detected in the destination or sources. ZIP and manifest size limits bound staging. Projects needing unfinished import review must finish the review or close that file before saving. Save and open can take time for large datasets. This phase supports the existing journal/axis/legend recipes and plain-text annotations. It has no autosave or scientific result snapshots.

## Phase 4.5 — interactive plot editing

In **Comparison**, use **Plot tools → Show only the active cell** to edit one cell, or enable several cells. Click points or use an X range or movable rectangle, then exclude or restore selected points. Use **Show excluded points** to restore individual masked points. Undo and redo apply to mask edits. Plot-only masks are stored per dataset and leave gaps without changing its original file or analysis. Comparison figure exports include a filtered CSV, the unmasked plotted values when exclusions exist, and JSON plot settings.

Axis, curve, legend, title, and annotation edits carry through to **Publication figure** and can be reused through named comparisons and saved comparison figures. The dQ/dE bin-width action uses the existing calculation; it is a scientific setting, separate from display editing. The original single-cell tabs and their publication recipes remain available.

## Phase 4.6 — scientific voltage cleaning

Open **Data Cleaning** after configuring a dataset. Uncheck rows or select them using the plot, rectangle, or X range, then choose **Exclude selected**. Edits are draft until **Apply Cleaning and Recalculate**. Use **Compare dQ/dV** to overlay the original and applied results and locate original measurements in a potential range. A derivative bin can depend on several measurements.

Cleaning masks the resolved potential column and keeps source rows, time, current and charge intact. It leaves gaps without interpolating across them. Ambiguous overlapping derivative ranges and voltage-dependent metrics that require missing endpoints are withheld. Current-only and whole-record exclusions are unavailable. Projects save both draft and applied masks. The Cleaning export includes original and applied-cleaning measurement CSVs and a source-linked exclusion report.

## Phase 5 — advanced comparison

Use **Comparison → Analysis** to assign replicate groups, set discharge retention references, edit rate stages, and measure on voltage–capacity curves. Group statistics use one value per source and cycle, with sample SD available from two independent cells. Hover on the mean for the contributor count. The legend controls visibility independently of group membership. Rate-stage means use available complete cycles in the declared interval, and the final-cycle column requires the exact end cycle. Stage labels are user-entered, including repeated labels for separate recovery stages.

Measurements use adjacent valid profile points and report multiple crossings, plateaus and unsupported coordinates. Scientific cleaning gaps remain gaps, and display-only masks leave extraction and statistics intact. Figures use the same series, error bars and annotations. Publication export adds CSV files for configured group statistics, rate-stage summaries and measurements. Phase 5 can open earlier projects. Use Phase 5 or later to reopen projects saved with the new analysis settings.

## Phase 5.5 — differential capacity processing

Open **dQ/dV processing…** on the differential capacity view, in Figures, in Data Cleaning's **Compare dQ/dV** dialog, or under **Comparison → Plot tools**. The bin width is the voltage-grid spacing. The existing method is the default. **Linear Q(V) in measurement order** uses retained points within monotone, compatible parts of each branch. Turning on a maximum cleaning gap also requires a limit on consecutive excluded rows.

Open circles mark derivative bins influenced by reconstruction, including nearby finite-difference stencils. CSV exports flag those bins. The selected mode also feeds the evolution plots and peak analysis, so reconstructed bins can affect peak descriptors. Neither mode changes transferred charge, the scientific mask or withheld non-differential metrics. Smaller grid spacing changes resolution and can increase visual noise. The implementation adds no smoothing algorithm. See [Dubarry and Anseán, Best practices for incremental capacity analysis](https://doi.org/10.3389/fenrg.2022.1023555).

## Phase 5.6 — Origin-style Q(V) resampling

Choose **Linear interpolation (Origin-style)** in **dQ/dV processing…**. The default is 200 points per branch, including both effective voltage endpoints. Fixed-interval mode starts at the effective minimum and stops at the last grid node within range. Manual limits are intersected with retained branch support. Preview displays the effective spacing and supported derivative count for charge and discharge. Processing settings apply to the dataset, and the existing cycle selection controls what is plotted or included in the selected-cycle exports.

This mode bridges voltage-only cleaning exclusions with retained support on both sides in the same compatible, monotone stretch. Reconstruction spanning at least 50 mV or ten excluded rows is flagged for review. Step and mode changes, unsupported acquisition intervals, pre-existing missing voltage, repeated voltage, and reversals can leave unsupported grid nodes. Centered differences use one-sided stencils at the endpoints of supported runs with at least three nodes. Differential capacity has one value per supported grid node. Export **interpolated_voltage_capacity.csv** to inspect the grid used for differentiation. A [synthetic example](examples/origin-interpolation/README.md) supports manual comparison with Origin.

## Apparent composition in voltage profiles

Enter **Composition parameters…** and select a horizontal-axis mode in **Voltage profiles**, **Comparison → Plot tools**, or **Figures**. Enter a fixed reference molar mass, an active mass in the dataset's scientific settings, and the alkali reaction during labelled charge. The formula field is descriptive and the molar mass is entered manually. A positive signed capacity advances during labelled charge and reverses during discharge. Apparent content is x₀ plus signed specific capacity times 3.6 M/(zF) for insertion during charge, or minus that amount for extraction. Unmodelled reactions can make this estimate differ from chemical composition.

Per-cycle mode starts again at x₀ for each cycle. Continuous mode starts at the chosen reference cycle and accumulates supported branch charge in chronological order. Cycle overrides can re-anchor either mode. If history is missing or interrupted, the composition is withheld until a known anchor. The ordinary capacity plot retains its branch-relative convention. Dual axes use signed specific capacity and require a common affine transform for every displayed curve. The top axis inherits the bottom limits through that transform.

Selected axis settings are saved with the dataset, comparison or named figure. Figures write the original profile CSV and a companion `curves_potential_composition.csv` with original and signed specific capacity, apparent content and the effective anchor. Comparison CSVs include the corresponding provenance when a composition profile is selected.

## Plot panels and desktop windows

**Panels** and **View → Plot panels** show or hide Files, Cell Info, Cycles, Results, and the Comparison cells and tools. **Focus Plot** temporarily hides these panels. Use the splitters to resize sidebars, the results table, and the Comparison table. Preferences apply locally across projects.

Use **Open in Separate Window** in the toolbar, View menu or plot context menu. Each window uses the Comparison plot controls and can be moved, resized, maximized or pinned above other windows. **Live linked** follows the main comparison or the active dataset. Turn it off to choose independent cells, cycles and styles. Both modes use current valid dataset results. Closing a source drops its curves. Save a window as a named comparison to persist its analysis settings. Window geometry is remembered by plot type.

Right-click a curve or its legend for properties, copy/paste, or Origin-ready XY columns. For Profiles and dQ/dV, right-click a cycle on the Cycles bar to style both branches, apply styles to selected cycles, or hide and isolate them without changing science. Paired legends toggle both branches by default. Capacity comparisons include a dataset key and common open/filled branch markers. Comparison, detached plots, and separately exported styled single-cell figures use the project appearance settings.

## Phase 7 — scientific and Windows validation

`tests/` covers scientific contracts, text/native readers, instrument variants and performance, segmentation, cycling, differential, figures, Studio, citation, and installer behavior. Reuse `data/examples/`, `data/demo/`, and licensed inputs in `data/public/`. The frozen `tests/fixtures/reader_reference/` and `reference/fixtures/` give upstream comparison baselines. Preserve reference expectations, keeping display-unit changes and scientific output changes distinguishable.

`Setup.bat` provisions the source environment and shortcuts, `Cyclara.bat` starts the Qt Studio, and `Analyse.bat` opens the separate simple interface. `installer/build.py`, `installer/runtime.json`, and `installer/requirements-bundle.txt` build and pin the bundled Windows runtime. `installer/windows/launcher.c` starts Studio and supports its helper processes, and `installer/windows/cyclara.nsi` installs it. Inspect real Windows project overwrite, moved paths, non-ASCII/long paths, temporary file cleanup, export, Origin automation, launcher, and installer upgrade/uninstall. Add project file association only if warranted. Wine evidence is useful for smoke tests. Native Windows behavior and Origin require their own validation.

## Scope of source changes

Initial changes are primarily in `studio/model.py`, `studio/app.py` and the record key in `studio/figures.py`. Later additions include comparison model/view, publication adapter, archive codec/schema, project commands and tests. Use existing cycle/UI components and a narrow workflow adapter if restore needs to pin import inputs. The existing `cycling.py`, `segment.py`, `differential.py`, instrument readers, `eclab_import`, legacy archive/schema, methods and citation, theme/branding, single-cell plot builders/exports and installer can stay intact for the initial milestones. Isolate any later change required by evidence, preserving current callers and testing it with upstream fixtures.

## Windows source launch

1. Install 64-bit Python 3.12 from python.org with the Python launcher enabled, and Git for Windows. Use a regular non-admin account. Keep your own experiments outside the source checkout.
2. Open **Command Prompt** in a folder where you want the source. Run:

   ```bat
   git clone --branch v0.9.1 https://github.com/asajeevan/electrochem-toolkit.git Cyclara-dev
   cd Cyclara-dev
   py -3.12 --version
   Setup.bat
   ```

3. Wait for dependency installation and the self-tests. Check the test summary and any package messages since the batch file can complete even when optional GUI/native installation or a test fails. Use `Cyclara.bat` from the same folder, then open the bundled demo from the welcome screen. The first setup needs internet access. Normal analysis runs offline.
4. If the app closes or fails to show, launch from Command Prompt to see the error. If GUI packages are missing, run the GUI installation line first. Install the native requirements again if setup reported the MPR reader was unavailable.

   ```bat
   .venv\Scripts\python.exe -m pip install -r requirements-gui.txt
   .venv\Scripts\python.exe -m pip install -r requirements-native.txt
   .venv\Scripts\python.exe -m electrochem.studio
   ```

Origin automation requires a working Origin installation. The current phase runs the baseline on Linux and reviews the existing Windows launch and release evidence.

For a reproducible Windows self-test environment, use the versions in the release bundle manifest. If `Setup.bat` picked a newer pytest and reported LANDT failures, install the release versions and rerun:

```bat
.venv\Scripts\python.exe -m pip install -r installer\requirements-bundle.txt -r requirements-native.txt
.venv\Scripts\python.exe -m pytest -ra
```

## Suggested Phase 2 request

> Implement Phase 2 only from the `cyclara-phase1` branch. Build on the existing multi-file record list. Add stable dataset IDs, optional labels and cell colors, and preserve independent scientific answers, import mapping, cycle selection and focus. Make background jobs and undo safe when changing or closing records. Preserve the single-cell UI and calculations. Add tests for dataset switching, matching source bytes, and stale jobs. Run the suite with the v0.9.1 release dependency pins. Leave comparison and project persistence for Phases 3 and 4.

### Phase 6.1 Figures

Use **Publication figure…** in Comparison or **Open in Figures** from a scientific plot or detached window. In Figures, right-click the preview for curve properties, double-click near an axis, or use **Customize**. Changes affect the figure. Saved figures and style presets live in the project. Use **Save figure…** to name the current configuration, or **Compose…** to arrange saved analyses in a regular grid. A grid keeps its own selections and regenerates panels from current results.

Link axes only when the displayed quantities, scales and explicit limits agree. A panel CSV contains the same scientific series as the publication plot, including visibility and exclusion metadata. The single-cell results export still includes the existing Origin folder when selected.
