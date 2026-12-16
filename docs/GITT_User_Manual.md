# GITT apparent chemical diffusivity

In **GITT → GITT parameters…**, confirm the pulse settings, active-material mass, active-material density and geometric electrode area. Then select **Apparent chemical diffusivity (D_app)**. Cyclara offers **Conventional GITT**, **√t fitting**, and a plot of both methods. **Comparison → GITT comparison** uses the same calculated results.

## Potentials and timing

All potentials are in volts on the selected measurement scale. The table gives the original measurement rows.

| Point | Meaning |
| --- | --- |
| E₀ | Equilibrium before this pulse. For the first pulse, Cyclara uses the immediately preceding measured rest point when available. Subsequently it uses the immediately preceding pulse’s valid E₄ in the same acquisition. |
| E₁ | Potential after the apparent ohmic jump, at the selected point near the pulse start. |
| E₂ | Potential at the selected point near the end of the current pulse. |
| E₃ | Potential immediately after current interruption. This point describes the start of relaxation. |
| E₄ | Potential after relaxation, at the selected point near the relaxation end. |

The E₁–E₄ anchors and per-pulse overrides remain editable. A missing, interrupted or excluded equilibrium prevents the next pulse from using that reference. Cyclara does not look past intervening pulses.

The duration τ is measured from the first pulse sample to the current interruption. Normally the first adjacent zero-current sample locates the interruption. If that sample arrives later than the in-pulse logging cadence supports, Cyclara can use a short terminal sample with a distinct current drop and a simultaneous voltage rebound that continues into relaxation. The summary records which timestamp supplied the duration. Cyclara withholds diffusivity if the interruption remains unsupported. A valid relaxed E₄ remains available as the next pulse’s E₀ even when the current pulse’s diffusivity is unavailable. The programmed duration continues to govern the existing pulse-detection and charge conventions. The fitted interval selects points for regression only.

## Equations and units

The apparent planar length is $L=m_{\rm AM}/(\rho_{\rm AM}S_{\rm geo})$. Cyclara converts active-material mass from mg to g. Density is in g/cm³, geometric area in cm², and $L$ in cm.

For conventional GITT, $\Delta E_s=E_4-E_0$ and $\Delta E_\tau=E_2-E_1$.

$$
D_{\rm app}=\frac{4L^2}{\pi\tau}\left(\frac{\Delta E_s}{\Delta E_\tau}\right)^2.
$$

For $E=a+b\sqrt t$, $b$ has units V/√s. The fitted full-pulse change is $b\sqrt\tau$ in volts.

$$
D_{\rm app}
=\frac{4L^2}{\pi\tau}\left(\frac{\Delta E_s}{b\sqrt\tau}\right)^2
=\frac{4L^2}{\pi\tau^2}\left(\frac{\Delta E_s}{b}\right)^2.
$$

Both formulas give cm²/s. The $\tau^2$ denominator accounts for the units of $(\Delta E_s/b)^2$, which are seconds. The formulas agree for a linear response when the selected $E_2-E_1$ matches the full-pulse fitted change.

For 10 mg of active material with density 5 g/cm³ and area 2 cm², $L=0.001$ cm. With $\tau=100$ s, $\Delta E_s=0.01$ V and $\Delta E_\tau=0.1$ V, both methods give $1.27324\times10^{-10}$ cm²/s when $b=0.01$ V/√s.

These estimates assume a small perturbation and a suitable short-time planar diffusion response with adequate relaxation. For a porous or composite electrode, $L$ is a geometry-based estimate. A full-cell voltage response can combine contributions from both electrodes.

## Projects saved with legacy diffusivity

Existing GITT projects retain their legacy calculations and show a warning. In **GITT**, select the dataset and click **Recalculate diffusivity…** to opt into corrected results. Cyclara can carry over the equivalent density $M/V_m$ when the legacy geometry included both quantities. Otherwise, enter density in **GITT parameters…**. The project keeps its original measurements and editing supports Undo. Save the project when ready to persist the change. Use **Save Project As** if you want to keep a separate copy of the legacy results.

### What earlier Cyclara versions calculated

Through Phase 7.8, the **Original GITT method** in `electrochem/gitt.py` → `analyse` used $L=mV_m/(MS)$ and $4L^2/(\pi\tau_{
m programmed})[(E_3-E_4)/(E_1-E_2)]^2$. That was the sole characteristic-point implementation. E₃−E₄ measures the post-interruption relaxation, whereas E₄−E₀ measures the equilibrium change across the pulse.

The earlier `fit_sqrt_time` used $4L^2/\pi[(E_4-E_{
m prior})/b]^2$, with $E_{
m prior}$ from the last valid equilibrium in the acquisition. This lookup could skip intervening pulses. The expression produces cm²·s for $b$ in V/√s and was labelled cm²/s. The corrected calculation retains the full $\tau^2$ denominator.

## References

- Weppner and Huggins (1977). [DOI 10.1149/1.2133112](https://doi.org/10.1149/1.2133112)
- Schied et al. (2021), Figure 1 and equations 1–3. [DOI 10.1002/cphc.202001025](https://doi.org/10.1002/cphc.202001025)
- Kang and Chueh (2021). [DOI 10.1149/1945-7111/ac3940](https://doi.org/10.1149/1945-7111/ac3940)
