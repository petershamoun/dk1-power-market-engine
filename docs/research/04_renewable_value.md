# 4. Renewable market value

Capture statistics are calculated separately for offshore wind, onshore wind and the solar size classes.

```text
capture price = sum(P_t × G_j,t) / sum(G_j,t)
reference price = mean(P_t)
capture rate = capture price / reference price
capture spread = capture price − reference price
```

`P_t` and `G_j,t` are taken on the same eligible timestamps. An hour is eligible when the price is finite and generation is finite and at least zero. A genuine zero stays in the set: it does not change the weighted sums and it does enter the reference mean. Negative generation is excluded from both the capture price and the reference price, and the excluded MWh are reported. It is not clipped to zero. Null prices and null generation are excluded and counted.

The capture price is not computed when the generation denominator is zero or not finite. The capture rate is withheld when the reference price is at or below 1 EUR/MWh, including when it is negative. The capture spread is still reported in that case.

Generation during negative prices is the sum of eligible generation in hours with a negative price, and its share of eligible generation.

From 1 October 2025 the hourly EUR price is the arithmetic mean of quarter-hour prices. Hourly generation multiplied by that price is an hourly market-value proxy. It is not quarter-hour revenue.

Annual, monthly, clock-hour and sample-wide tables are written. A change in the capture spread beside a change in generation is descriptive. It is not a causal cannibalisation estimate.
