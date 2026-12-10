"""DK1 Power Market Engine.

Phase 1B implements Energinet ingestion and the local warehouse.
Phase 2A is the ex-post research package.
Phase 2B adds the point-in-time price-history forecast engine.
Regional GFS acquisition is `dk1_power.weather_data`.
`dk1_power.physical_forecasting` reads that archive and the local settlement
warehouse. It does not download data and it does not reconcile a hierarchy.
The HTTP API and the dashboard are not part of this package.
"""

__version__ = "0.1.0"
