# Cyclara extension roadmap

Use the v0.9.1 checkpoint and follow AGENTS.md. The [implementation plan](docs/CYCLARA_EXTENSION_PLAN.md) records architecture, scientific decisions, and development steps.

| Phase | Milestone | Acceptance criteria |
| --- | --- | --- |
| 1 | Establish the upstream baseline | Recoverable upstream tag, actual test results, documented architecture and scope, Windows source-launch instructions, and a documentation-only diff. |
| 2 | Stabilize dataset state | Stable dataset IDs, cell labels and colors, existing multi-file and single-cell flows, independent answers/cycles/focus, and no stale job or undo updates after closing a dataset. Automated tests exercise file switching, identical source content, and out-of-order completion. |
| 3 | Add a Comparison workspace | Each cell has independent cycles and branches. Overlays expose potential/capacity, cycle capacity, CE, retention, and dQ/dE on declared compatible bases. Missing or withheld data is visible. Plot and CSV use the same values, publication preview and export share a builder, and existing Origin export still works. Assess a comparison Origin adapter against real Origin. |
| 4 | Add persistent projects | New/Open/Save/Save As/Close, recent projects, and unsaved-change warnings. Reopening a moved project with embedded sources works offline and restores datasets, provenance, studies, figures, notes, and active state. Test malformed archives and interrupted saves, and document format and version policy. |
| 4.5 | Interactive plot customization | Curve and axis properties, clickable legends and display-only masks. |
| 4.6 | Scientific voltage cleaning | Stable measurement rows, synchronized plot and table, explicit application, gap-aware dQ/dE, and portable dataset masks. |
| 5 | Advanced comparison | Replicate means, sample standard deviations and contributor counts, editable rate stages, per-cell retention references and gap-aware quantitative extraction. Reuse the Comparison, Figures and project workflows. |
| 5.5 | Differential capacity processing | Optional time-ordered Q(V) interpolation with a custom voltage grid, short-gap limits, and reconstruction provenance. |
| 5.6 | Origin-style Q(V) resampling | Implemented in `3458584`, with duplicate-sample handling in `ff505f1`. Fixed point count or voltage interval, optional limits, clickable comparison preview, and Q(V) grid export. |
| 5.7 | Apparent stoichiometric composition | Implemented in `5665f29`. Coulometric composition profiles, compatible dual axes, dataset-specific anchors, and publication/CSV export. |
| 5.8 | GUI ergonomics and detachable plots | Implemented in `9254651`. Focus controls, persistent panels, linked and independent plot windows, curve editing and Origin-ready XY clipboard. |
| 6.1 | Advanced Figures | Curve and axis editing, plot appearance transfer, project style presets, regular multi-panel layouts and matching numerical exports. |
| 6.1.1 | Figure and GUI refinement | Arrow-only panel folds, compact plot controls, effective-value property editors, scientific typography, and clean publication defaults. |
| 6.2 | GUI corrections, Evolution and Origin | Preserve figure appearance, transfer waterfall views and export editable Origin worksheets and graphs, including batch packages. |
| 6.3 | Unified plot properties and interactions | Grouped data and palette editing, shared axis and plot properties, flexible cycling plots, and persistent reference lines. |
| 6.4 | Rate capability and plot usability | Tabbed property editors, configurable replicate SD bands, aligned rate stages and per-cell stage summaries with matching publication and numerical exports. |
| 6.4.1 | Replicate and rate setup | Direct replicate-group controls, a shared rate protocol generator, per-cell stage editing and rate plot guidance. |
| 6.4.2 | Replicate clipboard export | Copy mean, sample SD and contributor counts from Comparison. |
| 6.4.3 | ICA voltage-noise review | Optional local excursion detection, reviewable per-measurement decisions and a shared linear Q(V) grid with legacy project compatibility. |
| 6.4.4 | Sorted XY differential capacity | Independent voltage cleaning followed by complete linear Q(V) interpolation on compatible branches. |
| 6.4.5 | Cleaning and plot interaction | Shared voltage-noise controls, retained-pair profile lines, rectangle selection and magnetic guides. |
| 7.1 | Peak tracking and LabTalk | Track named voltage windows on current dQ/dV curves, review and export the results, and generate a standalone LabTalk builder from the existing Origin package. Add categorized publication palettes with swatches, portable appearance groups and reusable dash patterns. Native Origin verification is pending. |
| 7.2 | Voltage and composition regions | Quantify capacity, contribution and retention from supported measured profiles. Compare matching regions and export tables and figures. |
| 7.3 | Advanced polarisation and hysteresis | Align measured branches on a shared coulometric anchor. Track positions, manually paired peaks and composition regions, and compare compatible replicate results. |
| 7.3.1 | Figures and Comparison workflow | Export the current or checked figures, copy preview XY data, and save comparisons from the plot toolbar. |
| 7.3.2 | Origin LabTalk appearance | Style explicit plots, preserve editable SD bands and publication layouts, and generate the Origin launch command. |
| 7.3.2.1 | LabTalk graph construction fix | Build graphs directly from explicit imported workbook ranges and verify plot counts before styling. Native verification of the generated package is pending. |
| 7.3.3 | Metadata and composition controls | Share selected cell metadata, choose potential references, calculate formula molar masses, and size dropdowns consistently. |
| 7.3.4 | Legend and Origin refinements | Arrange and drag legends, export checked XY figures together, and fit independently styled Origin axes and labels to the page. |
| 7.3.5 | Legend interaction and figure clipboard | Drag legend borders without intercepting entry clicks, and copy publication figures as SVG or export-resolution PNG. |
| 7.4 | Scientific summary tables | Summarize selected electrochemical parameters and replicate statistics. |
| 7.5 | GITT analysis | Detect pulses and relaxations, review the notebook's characteristic voltages and calculated results, and save GITT settings and publication figures in projects. |
| 7.6 | GITT square-root-of-time fits | Fit selected pulse intervals and compare equilibrium-step diffusivity with the original GITT method. Persist shared intervals, pulse exceptions and publication figures. |
| 7.7 | GITT quality control | Edit characteristic measurement rows, exclude pulses from kinetic analysis while retaining transferred charge, and review configurable quality flags. |
| 7.8 | Multi-cell GITT comparison | Compare cached pulse results with independent ranges and branches, shared composition or potential grids, and explicit arithmetic or log-domain diffusivity statistics. |
| 7.9 | GITT diffusivity correction | Use adjacent equilibrium potentials, measured pulse duration and active-material geometry. Preserve legacy project results until explicitly recalculated. See the [GITT user manual](docs/GITT_User_Manual.md). |
| 8.0 | Dataset updates | Preview and apply a newer file to the same dataset, retain matched measurement edits, and keep saved figures on their prior data until explicitly refreshed. |
| 8.1 | Workflow usability | Default new imports to 100-point linear Q(V), review reversal exclusions in Data Cleaning, and organize files and saved work in one collapsible sidebar. |
| 8.4 | Local voltage noise and ICA smoothing | Review residual-based noise candidates, preview measured and processed profiles, and optionally smooth selected branches before linear Q(V). [Public Arbin example](docs/evidence/phase8.4/arbin-voltage-smoothing.svg). |
| 8.1–8.4 | Research workflow automation | Analysis templates, batch processing, metadata editing, project recovery and report generation. |
| 9.1–9.3 | Validate and package | Scientific regression and native Windows launch, import, project and export validation, performance optimization, and a standalone installer. |

Native Windows verification is pending.
