# Compare Cyclara Q(V) resampling with Origin

These synthetic measurements span 2.0–4.3 V. Four interior rows were excluded, including three consecutive rows. In Origin, import `retained_input.csv` with voltage as X and capacity as Y. Run Interpolate/Extrapolate with Linear, 200 points, and the retained voltage limits. Compare the first two columns of `cyclara_200_points.csv` against the Origin output. The expected spacing is about 11.56 mV. Cyclara's derivative column uses centered differences at interior nodes and one-sided differences at section endpoints.

The supplied result was checked against NumPy's linear interpolator. Native Origin equivalence has yet to be verified.
