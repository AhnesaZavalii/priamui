from dataclasses import dataclass
from datetime import datetime

from services.airport_service import Airport


@dataclass(frozen=True)
class Station:
    code: str | None
    name: str | None
    city: str | None
    latitude: float | None
    longitude: float | None
    timezone: str | None


@dataclass(frozen=True)
class Segment:
    origin: Airport | Station
    destination: Airport | Station
    departure: datetime
    arrival: datetime
    duration: int
    operator: str | None
    logo: str | None
    service_number: str | None
    travel_class: str | None
    mode: str = "flight"

    @property
    def airline(self):
        return self.operator

    @property
    def flight_number(self):
        return self.service_number
