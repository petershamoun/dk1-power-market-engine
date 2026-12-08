# 3. Residual demand and price formation

The primary series is zone residual demand, in MWh per settlement hour:

```text
zone = grid consumption − offshore wind − onshore wind − solar size classes
grid consumption = GrossConsumptionMWh − SolarPowerSelfConMWh − LocalPowerSelfConMWh
```

Realised interconnector exchange is not subtracted. Grid consumption is defined only when gross consumption and both self-consumption columns are finite. A null is not replaced with zero. Negative solar self-consumption is kept. When commercial self-consumption is null, zone residual demand is undefined.

The gross-based residual is a different object:

```text
gross residual = GrossConsumptionMWh − offshore wind − onshore wind − solar size classes
```

Self-consumption and signed exchange remain inside published gross consumption. The series is stored so the period after the September 2026 break can still be described. It is not spliced onto the zone series.

The domestic series is a production residual:

```text
domestic = zone − signed exchange
```

Signed exchange is Norway, Sweden, Germany and Great Belt, plus the Netherlands and Great Britain only when those values are non-null. A null on Norway, Sweden, Germany or Great Belt makes the domestic residual undefined. When the published identity closes and the same null addends are omitted:

```text
domestic = central + local + commercial + hydro + unknown
```

Unknown production drops out of that equality in hours where it is null, because the published gross total also omits it. The result is ex-post output of those categories. It is not independent residual demand and it is not the Nord Pool stack. The code’s dispatchable proxy still requires unknown production, so that proxy is null wherever unknown production is null even if the omitted-null identity closes.

Conditional prices use fixed 500 MWh bins. The same edges are calculated for the pooled sample and, separately, for each local year in `03_zone_price_by_year.csv`. P10, P50 and P90 are reported only when a bin has at least 100 hours. Thinner bins keep their counts. Negative prices and prices at or above 150 EUR/MWh are frequencies inside the bin. The 150 EUR/MWh line is a descriptive benchmark, not a definition of scarcity. No monotonicity constraint is imposed. The relationship is an empirical association on the matched hours. It is not a causal supply curve, and the years are not pooled into one price relationship in the annual table.

Joint figures use hours that have both a defined zone residual and a complete hourly EUR price. Price-only hours remain in the price chapter.
