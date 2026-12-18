"""Versioned portable Cyclara Studio project archives."""
from __future__ import annotations

import hashlib
import json
import os
import re
import tempfile
from dataclasses import asdict
from pathlib import Path, PureWindowsPath
from typing import Annotated, Literal
from uuid import UUID, uuid4
from zipfile import ZIP_DEFLATED, ZipFile

from pydantic import BaseModel, ConfigDict, Field, PrivateAttr, StrictBool, field_validator, model_validator

from ..composition import Composition, ProfileAxes
from ..voltage_smoothing import VoltageSmoothing
from ..gitt import Parameters as GittParameters
from .gitt_data import Display as GittDisplay
from .gitt_comparison import GittComparison
from .. import workflow
from ..plotting import JOURNALS
from ..readers.profile import ImportProfile
from .publication import GridOptions, PageOptions, StylePreset
from .comparison import ComparisonSettings
from .model import Answers, DifferentialSettings, Record
from .plot_edit import CurveOptions, PlotAppearance
from .capacity_regions import RegionMetric, RegionSettings
from .polarisation import PolarisationSettings
from .peak_tracking import TrackingSettings
from .quantitative import RateStage, validate_stages
from .waterfall import Waterfall
from .rate_plot import RateOptions

SUFFIX = ".cyclara"
MANIFEST = "project.json"
MAX_MANIFEST = 16 * 1024**2
MAX_PAYLOAD = 32 * 1024**3
MAX_MEMBERS = 10_000
BLOCK = 1024**2

Positive = Annotated[float, Field(gt=0, allow_inf_nan=False)]
Cycle = Annotated[int, Field(gt=0)]
Digest = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
Color = Annotated[str, Field(pattern=r"^#[0-9a-fA-F]{6}$")]
Format = Literal["pdf", "svg", "png"]


class Model(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class Asset(Model):
    name: str
    sha256: Digest

    @field_validator("name")
    @classmethod
    def safe_name(cls, name):
        if (not name or name in {".", ".."} or name.endswith((".", " ")) or len(name) > 240
                or re.search(r'[\\/:*?"<>|\x00-\x1f]', name) or PureWindowsPath(name).is_reserved()):
            raise ValueError(f"Filename cannot be stored portably: {name!r}")
        return name


class ScientificAnswers(Model):
    charge: Literal["ox", "red"] | None = None
    configuration: Literal["half", "full"] | None = None
    reference: str = ""
    mass_mg: Positive | None = None
    mass_mps_source: str = ""
    no_mass: StrictBool = False
    area_cm2: Positive | None = None
    molar_mass_g_mol: Positive | None = None
    electrons: Positive | None = None
    reference_cycle: Cycle = 1
    cycle_order: Literal["charge-first", "discharge-first"] | None = None
    use_instrument_dq: StrictBool = True
    active_material: str = Field(default="", max_length=120)


class Processing(Model):
    bin_mV: Positive
    peak_pair_window_mV: Positive
    method: Literal["existing", "linear", "origin", "qv"] = "existing"
    max_gap_mV: Annotated[float, Field(ge=0, le=1000, allow_inf_nan=False)] = 0.0
    max_excluded: Annotated[int, Field(ge=1, le=1000)] = 3
    spacing: Literal["points", "interval"] = "points"
    points: Annotated[int, Field(ge=3, le=100_001)] = 200
    minimum_V: Annotated[float, Field(allow_inf_nan=False)] | None = None
    maximum_V: Annotated[float, Field(allow_inf_nan=False)] | None = None
    auto_clean: StrictBool = False
    tolerance_mV: Annotated[float, Field(ge=0.01, le=100, allow_inf_nan=False)] = 0.5
    conservative: StrictBool = False
    keep_rows: tuple[Annotated[int, Field(ge=0)], ...] = ()
    smoothing: VoltageSmoothing | None = None

    @field_validator("smoothing", mode="before")
    @classmethod
    def smoothing_settings(cls, value):
        try:
            return VoltageSmoothing(**value) if isinstance(value, dict) else value
        except TypeError as exc:
            raise ValueError("Invalid voltage smoothing settings") from exc


class IcaVoltageDecision(Model):
    row: Annotated[int, Field(ge=0)]
    reason: Literal["Isolated voltage spike", "Isolated voltage dip", "Short voltage excursion"]
    excluded: StrictBool


class Dataset(Model):
    captured_measurements: bool = False
    update_source: str | None = Field(default=None, max_length=4096)
    dataset_id: UUID
    source: Asset
    sidecar: Asset | None = None
    reduced: bool = False
    mapping: ImportProfile | None = None
    display_label: str = ""
    color: Color | None = None
    default_color: Color
    answers: ScientificAnswers
    differential: Processing
    peak_tracking: TrackingSettings = Field(default_factory=TrackingSettings)
    capacity_regions: RegionSettings = Field(default_factory=RegionSettings)
    polarisation: PolarisationSettings = Field(default_factory=PolarisationSettings)
    gitt_parameters: GittParameters = Field(default_factory=GittParameters)
    gitt_display: GittDisplay = Field(default_factory=GittDisplay)
    evolution_mode: Literal["map", "waterfall"] = "map"
    evolution_branch: Literal["charge", "discharge"] = "charge"
    ica_voltage_review: list[IcaVoltageDecision] = Field(default_factory=list)
    composition: Composition | None = None
    profile_axes: ProfileAxes = Field(default_factory=ProfileAxes)
    cycles: str
    explicit_cycles: bool = False
    focus_cycle: Cycle | None = None
    potential_column: str | None = None
    voltage_exclusions: list[Annotated[int, Field(ge=0)]] = Field(default_factory=list)
    draft_voltage_exclusions: list[Annotated[int, Field(ge=0)]] | None = None
    automatic_voltage_exclusions: list[Annotated[int, Field(ge=0)]] = Field(default_factory=list)
    draft_automatic_voltage_exclusions: list[Annotated[int, Field(ge=0)]] | None = None
    cleaning_auto_exclude: bool | None = None
    cleaning_auto_pending: bool = False
    plot_appearance: dict[str, PlotAppearance] = Field(default_factory=dict)
    plot_masks: list[Annotated[str, Field(pattern=r"^(row:|[0-9a-f]{64}:)[0-9]{1,16}$")]] = Field(default_factory=list)

    @field_validator("gitt_parameters", mode="before")
    @classmethod
    def historical_gitt_equations(cls, value):
        if isinstance(value, dict) and "diffusion_version" not in value:
            return value | {"diffusion_version": "legacy"}
        return value


class MemberSettings(Model):
    enabled: bool = True
    cycles: str = "1"
    branch: Literal["both", "charge", "discharge"] = "both"
    label: str = ""
    color: Color | Literal[""] = ""

    group: str = ""
    retention: Literal["default", "first"] | Annotated[str, Field(pattern=r"^[1-9][0-9]{0,8}$")] = "default"
    stages: list[RateStage] = Field(default_factory=list)
    _stages = field_validator("stages")(validate_stages)
    gitt_pulses: str = "all"


class Study(Model):
    members: dict[str, MemberSettings] = Field(default_factory=dict)
    plot: Literal["profiles", "capacity", "efficiency", "retention", "differential",
                  "average_voltage", "hysteresis", "voltage_time", "current_time", "waterfall", "rate", "peak_tracking",
                  "capacity_regions", "polarisation", "gitt", "gitt_comparison"] = "profiles"
    normalization: Literal["absolute", "specific", "areal"] = "absolute"
    complete_history: bool = True
    journal: str = "nature"
    formats: list[Format] = Field(default_factory=lambda: ["pdf", "svg", "png"])
    appearance: dict[str, PlotAppearance] = Field(default_factory=dict)

    profile_axes: ProfileAxes = Field(default_factory=ProfileAxes)
    waterfall: Waterfall = Field(default_factory=Waterfall)
    replicate_statistics: bool = False
    group_styles: dict[str, CurveOptions] = Field(default_factory=dict)
    rate: RateOptions = Field(default_factory=RateOptions)
    extraction_mode: Literal["voltage_at_capacity", "capacity_at_voltage"] = "voltage_at_capacity"
    extraction_value: Annotated[float, Field(allow_inf_nan=False)] | None = None
    peak_tracking: TrackingSettings | None = None
    region_metric: RegionMetric = "capacity"
    region_definitions: dict[str, RegionSettings] = Field(default_factory=dict)
    polarisation: PolarisationSettings = Field(default_factory=lambda: PolarisationSettings(mode="curve"))
    polarisation_definitions: dict[str, PolarisationSettings] = Field(default_factory=dict)
    gitt_display: GittDisplay | None = None
    gitt_comparison: GittComparison = Field(default_factory=GittComparison)

    @field_validator("journal")
    @classmethod
    def known_journal(cls, journal):
        if journal not in JOURNALS:
            raise ValueError("Unknown publication journal style")
        return journal

    def settings(self):
        return ComparisonSettings.from_dict(self.model_dump(mode="json"))


class Appearance(Model):
    journal: str = "nature"
    formats: list[Format] = Field(default_factory=lambda: ["pdf", "svg", "png"])
    palette: str = "blues"
    ce_range: Literal["auto", "full"] = "auto"
    show_ce: bool = True
    dqde_units: Literal["au", "real"] = "au"
    evolution_cycles: Literal["all", "selected"] = "all"
    origin: bool = True
    plots: list[str] = Field(default_factory=lambda: list(workflow.FIGURE_NAMES))
    picked: str | None = None
    zoom: Literal["fit", "true", "x2"] = "fit"
    profile_axes: ProfileAxes | None = None
    plot_appearance: dict[str, PlotAppearance] | None = None
    composition: Composition | None = None
    publication_styles: dict[str, PlotAppearance] = Field(default_factory=dict)
    publication_axes: dict[str, ProfileAxes] = Field(default_factory=dict)
    page: PageOptions = Field(default_factory=PageOptions)

    @field_validator("palette")
    @classmethod
    def known_palette(cls, key):
        from ..palettes import valid_palette

        if not valid_palette(key):
            raise ValueError("Unknown publication palette")
        return key

    _journal = field_validator("journal")(Study.known_journal.__func__)

    @model_validator(mode="after")
    def known_plots(self):
        if set(self.plots) - set(workflow.FIGURE_NAMES) or (self.picked and self.picked not in workflow.FIGURE_NAMES):
            raise ValueError("Unknown publication plot")
        return self


class FigurePanel(Model):
    panel_id: str = Field(default_factory=lambda: uuid4().hex, pattern=r"^[0-9a-f]{32}$")
    study: Study
    label: str = Field(default="", max_length=80)
    native_dq_units: Literal["real", "au"] | None = None
    native_dq_orientation: Literal["vertical", "horizontal"] = "vertical"


class FigureGrid(Model):
    options: GridOptions = Field(default_factory=GridOptions)
    panels: list[FigurePanel] = Field(min_length=1, max_length=9)

    @model_validator(mode="after")
    def check_slots(self):
        if len({panel.panel_id for panel in self.panels}) != len(self.panels):
            raise ValueError("Each panel must have a unique identifier.")
        if len(self.panels) > self.options.rows * self.options.columns:
            raise ValueError("Choose a grid with enough slots for the selected panels.")
        return self


class Figure(Model):
    dataset_id: UUID | None = None
    comparison: Study | None = None
    comparison_name: str | None = None
    layout: FigureGrid | None = None
    cycles: list[Cycle] = Field(default_factory=list)
    appearance: Appearance = Field(default_factory=Appearance)
    annotation: str = Field(default="", max_length=1000)
    size_mm: tuple[Annotated[float, Field(gt=0, le=1000)], Annotated[float, Field(gt=0, le=1000)]] | None = None
    scientific_inputs: dict[str, Digest] = Field(default_factory=dict)
    frozen_inputs: dict[str, UUID] = Field(default_factory=dict)

    @model_validator(mode="after")
    def one_source(self):
        if sum(source is not None for source in (self.dataset_id, self.comparison, self.layout)) != 1:
            raise ValueError("A figure must specify one dataset, comparison or layout.")
        if self.comparison_name and self.comparison is None:
            raise ValueError("Only a comparison figure can link to a named comparison")
        return self

    def dataset_ids(self):
        if self.dataset_id is not None:
            return {str(self.dataset_id)}
        if self.layout is not None:
            return {key for panel in self.layout.panels for key in panel.study.members}
        return set(self.comparison.members)


class Manifest(Model):
    version: Literal[1, 2] = 2
    application_version: str = workflow.VERSION
    datasets: list[Dataset] = Field(default_factory=list)
    comparison: Study = Field(default_factory=Study)
    comparisons: dict[str, Study] = Field(default_factory=dict)
    figures: dict[str, Figure] = Field(default_factory=dict)
    figure_inputs: dict[UUID, Dataset] = Field(default_factory=dict)
    _figure_records: dict[UUID, Record] = PrivateAttr(default_factory=dict)
    publication_presets: dict[str, StylePreset] = Field(default_factory=dict)
    appearance: Appearance = Field(default_factory=Appearance)
    figure_ticks: dict[str, dict[str, bool]] = Field(default_factory=dict)
    active_dataset: UUID | None = None
    active_workspace: Literal["Overview", "Profiles", "Capacity", "dQ/dE", "Evolution", "Voltage", "dQ/dV Evolution", "Polarisation", "Timeline",
                              "Data", "Figures", "Comparison", "Data Cleaning", "GITT"] = "Overview"
    active_comparison: str | None = None
    active_figure: str | None = None
    comparison_publication: bool = False
    notes: str = ""

    @model_validator(mode="after")
    def references(self):
        ids = {str(item.dataset_id) for item in self.datasets}
        if len(ids) != len(self.datasets) or (self.active_dataset is not None and str(self.active_dataset) not in ids):
            raise ValueError("Invalid dataset identifiers or active dataset")
        for dataset in (*self.datasets, *self.figure_inputs.values()):
            if (dataset.reduced or dataset.captured_measurements) and dataset.sidecar is not None:
                raise ValueError("A captured measurement table cannot include an original sidecar")
            if dataset.reduced and dataset.captured_measurements:
                raise ValueError("A captured dataset cannot be both reduced and complete")
            if dataset.sidecar and dataset.sidecar.name.casefold() == dataset.source.name.casefold():
                raise ValueError("Source and sidecar filenames collide")
        studies = [self.comparison, *self.comparisons.values()]
        for figure in self.figures.values():
            edges = figure.dataset_ids()
            if edges - ids or set(figure.scientific_inputs) - edges:
                raise ValueError("A figure references a missing dataset")
            for key, revision in figure.frozen_inputs.items():
                snapshot = self.figure_inputs.get(revision)
                if key not in edges or snapshot is None or str(snapshot.dataset_id) != key:
                    raise ValueError("A figure references a missing or mismatched dataset revision")
            if figure.comparison_name is not None and figure.comparison_name not in self.comparisons:
                raise ValueError("A figure references a missing comparison")
        if any(set(study.members) - ids for study in studies) or set(self.figure_ticks) - ids:
            raise ValueError("A comparison or figure setting references a missing dataset")
        if any(set(ticks) - set(workflow.FIGURE_NAMES) for ticks in self.figure_ticks.values()):
            raise ValueError("Unknown figure checkbox setting")
        for configs, active in ((self.comparisons, self.active_comparison), (self.figures, self.active_figure)):
            if (any(not name.strip() for name in configs)
                    or (active is not None and active not in configs)):
                raise ValueError("Invalid named workspace reference")
        return self


def file_stamp(path: Path):
    try:
        stat = path.stat()
    except FileNotFoundError:
        return None
    return stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns


def _member(digest):
    return f"data/{digest}"


def _assets(manifest):
    for dataset in (*manifest.datasets, *manifest.figure_inputs.values()):
        yield dataset.source
        if dataset.sidecar is not None:
            yield dataset.sidecar


def _unique_keys(pairs):
    output = {}
    for key, val in pairs:
        if key in output:
            raise ValueError(f"Duplicate manifest key: {key}")
        output[key] = val
    return output


def _copy_verified(origin, destination, digest, budget=MAX_PAYLOAD):
    checksum = hashlib.sha256()
    total = 0
    while chunk := origin.read(BLOCK):
        total += len(chunk)
        if total > budget:
            raise ValueError("Project data exceed the supported archive size")
        checksum.update(chunk)
        destination.write(chunk)
    if checksum.hexdigest() != digest:
        raise ValueError("Source bytes changed or a project payload is corrupt")
    return total


def save_archive(path: Path, manifest: Manifest, files: list[tuple[Asset, Path]], expected_stamp):
    """Write a sibling temporary file, then replace the destination in one operation."""
    path = Path(path)
    raw = manifest.model_dump_json().encode("utf-8")
    Manifest.model_validate_json(raw)
    expected = {asset.sha256 for asset in _assets(manifest)}
    if len(raw) > MAX_MANIFEST or len(expected) + 1 > MAX_MEMBERS:
        raise ValueError("Project manifest exceeds its size limit")
    if len(files) > MAX_MEMBERS or sum(source.stat().st_size for _, source in files) > MAX_PAYLOAD:
        raise ValueError("Project payload exceeds the supported size")
    if {asset.sha256 for asset, _ in files} != expected:
        raise ValueError("Project source list does not match the manifest")
    fd, temporary = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w+b") as handle:
            with ZipFile(handle, "w", compression=ZIP_DEFLATED, compresslevel=3) as archive:
                archive.writestr(MANIFEST, raw)
                written = set()
                remaining = MAX_PAYLOAD
                for asset, source in files:
                    with source.open("rb") as origin:
                        if asset.sha256 in written:
                            if hashlib.file_digest(origin, "sha256").hexdigest() != asset.sha256:
                                raise ValueError(f"Source bytes changed: {asset.name}")
                            continue
                        with archive.open(_member(asset.sha256), "w", force_zip64=True) as destination:
                            try:
                                remaining -= _copy_verified(origin, destination, asset.sha256, remaining)
                            except ValueError as exc:
                                raise ValueError(f"{asset.name}: {exc}") from exc
                        written.add(asset.sha256)
            handle.flush()
            os.fsync(handle.fileno())
        if file_stamp(path) != expected_stamp:
            raise ValueError("The project changed on disk. Use Save Project As to write a separate copy.")
        os.replace(temporary, path)
    finally:
        Path(temporary).unlink(missing_ok=True)


def _read_manifest(archive):
    entries = archive.infolist()
    names = {info.filename for info in entries}
    if len(entries) > MAX_MEMBERS or len(names) != len(entries) or MANIFEST not in names:
        raise ValueError("Project ZIP has missing, duplicate or too many entries")
    if archive.getinfo(MANIFEST).file_size > MAX_MANIFEST:
        raise ValueError("Project manifest exceeds its size limit")
    raw = archive.read(MANIFEST)
    json.loads(raw, object_pairs_hook=_unique_keys)
    manifest = Manifest.model_validate_json(raw)
    expected = {_member(asset.sha256) for asset in _assets(manifest)}
    if names != expected | {MANIFEST}:
        raise ValueError("Project ZIP has unexpected or missing payload entries")
    if sum(archive.getinfo(_member(asset.sha256)).file_size for asset in _assets(manifest)) > MAX_PAYLOAD:
        raise ValueError("Project payload exceeds the supported size")
    return manifest


def load_archive(path: Path):
    """Verify and materialize only known assets in private per-dataset directories."""
    staging = tempfile.TemporaryDirectory(prefix="cyclara-project-")
    try:
        with ZipFile(path) as archive:
            manifest = _read_manifest(archive)
            records = []
            inputs = [(None, dataset) for dataset in manifest.datasets] + list(manifest.figure_inputs.items())
            for revision, dataset in inputs:
                directory = Path(staging.name) / ("datasets" if revision is None else "figures") / str(revision or dataset.dataset_id)
                directory.mkdir(parents=True)
                compact = dataset.reduced or dataset.captured_measurements
                for asset in (dataset.source, dataset.sidecar):
                    if asset is not None:
                        name = _member(asset.sha256)
                        filename = "retained.cyclara-table" if compact else asset.name
                        with archive.open(name) as source, (directory / filename).open("xb") as dest:
                            _copy_verified(source, dest, asset.sha256, archive.getinfo(name).file_size)
                source = directory / dataset.source.name
                try:
                    if compact:
                        from .cycle_removal import read_measurements

                        loaded = read_measurements(directory / "retained.cyclara-table", dataset.source.name)
                    else:
                        loaded = workflow.open_file(source, profile=dataset.mapping)
                    if (loaded.tab is None or (not compact and loaded.tab.source_sha256 != dataset.source.sha256)
                            or (loaded.compact_seg is not None) != dataset.reduced):
                        raise ValueError("Could not reproduce the saved import")
                    expected_sidecar = dataset.sidecar.name if dataset.sidecar is not None else None
                    found_sidecar = loaded.header_source if loaded.header_source != source.name else None
                    if found_sidecar != expected_sidecar:
                        raise ValueError("Could not reproduce the saved header sidecar")
                    rec = Record(source, loaded=loaded, dataset_id=str(dataset.dataset_id),
                                 plot_masks=set(dataset.plot_masks), plot_appearance=dataset.plot_appearance, display_label=dataset.display_label, color=dataset.color, default_color=dataset.default_color,
                                 answers=Answers(**dataset.answers.model_dump()), cycles_spec=dataset.cycles,
                                 focus_cycle=dataset.focus_cycle, differential=DifferentialSettings(**dataset.differential.model_dump()),
                                 profile=loaded.meta.get("profile"), composition=dataset.composition,
                                 profile_axes=dataset.profile_axes, captured_measurements=dataset.captured_measurements,
                                 update_source=Path(dataset.update_source) if dataset.update_source else None,
                                 cleaning_auto_exclude=dataset.cleaning_auto_exclude,
                                 cleaning_auto_pending=dataset.cleaning_auto_pending)
                    rec.peak_tracking = dataset.peak_tracking
                    rec.capacity_regions = dataset.capacity_regions
                    rec.polarisation = dataset.polarisation
                    rec.gitt_parameters, rec.gitt_display = dataset.gitt_parameters, dataset.gitt_display
                    rec.evolution_mode, rec.evolution_branch = dataset.evolution_mode, dataset.evolution_branch
                    rec.voltage_exclusions = frozenset(dataset.voltage_exclusions)
                    draft = dataset.draft_voltage_exclusions
                    rec.draft_voltage_exclusions = rec.voltage_exclusions if draft is None else frozenset(draft)
                    rec.automatic_voltage_exclusions = frozenset(dataset.automatic_voltage_exclusions)
                    draft_auto = dataset.draft_automatic_voltage_exclusions
                    rec.draft_automatic_voltage_exclusions = (rec.automatic_voltage_exclusions
                                                              if draft_auto is None else frozenset(draft_auto))
                    if (not rec.automatic_voltage_exclusions <= rec.voltage_exclusions
                            or not rec.draft_automatic_voltage_exclusions <= rec.draft_voltage_exclusions):
                        raise ValueError("Automatic cleaning rows must be included in the voltage mask")
                    review_rows = {point.row for point in dataset.ica_voltage_review}
                    smoothing_rows = set(rec.differential.smoothing.rows) if rec.differential.smoothing else set()
                    if any(row >= loaded.tab.n for row in rec.voltage_exclusions | rec.draft_voltage_exclusions
                           | set(rec.differential.keep_rows) | review_rows | smoothing_rows):
                        raise ValueError("A cleaning row is outside the original measurements")
                    rec._cycles_explicit = dataset.explicit_cycles
                    rec.run_settings = rec.effective_settings()
                    try:
                        rec.run = workflow.analyse_file(loaded, rec.run_settings, dqde_mv=rec.differential.bin_mV,
                                                        excluded_voltage_rows=rec.voltage_exclusions,
                                                        interpolation=rec.analysis_interpolation())
                        rec.run.selected = rec.selected_cycles()
                    except (ValueError, RuntimeError) as exc:
                        rec.analysis_error = str(exc)
                    if (rec.run and dataset.potential_column is not None
                            and rec.run.tab.labels.get("potential") != dataset.potential_column):
                        raise ValueError("The resolved voltage or potential column changed")
                    if revision is None:
                        records.append(rec)
                    else:
                        manifest._figure_records[revision] = rec
                except (ValueError, OSError, RuntimeError) as exc:
                    raise ValueError(f"{dataset.source.name}: {exc}") from exc
        return manifest, records, staging
    except BaseException:
        staging.cleanup()
        raise


def signature(rec):
    """Fingerprint scientific inputs independently of presentation and machine paths."""
    processing = Processing.model_validate(asdict(rec.differential)).model_dump()
    if getattr(rec.analysis_interpolation(), "smoothing", None) is None:
        processing.pop("smoothing")
    if rec.differential.method != "qv":
        for key in ("auto_clean", "tolerance_mV", "conservative", "keep_rows"):
            del processing[key]  # keep fingerprints of figures created with the historical methods
    inputs = [workflow.VERSION, rec.source_fingerprint, rec.loaded.header_sha256 if rec.loaded else None,
                      rec.import_mapping, ScientificAnswers.model_validate(rec.answers.to_dict()).model_dump(exclude={"active_material", "mass_mps_source"}),
                      processing]
    if rec.loaded is not None and rec.loaded.compact_seg is not None:
        inputs.append({"cycle_removal": rec.loaded.meta["cycle_removal"]})
    if rec.composition is not None:
        inputs.append({"composition": rec.composition.model_dump(mode="json", exclude={"molar_mass_mode"})})
    gitt_params = rec.gitt_parameters
    # Keep historical figure fingerprints when no scientific point edits or exclusions are present.
    omit = {"quality"}
    if gitt_params.diffusion_version == "legacy":
        omit.add("diffusion_version")
    if gitt_params.density_g_cm3 is None:
        omit.add("density_g_cm3")
    if not gitt_params.point_overrides:
        omit.add("point_overrides")
    if not gitt_params.excluded_pulses:
        omit.add("excluded_pulses")
    gitt_fields = gitt_params.model_dump(mode="json", exclude=omit)
    if gitt_params.excluded_pulses:
        gitt_fields["excluded_pulses"] = sorted(gitt_params.excluded_pulses)
    if gitt_fields != GittParameters().model_dump(mode="json", exclude=omit):
        inputs.append({"gitt_parameters": gitt_fields})
    if rec.differential.method == "qv" and not rec.differential.conservative:
        inputs.append({"qv_calculation": "sorted-xy"})
    if rec.voltage_exclusions:
        inputs.append({"scientific_voltage_exclusions": sorted(rec.voltage_exclusions)})
    if rec.automatic_voltage_exclusions:
        inputs.append({"automatic_voltage_exclusions": sorted(rec.automatic_voltage_exclusions)})
    raw = json.dumps(inputs, sort_keys=True, allow_nan=False, default=str).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()
