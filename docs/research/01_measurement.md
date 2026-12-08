# 1. Measurement and physical accounting

The chapter lists the hours that were requested and the hours that arrived. A missing delivery interval keeps its UTC timestamp and its Danish local timestamp. The research label is `unclassified_absence`, with a location of interior gap, leading absence or trailing absence. A stored validation expectation is copied into `warehouse_expectation` when one exists. The chapter does not treat every gap as a publication delay.

Field availability is reported by column. A null Great Britain exchange or a null unknown-production value stays null. It is not drawn or summed as zero. The first non-null Great Britain hour in a given warehouse is an observed availability boundary, not a commissioning date.

Commercial self-consumption is part of grid consumption. From 2026-09-01 00:00 UTC the published series ends. Hours after that point do not receive a zero. Zone residual demand is undefined there. The gross-based residual is kept as a separate series and is not appended to the zone series.

Published accounting status compares `GrossConsumptionMWh` with the sum of its non-null addends. The default source tolerance is 0.001 MWh. A closed identity means the published total matches that sum. It is not an independent meter reading. The 1e-6 tolerance is reserved for mathematical forecast coherence and is not applied as a source-data pass mark.

Suspicious physical values and suspicious loss observations are listed from the warehouse quality table. The original numbers are unchanged.

## Hierarchy eligibility

The supported renewable hierarchy has eleven nodes:

- Seven bottoms: two offshore classes, two onshore classes, three solar size classes.
- Three technology aggregates: offshore, onshore, solar.
- One renewable aggregate.

An hour enters the hierarchy only when all seven bottoms are non-null. The renewable aggregate is not total domestic generation. Hydro may still sit inside local power, unknown production is unclassified, and the two self-consumption columns are outside this tree. A total domestic generation hierarchy is not supported.
