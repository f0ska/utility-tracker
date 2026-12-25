# Meter accounting

This document owns the rules for meter sources, episodes, quantities, and meter
installation and removal. [Household accounting](household-integration-spec.md)
owns months, saved charges and readings. The [service model](service-model.md) owns
the binding of a service to its sources.

## Streams and episodes

- A measurement stream belongs to one household and survives meter replacement. Its
  channels have stable IDs, roles and units. Day and night are separate channels of
  one stream.
- Components are bound to a channel explicitly. Water supply and drainage can use the
  same quantity. Equal units never imply a shared source.
- An episode records one interval from installation to removal with its own opening and
  closing readings. A new installation always starts a new episode, even with the same
  physical meter. Removed episodes stay in the history.
- An absent meter has no episode. Provider amounts and payments remain available.
- Changing a provider or account does not require reinstalling the meter.

## Quantity calculation

`calculate_monthly_consumption(stream, episodes, month, *, allow_reporting_gaps=False)`
in `core/metering.py` checks the complete history of the stream before it returns a
result. Invalid input raises `MeteringError`, a `ValueError`. Records are frozen
dataclasses. Collections are tuples, and readings are `Decimal`.

| Public record | Fields and meaning |
| --- | --- |
| `MeasurementChannel` | `channel_id`, semantic `role`, `unit`. |
| `MeasurementStream` | `stream_id`, `household_id`, nonempty `channels` tuple. |
| `MeterBoundary` | Calendar `month` in `YYYY-MM` (years 0001–9999), nonnegative integer `sequence`; booleans are rejected. |
| `ChannelValue` | Explicit `channel_id` and finite nonnegative `Decimal` `value`. |
| `MonthlyReading` | `month` and `values` tuple; channels may be omitted to represent incomplete input. |
| `MeterEpisode` | Unique `episode_id`, `stream_id`, `opening`, complete `opening_values`, optional paired `closing`/complete `closing_values`, and monthly `readings`. |
| `MonthlyConsumption` | `month`, `stream_id`, `channels`, `missing_endpoints`, and `active_episode_id` at month end or `None`. |
| `ChannelConsumption` | `channel_id`, `known_subtotal` from complete episode-local differences, and complete `quantity` or `None`. |
| `MissingEndpoint` | `episode_id`, `channel_id`, required `month`, and `kind` (`previous_month` or `current_month`). |

Opening and closing readings contain exactly one value for every channel. These are
rejected: duplicate or empty identities, duplicate values or reading months, unknown
channels, foreign stream IDs, invalid months or sequences, mutable collections, values
that are not finite nonnegative `Decimal`, and readings that decrease within an episode.
A decrease is never interpreted as a reset or rollover.

Boundaries are ordered by month and sequence and are unique within a stream. An opening
precedes its closing, episodes do not overlap, and an open episode is the last one. The
order of the input tuples has no effect. A gap between episodes adds no consumption. A
monthly reading is the month-end value of an episode that is active at that month end.
In the month of removal the closing value is used instead.

For each episode that intersects the month and each channel:

1. The start is the opening value if the episode opened in that month. Otherwise it is
   the reading of the preceding month. With `allow_reporting_gaps=True` it is the last
   earlier reading of the same episode, or its opening.
2. The end is the closing value if the episode closed in that month, otherwise the
   reading of that month.
3. The difference is added only when both values exist. Values of different episodes are
   never subtracted from each other.
4. Every missing endpoint is reported. The channel's `quantity` is then `None`, and
   `known_subtotal` holds the complete part.

Household accounting always allows reporting gaps, so a skipped month adds its usage to
the next saved month. A complete zero is a measured zero, while `None` is incomplete
input. A month without episodes gives zero and requests no readings.
`active_episode_id=None` means that no meter is installed at month end.

## Worked scenarios

| Scenario | Expected result |
| --- | --- |
| Same-month old → temporary → returned | Old opens 1000 and closes 1012; temporary opens 50 and closes 57; returned opens 1015 and ends month at 1023: `(1012−1000)+(57−50)+(1023−1015)=27`. Three episodes; return never uses 1012 as its baseline. |
| Multiple same-month replacements | Close old at sequence 1, open temporary at 2, close it at 3, open returned at 4; reversed input tuple order gives the same result. |
| Continuous episode | June opening 10, June month-end 15, July month-end 15, August month-end 19 gives 5, 0, 4. Month boundaries do not reinstall the meter. |
| Missing preceding month | June reading 15, missing July, August reading 19. Strict calculation: August is incomplete. With reporting gaps: August is 4, measured from June. |
| Removal without replacement | Opening 1000 and closing 1012 in June gives June quantity 12 and no active meter; July needs no reading and has zero measured quantity. |
| Return after several months | Keep a temporary episode continuous until its removal month; create a fresh returned episode with its own new opening values. No return duration is assumed. |
| Partial day/night input | Closed episode contributes day 10/night 4; new episode contributes day 3 but lacks night endpoint: day quantity 13, night known subtotal 4, night quantity `None`. |

## Quantities in billing

`calculate_utility_period(..., metered_quantities=...)` accepts named quantities that
cover every metered component exactly once with finite nonnegative `Decimal` values.
Otherwise it raises `PeriodCalculationError`. Nonempty current or previous readings are
ambiguous together with these quantities and are rejected. This check also applies to
billed-only services. An `agreement_interval` must lie within the month.

## Storage

- `SQLiteMetering.initialize()` is additive and safe to repeat. It creates only
  `metering_*` structures.
- Streams and identities are insert-only. Persisted opening and closing values are
  changed only by the reading correction of household accounting.
- `install`, `remove` and `save_monthly_reading` require the expected stream revision
  and increase it by one. A stale or repeated command raises `MeteringConflictError`.
- Each write is one transaction. A failure restores all rows and the revision.
- Final readings may replace a saved reading of the same month only with values that are
  not lower.
- Streams of a household are changed only through the household workflow, and an
  archived household rejects every change.
- A stream activated by the previous accounting stays unavailable until the
  [household migration](household-migration.md) transfers it. The tables
  `metering_write_scope` and the activation records remain for that purpose only.
- Months before the migration cutover are immutable.

## Automatic operation month

Qt installation and removal, and an installation during Qt first-run setup, have no month
field. The operation uses the previous calendar month by the Kyiv clock unless that month
is closed. It then uses the current month. The previous month is closed when:

- its household period is saved;
- the relevant episode has readings saved for it; or
- no episode is relevant and a payment effective in that month exists on an account of a
  service that uses the stream.

The current month is also used when collection starts in it. The form is prepared again
and compared when it is saved. Any difference, including a change of the calendar month,
is a conflict without writes.

## Physical meters in GTK

- «Лічильники» creates the source, the physical meter and its opening readings together.
  The month is chosen explicitly and cannot be in the future. The dates of
  installation and removal are optional.
- The name, serial number and dates of a meter can be edited. The accounting history stays
  as saved.
- A removed meter cannot be used for later months or installed again. Add it as a new meter
  and connect the service to it.
- Replacement adds the usage of both meters in the month of the change.

## Collection gaps

- Collection from a stream continues while at least one active service uses it. An
  inactive service does not interrupt other services.
- When collection stops after a month, the episode closes with the readings of that month.
  If they are already saved, they become the closing readings and the saved charge stays
  unchanged. Until they are entered, the source cannot be resumed.
- After a month without collection, resumption needs complete opening readings and starts
  a new episode. The value may be equal to or lower than the previous one.
- Without such a gap the episode continues, and extra opening readings are rejected.
