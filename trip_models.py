from dataclasses import dataclass


@dataclass(frozen=True)
class TravelPace:
    code: str
    label: str
    description: str
    minimum: int
    maximum: int
    icon: str


DEFAULT_TRAVEL_PACE = "balanced"
TRAVEL_PACES = {
    "relaxed": TravelPace("relaxed", "Спокійний", "Без поспіху, більше прогулянок та відпочинку.", 2, 3, "coffee"),
    "balanced": TravelPace("balanced", "Збалансований", "Встигнути побачити головне й насолодитися моментом.",
                           3, 5, "footprints"),
    "active": TravelPace("active", "Насичений", "Хочеться побачити якомога більше!", 5, 7, "zap"),
}
