"""Router: classify one message as it_kb | general | restricted. Tie-break rule: unsure general -> it_kb."""
from ..schemas import RouteDecision
from .common import ask

GENERAL_MIN_CONFIDENCE = 0.6


def route_message(query: str, config) -> RouteDecision:
    d = ask("route", "router", {"message": query}, RouteDecision, config)
    if d is None:  # classifier failed: never drop a possible IT question
        return RouteDecision(route="it_kb", confidence=0.0)
    if d.route == "general" and d.confidence < GENERAL_MIN_CONFIDENCE:
        return RouteDecision(route="it_kb", confidence=d.confidence)
    return d
