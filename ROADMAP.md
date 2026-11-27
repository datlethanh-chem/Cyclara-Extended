# Cyclara extension roadmap

Use the v0.9.1 checkpoint and follow AGENTS.md. The [implementation plan](docs/CYCLARA_EXTENSION_PLAN.md) records architecture, scientific decisions, and development steps.

| Phase | Milestone | Acceptance criteria |
| --- | --- | --- |
| 1 | Establish the upstream baseline | Recoverable upstream tag, actual test results, documented architecture and scope, Windows source-launch instructions, and a documentation-only diff. |
| 2 | Stabilize dataset state | Stable dataset IDs, cell labels and colors, existing multi-file and single-cell flows, independent answers/cycles/focus, and no stale job or undo updates after closing a dataset. Automated tests exercise file switching, identical source content, and out-of-order completion. |
| 3 | Add a Comparison workspace | Each cell has independent cycles and branches. Overlays expose potential/capacity, cycle capacity, CE, retention, and dQ/dE on declared compatible bases. Missing or withheld data is visible. Plot and CSV use the same values, publication preview and export share a builder, and existing Origin export still works. Assess a comparison Origin adapter against real Origin. |
| 4 | Add persistent projects | New/Open/Save/Save As/Close, recent projects, and unsaved-change warnings. Reopening a moved project with embedded sources works offline and restores datasets, provenance, studies, figures, notes, and active state. Test malformed archives and interrupted saves, and document format and version policy. |
| 4.6 | Scientific voltage cleaning | Stable measurement rows, synchronized plot and table, explicit application, gap-aware dQ/dE, and portable dataset masks. |
| 5 | Validate and package | Original and extension suites pass with scientifically checked reference cases. Validate Windows launch, import, save/reopen, export, and install/upgrade/uninstall on native Windows. Build and verify signed or published checksum evidence according to upstream release practice. |

Replicate statistics and advanced comparison features are outside this roadmap.

## Later comparison and figure work

- Advanced Figures customization, reusable publication style presets, multi-panel composition, and batch export of saved figures.
- Replicate mean and standard deviation, rate-capability stage labels, custom retention reference cycles, voltage at a selected capacity, capacity at a selected voltage, and peak tracking across cycles.
- Multi-cell Origin export.
