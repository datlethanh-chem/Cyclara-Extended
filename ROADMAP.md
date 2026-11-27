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
| 5.6 | Origin-style Q(V) resampling | Fixed point count or voltage interval, optional limits, clickable comparison preview, and Q(V) grid export. |
| 5.7 | Apparent stoichiometric composition | Coulometric composition profiles, compatible dual axes, dataset-specific anchors, and publication/CSV export. |
| 5.8 | Plot workspaces | Focus controls, persistent panels, live and independent desktop plot windows, direct curve editing and Origin-ready XY clipboard. |
| 6 | Advanced Figures and export | Curve and axis editing, style presets, multi-panel figures, peak tracking, multi-cell Origin export and batch export. |
| 7 | Validate and package | Scientific regression and native Windows launch, import, project and export validation, followed by a standalone installer. |

Native Windows verification is pending.
