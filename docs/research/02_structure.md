# 2. Structural transformation

Annual energy is the sum of observed MWh in a Danish local year. The year is complete only when every expected UTC hour is present and the column has no null. A partial year is labelled and is not annualised. Years with no stored hours remain in the coverage table between the first and last observed year so the gap is visible.

Year-to-date comparisons use one Danish local month and day: the latest local day on which every expected UTC delivery hour is present. A final day that contains only some of its hours is not the cutoff. A spring day expects 23 hours and an autumn day expects 25. Each earlier year is cut on that same month and day. February 29 is included only in a leap year. `missing_hours`, `coverage` and `complete_window` record gaps inside the window. The sums are observed energy, not a scaled annual rate.

Rolling twelve-month energy is the sum of observed hours inside the calendar window. `complete_window` is true only when the window has every expected hour and no null in the column. Incomplete windows are not grossed up.

Offshore wind, onshore wind and solar are separate. Central, local and commercial generation stay separate from self-consumption. Annual composition uses each technology's share of total energy: its MWh divided by the sum of the six categories on hours where all six are observed and that sum is positive. The mean of the hourly shares is stored separately as `mean_hourly_share`. Hydro, unknown production and self-consumption are outside that denominator. Neither statistic is installed capacity or total domestic generation.

The strict renewable share remains undefined when any denominator component, including unknown production, is null.

Clock-hour and month profiles are means of observed hours. A missing hour is omitted from the mean. It is not inserted as zero. The diurnal figure draws one line per sample role, so development, validation and examined profiles are not joined. The clock axis is the hour of day.
