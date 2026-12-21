"""Monthly episode-local measurement, independent of billing and persistence."""

import re
from dataclasses import dataclass
from decimal import Decimal
from typing import Literal


class MeteringError(ValueError):
    """Malformed stream history or measurement input."""


@dataclass(frozen=True)
class MeasurementChannel:
    channel_id: str
    role: str
    unit: str


@dataclass(frozen=True)
class MeasurementStream:
    stream_id: str
    household_id: str
    channels: tuple[MeasurementChannel, ...]


@dataclass(frozen=True, order=True)
class MeterBoundary:
    month: str
    sequence: int


@dataclass(frozen=True)
class ChannelValue:
    channel_id: str
    value: Decimal


@dataclass(frozen=True)
class MonthlyReading:
    month: str
    values: tuple[ChannelValue, ...]


@dataclass(frozen=True)
class MeterEpisode:
    episode_id: str
    stream_id: str
    opening: MeterBoundary
    opening_values: tuple[ChannelValue, ...]
    closing: MeterBoundary | None = None
    closing_values: tuple[ChannelValue, ...] | None = None
    readings: tuple[MonthlyReading, ...] = ()


@dataclass(frozen=True)
class MissingEndpoint:
    episode_id: str
    channel_id: str
    month: str
    kind: Literal["previous_month", "current_month"]


@dataclass(frozen=True)
class ChannelConsumption:
    channel_id: str
    known_subtotal: Decimal
    quantity: Decimal | None


@dataclass(frozen=True)
class MonthlyConsumption:
    month: str
    stream_id: str
    channels: tuple[ChannelConsumption, ...]
    missing_endpoints: tuple[MissingEndpoint, ...]
    active_episode_id: str | None


def _month(value: str) -> None:
    if (
        not isinstance(value, str)
        or re.fullmatch(r"[0-9]{4}-(0[1-9]|1[0-2])", value) is None
        or value[:4] == "0000"
    ):
        raise MeteringError("Expected a YYYY-MM calendar month")


def _identity(value: str) -> None:
    if not isinstance(value, str) or not value.strip():
        raise MeteringError("Identities, roles and units must be nonempty strings")


def _tuple(value: object) -> None:
    if not isinstance(value, tuple):
        raise MeteringError("Collections must be immutable tuples")


def _boundary(value: MeterBoundary) -> None:
    _month(value.month)
    if type(value.sequence) is not int or value.sequence < 0:
        raise MeteringError("Boundary sequence must be a nonnegative integer")


def _values(
    values: tuple[ChannelValue, ...], channels: set[str], *, complete: bool
) -> dict[str, Decimal]:
    _tuple(values)
    result: dict[str, Decimal] = {}
    for entry in values:
        if entry.channel_id not in channels or entry.channel_id in result:
            raise MeteringError("Unknown or duplicate channel value")
        if (
            not isinstance(entry.value, Decimal)
            or not entry.value.is_finite()
            or entry.value < 0
        ):
            raise MeteringError("Readings must be finite nonnegative Decimal values")
        result[entry.channel_id] = entry.value
    if complete and result.keys() != channels:
        raise MeteringError("Every endpoint must contain all stream channels")
    return result


def _previous_month(month: str) -> str:
    year, number = map(int, month.split("-"))
    return f"{year - 1:04d}-12" if number == 1 else f"{year:04d}-{number - 1:02d}"


def calculate_monthly_consumption(
    stream: MeasurementStream, episodes: tuple[MeterEpisode, ...], month: str,
    *, allow_reporting_gaps: bool = False,
) -> MonthlyConsumption:
    """Validate the complete supplied stream history, then sum local deltas.

    Gaps carry no inferred quantity. Missing immediately preceding baselines or
    current readings make only the affected channel incomplete. Household reporting
    can instead use each channel's last actual observation within the episode.
    """
    _month(month)
    _identity(stream.stream_id)
    _identity(stream.household_id)
    _tuple(stream.channels)
    _tuple(episodes)
    channels: set[str] = set()
    for channel in stream.channels:
        for text in (channel.channel_id, channel.role, channel.unit):
            _identity(text)
        if channel.channel_id in channels:
            raise MeteringError("Duplicate channel identity")
        channels.add(channel.channel_id)
    if not channels:
        raise MeteringError("A stream needs at least one channel")

    ids: set[str] = set()
    positions: set[MeterBoundary] = set()
    # Validated maps stay local; immutable public inputs retain no mutable maps.
    validated: list[
        tuple[
            MeterEpisode,
            dict[str, Decimal],
            dict[str, Decimal],
            dict[str, dict[str, Decimal]],
        ]
    ] = []
    for episode in episodes:
        _identity(episode.episode_id)
        if episode.episode_id in ids or episode.stream_id != stream.stream_id:
            raise MeteringError("Duplicate episode identity or incompatible stream")
        ids.add(episode.episode_id)
        _boundary(episode.opening)
        if (episode.closing is None) != (episode.closing_values is None):
            raise MeteringError("Closing boundary and values must be present together")
        boundaries = (
            (episode.opening,)
            if episode.closing is None
            else (episode.opening, episode.closing)
        )
        for boundary in boundaries:
            _boundary(boundary)
            if boundary in positions:
                raise MeteringError("Duplicate boundary position")
            positions.add(boundary)
        if episode.closing is not None and episode.opening >= episode.closing:
            raise MeteringError("Opening must precede closing")
        opening = _values(episode.opening_values, channels, complete=True)
        closing = (
            {}
            if episode.closing_values is None
            else _values(episode.closing_values, channels, complete=True)
        )
        _tuple(episode.readings)
        readings: dict[str, dict[str, Decimal]] = {}
        for reading in episode.readings:
            _month(reading.month)
            if reading.month in readings:
                raise MeteringError("Duplicate monthly reading")
            if reading.month < episode.opening.month or (
                episode.closing is not None and reading.month >= episode.closing.month
            ):
                raise MeteringError("Monthly reading outside active month-end lifetime")
            readings[reading.month] = _values(reading.values, channels, complete=False)
        previous = opening.copy()
        for values in [readings[key] for key in sorted(readings)] + [closing]:
            for channel_id, value in values.items():
                if value < previous[channel_id]:
                    raise MeteringError("Readings must not decrease within an episode")
                previous[channel_id] = value
        validated.append((episode, opening, closing, readings))
    validated.sort(key=lambda item: item[0].opening)
    for earlier, later in zip(validated, validated[1:]):
        if earlier[0].closing is None or earlier[0].closing >= later[0].opening:
            raise MeteringError("Episodes must not overlap")

    totals = dict.fromkeys(channels, Decimal(0))
    missing: list[MissingEndpoint] = []
    active: str | None = None
    for episode, opening, closing, readings in validated:
        if episode.opening.month > month or (
            episode.closing is not None and episode.closing.month < month
        ):
            continue
        if episode.closing is None or episode.closing.month > month:
            active = episode.episode_id
        baseline_month = _previous_month(month)
        start = (
            opening
            if episode.opening.month == month
            else readings.get(baseline_month, {})
        )
        if allow_reporting_gaps:
            start = opening.copy()
            for observed_month in sorted(readings):
                if observed_month >= month:
                    break
                start.update(readings[observed_month])
        end = (
            closing
            if episode.closing is not None and episode.closing.month == month
            else readings.get(month, {})
        )
        for channel in stream.channels:
            key = channel.channel_id
            if key not in start:
                missing.append(
                    MissingEndpoint(
                        episode.episode_id, key, baseline_month, "previous_month"
                    )
                )
            if key not in end:
                missing.append(
                    MissingEndpoint(episode.episode_id, key, month, "current_month")
                )
            if key in start and key in end:
                totals[key] += end[key] - start[key]
    incomplete = {endpoint.channel_id for endpoint in missing}
    return MonthlyConsumption(
        month,
        stream.stream_id,
        tuple(
            ChannelConsumption(
                channel.channel_id,
                totals[channel.channel_id],
                None
                if channel.channel_id in incomplete
                else totals[channel.channel_id],
            )
            for channel in stream.channels
        ),
        tuple(missing),
        active,
    )
