# 6. Prices and extreme regimes

The price sample is every complete hourly EUR price from local 1 January 2020 through the latest derived hour, including 2025 and 2026. It is not an inner join to settlement. Hours before 2020 stay out. An incomplete derived hour stays null and is not interpolated.

The tables report the mean, median, standard deviation and empirical quantiles by year and month, the shares of negative, exact-zero and high prices, and the same statistics by clock hour and weekday. The high-price threshold remains 150 EUR/MWh. It is a descriptive benchmark, not a definition of physical scarcity.

A negative-price episode continues only when the next UTC timestamp is exactly one delivery interval later. A missing hour, a null, a zero or a positive price ends the episode. The same rule is applied to native quarter-hour prices with a 15-minute step.

The price-duration curve sorts observed prices. Its horizontal axis is the share of observed intervals. A gap is not drawn as a price.

Native quarter-hour prices are kept. Within each UTC hour the chapter records the minimum, maximum and range when minutes 00, 15, 30 and 45 are each present once. The hourly mean is the arithmetic mean of those four prices. It is a time average, not a volume-weighted price, and it is not the within-hour extreme. Differences between the quarter-hour record and earlier hourly years are descriptive. They are not an estimate of the effect of the resolution reform.
