"""Recall accessible host rooms via studio catchment and an independently verified entrance index."""
from collections import defaultdict
import hashlib

from . import feeds, operations, planning


REQUIRED = ("studios", "party", "step_free", "maximum_minutes", "arrival_hour", "quiet_required")
OPTIONAL = ("preferred_zone", "limit")
ROOM_FIELDS = ("id", "zone", "beds", "access", "routes", "quiet", "checkin_first", "checkin_last", "reported_at")
# A host directory may describe one physical entrance under several catalogue
# numbers.  Any of these fields names the shared door.
DOOR_FIELDS = ("door", "doorplate", "doorplate_id", "door_id", "door_key", "entrance_id",
               "house", "house_id", "house_number", "property_id")
ADDRESS_FIELDS = ("address", "street_address")
ROOM_OPTIONAL = (*DOOR_FIELDS, *ADDRESS_FIELDS)
ACCESS = ("verified", "unverified", "stairs")
MAX_AGE = 21 * 86400


def access(value):
    if value not in ACCESS:
        raise ValueError("access must be verified, unverified or stairs")
    return value


def _canonical(value, name, limit):
    raw = feeds.text(value, name, limit)
    return " ".join(raw.split()).casefold(), raw


def _key(canonical):
    # Explicit door identifiers are namespaced so that a catalogue number can
    # never collide with the identifier of an unrelated, door-less row.
    if feeds.TOKEN.fullmatch(canonical):
        return "door-" + canonical
    return "door-" + hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:24]


def _normalized_address(value):
    """Canonical postal address: whitespace, case and light punctuation removed."""
    raw = feeds.text(value, "address", 120)
    canonical = " ".join(raw.split()).casefold().rstrip(".,;")
    return canonical, raw


def door_key(row, identity):
    """Return the physical-door identifier and its human-readable label.

    ``door`` (and accepted synonyms) names the entrance shared by several
    catalogue rows.  When only a postal address is supplied, an identical
    address also identifies one property.  Rows without either field keep their
    own catalogue identifier, so existing sources keep their original identity.
    """
    for name in DOOR_FIELDS:
        if row.get(name) is not None:
            canonical, label = _canonical(row[name], name, 80)
            return _key(canonical), label
    for name in ADDRESS_FIELDS:
        if row.get(name) is not None:
            canonical, label = _normalized_address(row[name])
            return _key(canonical), label
    return identity, ""


def normalize(row):
    feeds.fields(row, ROOM_FIELDS, ROOM_OPTIONAL)
    routes = row["routes"]
    if not isinstance(routes, dict) or not 1 <= len(routes) <= 8:
        raise ValueError("Supply 1–8 studio walking time records")
    minutes = {feeds.token(studio, "studio").lower(): feeds.number(duration, "minutes", 1, 180)
               for studio, duration in routes.items()}
    if len(minutes) != len(routes):
        raise ValueError("The routing source repeats a normalized studio")
    first = feeds.number(row["checkin_first"], "checkin_first", 0, 23)
    last = feeds.number(row["checkin_last"], "checkin_last", 0, 23)
    if last < first:
        raise ValueError("Split overnight check-in into the next day's listing")
    identity = feeds.token(row["id"], "id")
    door, label = door_key(row, identity)
    address = next((name for name in ADDRESS_FIELDS if row.get(name) is not None), None)
    return {"id": identity, "zone": feeds.token(row["zone"], "zone").lower(),
            "beds": feeds.number(row["beds"], "beds", 1, 8), "access": access(row["access"]), "routes": minutes,
            "quiet": feeds.boolean(row["quiet"], "quiet"), "checkin_first": first, "checkin_last": last,
            "reported_at": feeds.timestamp(row["reported_at"], "reported_at"),
            "door": door, "door_label": label,
            "address": feeds.text(row[address], address, 120) if address else ""}


def fact(subject, state):
    feeds.fields(state, ("open", "beds", "access"))
    return {"open": feeds.boolean(state["open"], "open"), "beds": feeds.number(state["beds"], "beds", 0, 8),
            "access": access(state["access"])}


def query(data):
    preferred = data.get("preferred_zone")
    return {"studios": feeds.tags(data["studios"], "studios", 4), "party": feeds.number(data["party"], "party", 1, 8),
            "step_free": feeds.boolean(data["step_free"], "step_free"),
            "maximum_minutes": feeds.number(data["maximum_minutes"], "maximum_minutes", 3, 90),
            "arrival_hour": feeds.number(data["arrival_hour"], "arrival_hour", 0, 23),
            "quiet_required": feeds.boolean(data["quiet_required"], "quiet_required"),
            "preferred_zone": feeds.token(preferred, "preferred_zone").lower() if preferred is not None else None,
            "limit": feeds.number(data.get("limit", 5), "limit", 1, 12)}


def effective(row, state):
    if state is None or state.effective_at < row["reported_at"]:
        return row | {"open": True}
    return row | {"open": state.state["open"], "beds": min(row["beds"], state.state["beds"]),
                  "access": state.state["access"], "reported_at": state.effective_at}


def sources(row):
    return row.get("source_ids") or [row["id"]]


def merge(entries):
    """Collapse one physical door's rows without combining their favourable claims.

    Every attribute takes the least favourable published or confirmed value, so
    two directory numbers for one entrance can never be read as one room with
    the best beds, the easiest entrance and the widest opening hours.
    """
    identities = sorted(set().union(*(sources(row) for row in entries)))
    zones = {row["zone"] for row in entries}
    access_states = {row["access"] for row in entries}
    if access_states == {"verified"}:
        entrance = "verified"
    elif "stairs" in access_states:
        entrance = "stairs"
    else:
        entrance = "unverified"
    shared_studios = set.intersection(*(set(row["routes"]) for row in entries))
    addresses = sorted({row["address"] for row in entries if row.get("address")})
    return {"id": identities[0],
            "zone": zones.pop() if len(zones) == 1 else None,
            "beds": min(row["beds"] for row in entries), "access": entrance, "routes":
            {studio: max(row["routes"][studio] for row in entries) for studio in shared_studios},
            "quiet": all(row["quiet"] for row in entries),
            "checkin_first": max(row["checkin_first"] for row in entries),
            "checkin_last": min(row["checkin_last"] for row in entries),
            "reported_at": min(row["reported_at"] for row in entries),
            "open": all(row.get("open", True) for row in entries),
            "door": entries[0]["door"], "source_ids": identities,
            "addresses": addresses, "grouped": len(identities) > 1,
            "door_label": "; ".join(sorted({row["door_label"] for row in entries if row.get("door_label")}))}


def group(rows):
    """One conservative row per physical door, ordered by door identifier."""
    grouped = defaultdict(list)
    for row in rows:
        grouped[row["door"]].append(row)
    return sorted((merge(entries) for entries in grouped.values()), key=lambda row: row["door"])


def recall(rows, request):
    studio_index = defaultdict(set)
    verified = set()
    for row in group(rows):
        for studio, duration in row["routes"].items():
            if duration <= request["maximum_minutes"]:
                studio_index[studio].add(row["door"])
        if row["access"] == "verified":
            verified.add(row["door"])
    by_studio = set.intersection(*(studio_index[studio] for studio in request["studios"]))
    if request["step_free"]:
        chosen = by_studio.intersection(verified)
    else:
        chosen = by_studio
    return chosen, by_studio, verified


def eligibility(row, request, start, by_studio, verified, booked, end):
    if not row["open"] or row["beds"] < request["party"]:
        return "capacity_or_closed"
    if not 0 <= start - row["reported_at"] <= MAX_AGE:
        return "confirmation_expired"
    if row["door"] not in by_studio:
        return "outside_studio_catchment"
    if request["step_free"] and row["door"] not in verified:
        return "step_free_unconfirmed"
    if not row["checkin_first"] <= request["arrival_hour"] <= row["checkin_last"]:
        return "arrival_outside_host_hours"
    if request["quiet_required"] and not row["quiet"]:
        return "quiet_window_unavailable"
    if planning.conflicts([planning.claim(row["door"], start, end)], booked):
        return "host_room_committed"
    return None


def make_option(row, request, states, start, end):
    route_times = {key: row["routes"][key] for key in request["studios"]}
    worst = max(route_times.values())
    leftovers = row["beds"] - request["party"]
    score = 140 - worst * 3 - sum(route_times.values()) // len(route_times) - leftovers * 2
    score += 12 * (row["zone"] == request["preferred_zone"]) + 4 * row["quiet"]
    payload = {"route_minutes": route_times, "longest_walk": worst, "unused_beds": leftovers,
               "zone": row["zone"], "arrival_hour": request["arrival_hour"], "entrance": row["access"]}
    if row["grouped"] or row["door"] != row["id"]:
        payload |= {"door": row["door"], "door_label": row["door_label"],
                    "source_ids": row["source_ids"], "addresses": row["addresses"]}
    # The claim belongs to the physical door, so several catalogue numbers for
    # one entrance cannot be booked as separate rooms.
    return planning.option(row["id"], score, [planning.claim(row["door"], start, end)], payload,
                           operations.referenced(states, row["source_ids"]))


def propose(rows, request, states, start, end, booked):
    current = group([effective(row, states.get(row["id"])) for row in rows])
    hits, by_studio, verified = recall(current, request)
    options, omissions = [], {}
    for row in current:
        reason = eligibility(row, request, start, by_studio, verified, booked, end)
        if reason:
            omissions[row["id"]] = reason
        elif row["door"] in hits:
            options.append(make_option(row, request, states, start, end))
    options.sort(key=lambda item: (-item["score"], item["evidence"]["longest_walk"], item["id"]))
    return options[:request["limit"]], omissions


def catchment(db, data):
    feeds.fields(data, ("studio", "maximum_minutes", "start_at"))
    studio = feeds.token(data["studio"], "studio").lower()
    distance = feeds.number(data["maximum_minutes"], "maximum_minutes", 3, 90)
    start = feeds.timestamp(data["start_at"], "start_at")
    active = feeds.active(db)
    by_zone = defaultdict(lambda: {"verified": 0, "unverified": 0, "stairs": 0})
    for row in group(feeds.rows(db, active["feed"])):
        duration = row["routes"].get(studio)
        if row["zone"] is not None and duration is not None and duration <= distance and 0 <= start - row["reported_at"] <= MAX_AGE:
            by_zone[row["zone"]][row["access"]] += 1
    return active | {"studio": studio, "published_catchment_by_zone": dict(by_zone)}


ACTIONS = {"inspect-studio-catchment": catchment}


def door_inventory(db, data):
    """List one entry per physical door so operators can see merged catalogue numbers."""
    feeds.fields(data, ("known_at", "start_at"))
    known = feeds.timestamp(data["known_at"], "known_at")
    start = feeds.timestamp(data["start_at"], "start_at")
    active = feeds.active(db)
    states = operations.snapshot(db, known, start)
    doors = []
    for row in group([effective(item, states.get(item["id"])) for item in feeds.rows(db, active["feed"])]):
        doors.append({"candidate": row["id"], "door": row["door"], "door_label": row["door_label"],
                      "source_ids": row["source_ids"],
                      "addresses": row["addresses"], "grouped": row["grouped"], "zone": row["zone"],
                      "beds": row["beds"], "access": row["access"], "routes": row["routes"],
                      "quiet": row["quiet"], "checkin_first": row["checkin_first"],
                      "checkin_last": row["checkin_last"], "open": row["open"]})
    return active | {"known_at": known, "start_at": start, "doors": doors}


ACTIONS["inspect-host-doors"] = door_inventory


def entrance_inventory(db, data):
    feeds.fields(data, ("known_at", "start_at"))
    known = feeds.timestamp(data["known_at"], "known_at")
    start = feeds.timestamp(data["start_at"], "start_at")
    active = feeds.active(db)
    states = operations.snapshot(db, known, start)
    published = {row["door"]: row for row in group(feeds.rows(db, active["feed"]))}
    live_rows = [effective(row, states.get(row["id"])) for row in feeds.rows(db, active["feed"])]
    changes = []
    for live in group(live_rows):
        before = published[live["door"]]
        if (before["access"], before["beds"]) != (live["access"], live["beds"]):
            events = [states[source].number for source in live["source_ids"] if source in states]
            changes.append({"host": live["id"], "source_ids": live["source_ids"],
                            "published": before["access"], "current": live["access"],
                            "published_beds": before["beds"], "beds": live["beds"], "open": live["open"],
                            "event": max(events) if events else None})
    return active | {"changed_hosts": changes}


ACTIONS["inspect-entrance-changes"] = entrance_inventory
