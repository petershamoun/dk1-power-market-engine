# 7. Forecastability and hierarchy

Autocorrelations are Pearson correlations at exact UTC lags of 1, 2, 24, 48 and 168 hours. A missing hour does not form a pair. No p-value is reported. Each coefficient is stored with its sample role, so the development, validation and examined blocks stay separate. The persistence figure draws one group of bars for each sample role. A missing coefficient is a gap. Ramp rates are the one-hour changes on those exact pairs. The same lags are calculated after subtracting the observed mean of local month and local hour. That subtraction removes a descriptive calendar pattern. It is not a seasonal model.

These correlations describe ex-post settlement. They are not the information available at 11:00 Europe/Copenhagen on the day before delivery. Settlement is published with a delay, and this warehouse has no point-in-time vintage. `ForecastDayAhead` remains ineligible at that origin. No forecast vintage is manufactured, and no forecasting model is fit.

The renewable hierarchy confirmed for later reconciliation is the eleven-node tree in chapter 1. A forecast on that tree would be checked with `sum(bottom) = top` within 1e-6. That tolerance is mathematical. It is separate from the 0.001 MWh source-accounting tolerance. The tree is not total domestic generation.

A later day-ahead benchmark that this warehouse can support is a price-history and calendar benchmark: DK1 prices for delivery before the forecast origin, and calendar features of the delivery timestamp. Realised delivery-day generation, consumption and interconnector flows are not eligible predictors.
