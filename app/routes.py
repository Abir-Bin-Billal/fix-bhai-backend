"""Driving directions, from the free OSRM demo server.

It is meant for light use. For heavy traffic, run your own OSRM (same API) and change URL.
Only the two points are sent, nothing about who is travelling.
"""

import httpx

URL = "https://router.project-osrm.org/route/v1/driving"


class Unavailable(Exception):
    pass


def turn(maneuver: dict) -> str:
    """One of: straight, left, right, uturn, arrive."""
    if maneuver["type"] == "arrive":
        return "arrive"
    if maneuver["type"] == "depart":
        return "straight"
    way = maneuver.get("modifier", "straight")
    return next((w for w in ("uturn", "left", "right") if w in way), "straight")


def between(a_lat: float, a_lng: float, b_lat: float, b_lng: float) -> dict:
    """The line to draw as [lat, lng] pairs, and the turns. Each turn's `at` is its place in that line."""
    try:
        r = httpx.get(f"{URL}/{a_lng:.5f},{a_lat:.5f};{b_lng:.5f},{b_lat:.5f}",
                      params={"steps": "true", "geometries": "geojson", "overview": "false"},
                      headers={"User-Agent": "FixBhaiApp/0.1"}, timeout=8)
        r.raise_for_status()
        route = r.json()["routes"][0]
        points: list[list[float]] = []
        steps = []
        for step in route["legs"][0]["steps"]:
            line = [[lat, lng] for lng, lat in step["geometry"]["coordinates"]]
            if points and line and points[-1] == line[0]:
                line = line[1:]
                at = len(points) - 1
            else:
                at = len(points)
            points += line
            steps.append({"at": min(at, max(len(points) - 1, 0)), "turn": turn(step["maneuver"]), "road": step.get("name", "")})
        return {"points": points, "steps": steps, "distance_m": round(route["distance"]), "duration_s": round(route["duration"])}
    except (httpx.HTTPError, ValueError, KeyError, IndexError) as e:
        raise Unavailable from e
