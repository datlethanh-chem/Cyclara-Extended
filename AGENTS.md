# Cyclara development instructions

- Start from upstream v0.9.1 (`991e3f76bd1360c0055449cc7b9e43ff73e3b229`), preserved by the `cyclara-upstream-v0.9.1` tag on this checkout.
- Keep Cyclara's existing single-cell workflow, appearance, PySide6, PyQtGraph, Matplotlib publication figures, instrument imports, Origin export, and offline operation. Preserve GPL-3.0-or-later, copyright notices, citations, and author attribution.
- Use the existing analysis workflow and its results. Preserve missing values, withheld outputs, branch diagnostics, and measurement provenance. Require explicit evidence for scientific conventions and explicit handling of incompatible units, electrode configurations, and reference potentials.
- Treat original experimental files as read-only. Keep unpublished measurements, projects, notes, and exports outside the Git working tree. Use upstream public or synthetic data in tests, and stage intended files explicitly.
- Develop incrementally according to ROADMAP.md. Add focused tests for important new behavior. For Studio-only changes, run relevant tests with the release pins. Run the full suite and scientific audit for engine changes or suspected significant regressions. Report environmental skips and distinguish Wine evidence from native Windows validation.
- Save future projects using validated, versioned data and verified source bytes. Keep the last valid file on failed saves. Never deserialize executable Python objects from project files.
