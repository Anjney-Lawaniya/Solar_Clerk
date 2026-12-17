"""Solar Clerk clear-sky and PV energy engine. Pure standard library only.

Spec: ROADMAP.md section 3 ("Irradiance and temperature"); MODEL_REV tags the
result set. Pure functions: no I/O, no clock reads, no module-level mutable
state, no third-party packages. Wire shapes and bounds belong to contract.py.

Public surface (imported by attribution.py, planner.py, tests/test_physics.py):
    SiteGeometry, PlantConfig, SunPosition, ErbsResult, ClearSkyHour, PlantStep
    noaa_sun_position, haurwitz_ghi, extraterrestrial_normal_irradiance,
    erbs_diffuse_fraction, erbs_decomposition, plane_of_array_irradiance,
    clear_sky_hour, clear_sky_day, sapm_cell_temperature,
    temperature_multiplier, pvwatts_dc_kw, ac_power_kw, interval_energy_kwh,
    plant_step

Units: W/m2, degC, m/s, kW, kWh, degrees (azimuth clockwise from north), and
timezone-aware datetimes converted to UTC internally.
"""

from __future__ import annotations

import calendar
import math
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

MODEL_REV = "noaa-haurwitz-erbs-sapm-static:v1"
SOLAR_CONSTANT_W_M2 = 1366.1
GROUND_ALBEDO = 0.20
HAURWITZ_SCALE, HAURWITZ_DECAY = 1098.0, 0.059
ERBS_MIN_COS_ZENITH, ERBS_HIGH_ZENITH_DEG = 0.065, 87.0
REFERENCE_CELL_TEMP_C = 25.0
DEFAULT_GAMMA_C = -0.0047
DEFAULT_INVERTER_EFFICIENCY = 0.96
MIDPOINT_SAMPLE_MINUTES = (5, 15, 25, 35, 45, 55)
MOUNT_OPEN_RACK_GLASS_POLYMER = "open_rack_glass_polymer"
MOUNT_CLOSE_MOUNT_GLASS_GLASS = "close_mount_glass_glass"

# Sandia SAPM coefficients (a, b, delta_t). Open-rack glass/polymer is the
# default and the value shown when the user has not selected a construction.
SAPM_COEFFICIENTS = {
    MOUNT_OPEN_RACK_GLASS_POLYMER: (-3.56, -0.075, 3.0),
    MOUNT_CLOSE_MOUNT_GLASS_GLASS: (-2.98, -0.0471, 1.0),
}


@dataclass(frozen=True)
class SiteGeometry:
    """Panel geometry; azimuth is degrees clockwise from north."""

    lat_deg: float
    lon_deg: float
    tilt_deg: float
    az_north_deg: float

    def __post_init__(self) -> None:
        if not (-90.0 <= self.lat_deg <= 90.0 and -180.0 <= self.lon_deg <= 180.0):
            raise ValueError("lat_deg or lon_deg out of range")
        if not (0.0 <= self.tilt_deg <= 90.0 and 0.0 <= self.az_north_deg < 360.0):
            raise ValueError("tilt_deg or az_north_deg out of range")


@dataclass(frozen=True)
class PlantConfig:
    """Fixed plant parameters for one run; never backed out of a result."""

    dc_kwp: float
    ac_kw: float | None = None
    mount: str = MOUNT_OPEN_RACK_GLASS_POLYMER
    gamma_c: float = DEFAULT_GAMMA_C
    inverter_eff: float = DEFAULT_INVERTER_EFFICIENCY
    soiling_ratio: float = 1.0

    def __post_init__(self) -> None:
        if self.dc_kwp <= 0.0 or (self.ac_kw is not None and self.ac_kw <= 0.0):
            raise ValueError("dc_kwp and ac_kw must be positive")
        if self.mount not in SAPM_COEFFICIENTS:
            raise ValueError(f"unknown mount construction: {self.mount!r}")
        if not (0.0 <= self.soiling_ratio <= 1.0 and 0.0 < self.inverter_eff <= 1.0):
            raise ValueError("soiling_ratio must be in [0, 1]; inverter_eff in (0, 1]")
        if not math.isfinite(self.gamma_c):
            raise ValueError("gamma_c must be finite")


@dataclass(frozen=True)
class SunPosition:
    """NOAA solar position. ``zenith_deg`` is geometric and used as an
    approximation to the apparent (refracted) zenith; results inherit that."""

    when_utc: datetime
    declination_deg: float
    equation_of_time_min: float
    hour_angle_deg: float
    zenith_deg: float
    azimuth_deg: float
    cos_zenith: float


@dataclass(frozen=True)
class ErbsResult:
    """GHI decomposition for one instant."""

    ghi_w_m2: float
    dni_w_m2: float
    dhi_w_m2: float
    diffuse_fraction: float
    clearness_index: float
    extraterrestrial_w_m2: float
    zenith_deg: float


@dataclass(frozen=True)
class ClearSkyHour:
    """One hourly clear-sky mean built from six within-hour midpoint samples."""

    hour_start_utc: datetime
    mean_ghi_w_m2: float
    mean_dni_w_m2: float
    mean_dhi_w_m2: float
    mean_poa_w_m2: float
    mean_cos_zenith: float
    mean_zenith_deg: float
    mean_clearness_index: float
    sample_count: int


@dataclass(frozen=True)
class PlantStep:
    """One interval of plant output; energy already carries the duration."""

    poa_w_m2: float
    duration_h: float
    tcell_c: float
    pdc_kw: float
    pac_kw: float
    energy_kwh: float


def _as_utc(when: datetime) -> datetime:
    if when.tzinfo is None:
        raise ValueError("solar position needs a timezone-aware datetime")
    return when.astimezone(timezone.utc)


def _clamp(value: float, low: float, high: float) -> float:
    return low if value < low else high if value > high else value


def noaa_sun_position(when_utc: datetime, lat_deg: float, lon_deg: float) -> SunPosition:
    """NOAA solar position: UTC in, longitude east positive (timezone 0)."""
    utc = _as_utc(when_utc)
    day_of_year = utc.timetuple().tm_yday
    days_in_year = 366 if calendar.isleap(utc.year) else 365
    hour = utc.hour + utc.minute / 60.0 + utc.second / 3600.0 + utc.microsecond / 3.6e9
    gamma = 2.0 * math.pi / days_in_year * (day_of_year - 1 + (hour - 12.0) / 24.0)
    c1, c2, c3 = math.cos(gamma), math.cos(2.0 * gamma), math.cos(3.0 * gamma)
    s1, s2, s3 = math.sin(gamma), math.sin(2.0 * gamma), math.sin(3.0 * gamma)
    eq_time = 229.18 * (
        0.000075 + 0.001868 * c1 - 0.032077 * s1 - 0.014615 * c2 - 0.040849 * s2
    )
    decl_deg = math.degrees(
        0.006918 - 0.399912 * c1 + 0.070257 * s1 - 0.006758 * c2 + 0.000907 * s2
        - 0.002697 * c3 + 0.001480 * s3
    )
    hour_angle_deg = (hour * 60.0 + eq_time + 4.0 * lon_deg) / 4.0 - 180.0
    lat, decl = math.radians(lat_deg), math.radians(decl_deg)
    ha = math.radians(hour_angle_deg)
    cos_zenith = _clamp(
        math.sin(lat) * math.sin(decl) + math.cos(lat) * math.cos(decl) * math.cos(ha),
        -1.0,
        1.0,
    )
    zenith_deg = math.degrees(math.acos(cos_zenith))
    sin_zenith = math.sin(math.radians(zenith_deg))
    if sin_zenith < 1e-9:
        azimuth_deg = 0.0
    else:
        # atan2 carries the quadrant: east (azimuth < 180) before solar noon.
        sin_az = -math.cos(decl) * math.sin(ha) / sin_zenith
        cos_lat = math.cos(lat)
        cos_az = 0.0
        if abs(cos_lat) > 1e-12:
            cos_az = (math.sin(decl) - math.sin(lat) * cos_zenith) / sin_zenith / cos_lat
        azimuth_deg = math.degrees(math.atan2(sin_az, cos_az)) % 360.0
    return SunPosition(
        when_utc=utc,
        declination_deg=decl_deg,
        equation_of_time_min=eq_time,
        hour_angle_deg=hour_angle_deg,
        zenith_deg=zenith_deg,
        azimuth_deg=azimuth_deg,
        cos_zenith=cos_zenith,
    )


def haurwitz_ghi(cos_zenith: float) -> float:
    """Haurwitz clear-sky GHI (W/m2); exactly zero at and below the horizon."""
    if cos_zenith <= 0.0:
        return 0.0
    return HAURWITZ_SCALE * cos_zenith * math.exp(-HAURWITZ_DECAY / cos_zenith)


def extraterrestrial_normal_irradiance(day_of_year: int) -> float:
    """Extraterrestrial normal irradiance (W/m2), Erbs/pvlib coefficients."""
    b = 2.0 * math.pi * (day_of_year - 1) / 365.0
    return SOLAR_CONSTANT_W_M2 * (
        1.00011 + 0.034221 * math.cos(b) + 0.00128 * math.sin(b)
        + 0.000719 * math.cos(2.0 * b) + 0.000077 * math.sin(2.0 * b)
    )


def erbs_diffuse_fraction(clearness_index: float) -> float:
    """Erbs diffuse fraction for a clamped clearness index."""
    kt = _clamp(clearness_index, 0.0, 1.0)
    if kt <= 0.22:
        return 1.0 - 0.09 * kt
    if kt <= 0.80:
        return 0.9511 - 0.1604 * kt + 4.388 * kt**2 - 16.638 * kt**3 + 12.336 * kt**4
    return 0.165


def erbs_decomposition(ghi_w_m2: float, cos_zenith: float, day_of_year: int) -> ErbsResult:
    """Erbs GHI -> DNI/DHI. Night and zero GHI give zero beam and diffuse."""
    zenith_deg = math.degrees(math.acos(_clamp(cos_zenith, -1.0, 1.0)))
    extraterrestrial = extraterrestrial_normal_irradiance(day_of_year)
    if ghi_w_m2 <= 0.0 or cos_zenith <= 0.0:
        return ErbsResult(0.0, 0.0, 0.0, 0.0, 0.0, extraterrestrial, zenith_deg)
    kt = _clamp(
        ghi_w_m2 / (extraterrestrial * max(cos_zenith, ERBS_MIN_COS_ZENITH)), 0.0, 1.0
    )
    diffuse_fraction = erbs_diffuse_fraction(kt)
    if zenith_deg > ERBS_HIGH_ZENITH_DEG:
        # Above 87 degrees the beam is unreliable: all GHI is treated as diffuse.
        return ErbsResult(
            ghi_w_m2, 0.0, ghi_w_m2, diffuse_fraction, kt, extraterrestrial, zenith_deg
        )
    dhi = diffuse_fraction * ghi_w_m2
    return ErbsResult(
        ghi_w_m2, (ghi_w_m2 - dhi) / cos_zenith, dhi, diffuse_fraction, kt,
        extraterrestrial, zenith_deg,
    )


def plane_of_array_irradiance(
    dni_w_m2: float,
    dhi_w_m2: float,
    ghi_w_m2: float,
    cos_zenith: float,
    sun_azimuth_deg: float,
    tilt_deg: float,
    module_azimuth_deg: float,
    albedo: float = GROUND_ALBEDO,
) -> float:
    """Isotropic POA transposition: beam + sky diffuse + ground reflected."""
    cos_zenith = _clamp(cos_zenith, -1.0, 1.0)
    sin_zenith = math.sqrt(max(0.0, 1.0 - cos_zenith * cos_zenith))
    tilt = math.radians(tilt_deg)
    delta_az = math.radians(sun_azimuth_deg - module_azimuth_deg)
    mu = cos_zenith * math.cos(tilt) + sin_zenith * math.sin(tilt) * math.cos(delta_az)
    beam = dni_w_m2 * max(0.0, mu)
    sky = dhi_w_m2 * (1.0 + math.cos(tilt)) / 2.0
    ground = ghi_w_m2 * albedo * (1.0 - math.cos(tilt)) / 2.0
    return max(0.0, beam + sky + ground)


def clear_sky_hour(
    site: SiteGeometry,
    hour_start_utc: datetime,
    sample_minutes: tuple[int, ...] = MIDPOINT_SAMPLE_MINUTES,
) -> ClearSkyHour:
    """Clear-sky hour mean from the six within-hour midpoint samples."""
    start = _as_utc(hour_start_utc)
    day_of_year = start.timetuple().tm_yday
    ghi_total = dni_total = dhi_total = poa_total = 0.0
    cos_total = zenith_total = kt_total = 0.0
    for minute in sample_minutes:
        sun = noaa_sun_position(
            start + timedelta(minutes=minute), site.lat_deg, site.lon_deg
        )
        ghi = haurwitz_ghi(sun.cos_zenith)
        erbs = erbs_decomposition(ghi, sun.cos_zenith, day_of_year)
        ghi_total += ghi
        dni_total += erbs.dni_w_m2
        dhi_total += erbs.dhi_w_m2
        kt_total += erbs.clearness_index
        cos_total += sun.cos_zenith
        zenith_total += sun.zenith_deg
        poa_total += plane_of_array_irradiance(
            erbs.dni_w_m2, erbs.dhi_w_m2, ghi, sun.cos_zenith,
            sun.azimuth_deg, site.tilt_deg, site.az_north_deg,
        )
    count = float(len(sample_minutes))
    return ClearSkyHour(
        hour_start_utc=start,
        mean_ghi_w_m2=ghi_total / count,
        mean_dni_w_m2=dni_total / count,
        mean_dhi_w_m2=dhi_total / count,
        mean_poa_w_m2=poa_total / count,
        mean_cos_zenith=cos_total / count,
        mean_zenith_deg=zenith_total / count,
        mean_clearness_index=kt_total / count,
        sample_count=len(sample_minutes),
    )


def clear_sky_day(
    site: SiteGeometry, day_start_utc: datetime, hours: int = 24
) -> tuple[ClearSkyHour, ...]:
    """Consecutive hourly clear-sky means starting at ``day_start_utc``."""
    start = _as_utc(day_start_utc)
    return tuple(clear_sky_hour(site, start + timedelta(hours=i)) for i in range(hours))


def sapm_cell_temperature(
    poa_w_m2: float,
    air_temp_c: float,
    wind_m_s: float,
    mount: str = MOUNT_OPEN_RACK_GLASS_POLYMER,
) -> float:
    """Sandia SAPM cell temperature (degC) from weather POA and air temperature."""
    try:
        a, b, delta_t = SAPM_COEFFICIENTS[mount]
    except KeyError:
        raise ValueError(f"unknown mount construction: {mount!r}") from None
    irradiance = max(0.0, poa_w_m2)
    return (
        air_temp_c + irradiance * math.exp(a + b * wind_m_s)
        + irradiance / 1000.0 * delta_t
    )


def temperature_multiplier(tcell_c: float, gamma_c: float = DEFAULT_GAMMA_C) -> float:
    """PVWatts temperature multiplier; a cold-weather gain is never clamped to 1."""
    return max(0.0, 1.0 + gamma_c * (tcell_c - REFERENCE_CELL_TEMP_C))


def pvwatts_dc_kw(
    poa_w_m2: float,
    tcell_c: float,
    dc_kwp: float,
    gamma_c: float = DEFAULT_GAMMA_C,
    soiling_ratio: float = 1.0,
) -> float:
    """PVWatts DC power (kW) at the plane-of-array irradiance."""
    if poa_w_m2 <= 0.0 or dc_kwp <= 0.0:
        return 0.0
    return (
        dc_kwp * (poa_w_m2 / 1000.0) * temperature_multiplier(tcell_c, gamma_c)
        * _clamp(soiling_ratio, 0.0, 1.0)
    )


def ac_power_kw(
    pdc_kw: float,
    ac_kw: float | None = None,
    inverter_eff: float = DEFAULT_INVERTER_EFFICIENCY,
) -> float:
    """Constant-efficiency AC conversion with a hard inverter clip at ac_kw."""
    if pdc_kw <= 0.0:
        return 0.0
    pac = inverter_eff * pdc_kw
    return pac if ac_kw is None else min(ac_kw, pac)


def interval_energy_kwh(power_kw: float, duration_h: float) -> float:
    """Energy over an interval: convert kW to kWh before summing."""
    if duration_h < 0.0:
        raise ValueError("duration_h must be non-negative")
    return max(0.0, power_kw) * duration_h


def plant_step(
    poa_w_m2: float | None,
    air_temp_c: float | None,
    wind_m_s: float | None,
    duration_h: float,
    plant: PlantConfig,
) -> PlantStep | None:
    """One interval of plant output, or None when energy-critical weather is missing.

    A missing input is a gap (null), never a zero reading.
    """
    if poa_w_m2 is None or air_temp_c is None or wind_m_s is None:
        return None
    tcell_c = sapm_cell_temperature(poa_w_m2, air_temp_c, wind_m_s, plant.mount)
    pdc_kw = pvwatts_dc_kw(
        poa_w_m2, tcell_c, plant.dc_kwp, plant.gamma_c, plant.soiling_ratio
    )
    pac_kw = ac_power_kw(pdc_kw, plant.ac_kw, plant.inverter_eff)
    return PlantStep(
        poa_w_m2=max(0.0, poa_w_m2),
        duration_h=duration_h,
        tcell_c=tcell_c,
        pdc_kw=pdc_kw,
        pac_kw=pac_kw,
        energy_kwh=interval_energy_kwh(pac_kw, duration_h),
    )
