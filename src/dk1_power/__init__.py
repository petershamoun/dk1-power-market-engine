"""DK1 Power Market Engine.

Phase 1B implements Energinet ingestion and the local warehouse.
Phase 2A is the ex-post research package.
Phase 2B adds the point-in-time price-history forecast engine.
Regional GFS acquisition is `dk1_power.weather_data` and is not a generation model.
The HTTP API and the dashboard are not part of this package.
"""

__version__ = "0.1.0"
