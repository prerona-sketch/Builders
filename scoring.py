
"""
scoring.py
Transparent five-category evaluation for Festival Crisis Manager.
"""

WEIGHTS = {
    "completion": 30,
    "budget_efficiency": 20,
    "resource_allocation": 20,
    "adaptation": 20,
    "consistency": 10,
}


def priority_weight(priority):
    """Priority 1 is the most critical (same convention as solver.py and fallback.py): weight = 5 - priority."""
    return 5 - priority


def _get(obj, key, default=None):
    """Read a field from either a Pydantic model or dictionary."""
    if isinstance(obj, dict):
        return obj.get(key, default)
    return getattr(obj, key, default)


def _event_signature(event):
    """Fields used to detect an actual schedule change."""
    return (
        _get(event, "status"),
        _get(event, "slot"),
        _get(event, "venue"),
        tuple(sorted(_get(event, "volunteers", []))),
        round(_get(event, "cost", 0), 2),
    )


def calculate_reference_cost(request, response):
    """
    Calculate the minimum reasonable cost for the events
    actually scheduled or completed.

    Uses minimum required staffing and the cheapest feasible
    venue at each event's assigned time.

    Returns:
        reference_cost
        infeasible_events
    """

    events = {
        _get(e, "id"): e
        for e in _get(request, "events", [])
    }

    venues = _get(request, "venues", [])
    output_events = _get(response, "events", [])

    update = _get(request, "update")
    closed_by_update = set()
    update_time = None

    if update and _get(update, "type") == "venue_close":
        closed_by_update = set(_get(update, "venues", []) or [])
        update_time = _get(update, "at_slot")

    active = [
        e for e in output_events
        if _get(e, "status") in ("SCHEDULED", "COMPLETED")
    ]

    reference_cost = 0
    infeasible_events = []

    for event in active:
        event_id = _get(event, "id")
        source = events.get(event_id)

        if source is None:
            infeasible_events.append(event_id)
            continue

        start = _get(event, "slot")

        if start is None:
            infeasible_events.append(event_id)
            continue

        duration = _get(source, "duration", 1)
        end = start + duration
        attendance = _get(source, "attendance", 0)

        required_facilities = set(
            _get(source, "required_facilities", []) or []
        )

        roles = _get(source, "roles", {}) or {}

        minimum_staff = max(
            _get(source, "min_staff", 0),
            sum(roles.values())
        )

        feasible_rents = []

        for venue in venues:
            venue_id = _get(venue, "id")

            if _get(venue, "capacity", 0) < attendance:
                continue

            venue_facilities = set(
                _get(venue, "facilities", []) or []
            )

            if not required_facilities <= venue_facilities:
                continue

            closed_slots = set(
                _get(venue, "closed_slots", []) or []
            )

            if any(t in closed_slots for t in range(start, end)):
                continue

            if (
                venue_id in closed_by_update
                and update_time is not None
                and start > update_time
            ):
                continue

            # A venue cannot host two overlapping events.
            conflict = False

            for other in active:
                if _get(other, "id") == event_id:
                    continue

                if _get(other, "venue") != venue_id:
                    continue

                other_source = events.get(_get(other, "id"))

                if other_source is None:
                    continue

                other_start = _get(other, "slot")

                if other_start is None:
                    continue

                other_end = (
                    other_start
                    + _get(other_source, "duration", 1)
                )

                if start < other_end and other_start < end:
                    conflict = True
                    break

            if not conflict:
                feasible_rents.append(
                    _get(venue, "cost_per_slot", 0)
                )

        if not feasible_rents:
            infeasible_events.append(event_id)
            continue

        cheapest_rent = min(feasible_rents)

        event_reference_cost = (
            _get(source, "base_cost", 0)
            + cheapest_rent * duration
            + 200 * minimum_staff * duration
        )

        reference_cost += event_reference_cost

    return round(reference_cost, 2), infeasible_events

def score_schedule(
    request,
    response,
    previous=None,
    validation_errors=0,
):
    """Evaluate one festival schedule."""

    input_events = _get(request, "events", [])
    output_events = _get(response, "events", [])
    volunteers = _get(request, "volunteers", [])

    input_by_id = {
        _get(e, "id"): e for e in input_events
    }

    output_by_id = {
        _get(e, "id"): e for e in output_events
    }

    # --------------------------------------------------
    # 1. COMPLETION SCORE (30)
    # --------------------------------------------------

    total_events = len(input_events)

    completed_events = [
        e for e in output_events
        if _get(e, "status") in ("SCHEDULED", "COMPLETED")
    ]

    raw_completed = len(completed_events)

    total_priority = sum(
        priority_weight(_get(e, "priority", 4))
        for e in input_events
    )

    completed_priority = sum(
        priority_weight(_get(input_by_id[_get(e, "id")], "priority", 4))
        for e in completed_events
        if _get(e, "id") in input_by_id
    )

    priority_ratio = (
        completed_priority / total_priority
        if total_priority else 0
    )

    completion_score = round(30 * priority_ratio, 2)


    # --------------------------------------------------
    # 2. BUDGET EFFICIENCY SCORE (20)
    # --------------------------------------------------

    budget = _get(response, "usable_budget")

    if budget is None:
        budget = _get(request, "budget", 0)

    spend = _get(response, "total_spend", 0)

    # Compare costs for the same delivered events.
    actual_cost = sum(
        _get(event, "cost", 0)
        for event in completed_events
    )

    reference_cost, infeasible_events = calculate_reference_cost(
        request, response
    )

    if infeasible_events:
        budget_score = 0.0

    elif budget <= 0 or spend > budget:
        budget_score = 0.0

    elif actual_cost <= 0:
        budget_score = 20.0 if reference_cost <= 0 else 0.0

    else:
        budget_ratio = min(
            1.0,
            reference_cost / actual_cost
        )

        budget_score = round(
            20 * budget_ratio,
            2
        )


    # --------------------------------------------------
    # 3. RESOURCE ALLOCATION SCORE (20)
    # --------------------------------------------------

    staffing_required = 0
    staffing_assigned = 0

    for event in completed_events:
        event_id = _get(event, "id")
        source = input_by_id.get(event_id)

        if source is None:
            continue

        roles = _get(source, "roles", {})

        required = max(
            _get(source, "min_staff", 0),
            sum(roles.values())
        )

        assigned = len(_get(event, "volunteers", []))

        staffing_required += required
        staffing_assigned += min(required, assigned)

    staffing_ratio = (
        staffing_assigned / staffing_required
        if staffing_required else 1.0
    )

    workload = {
        _get(v, "id"): 0
        for v in volunteers
    }

    for event in completed_events:
        event_id = _get(event, "id")
        source = input_by_id.get(event_id)

        if source is None:
            continue

        duration = _get(source, "duration", 0)

        for volunteer_id in _get(event, "volunteers", []):
            if volunteer_id in workload:
                workload[volunteer_id] += duration

    hours = list(workload.values())

    if hours and max(hours) > 0:
        average = sum(hours) / len(hours)
        balance_ratio = average / max(hours)
    else:
        balance_ratio = 1.0

    resource_score = round(
        20 * (
            0.70 * staffing_ratio
            + 0.30 * balance_ratio
        ),
        2
    )

    # --------------------------------------------------
    # 4. ADAPTATION SCORE (20)
    # Existing formula retained temporarily.
    # --------------------------------------------------

    change_log = _get(response, "change_log", [])

    if previous is None:
        adaptation_score = 20.0
        changed_events = []
        missing_log_events = []
        extra_log_events = []

    else:
        previous_events = {
            _get(e, "id"): e
            for e in _get(previous, "events", [])
        }

        changed_events = []

        for event_id, event in output_by_id.items():
            old = previous_events.get(event_id)

            if (
                old is None
                or _event_signature(old) != _event_signature(event)
            ):
                changed_events.append(event_id)

        logged_events = [
            _get(item, "event")
            for item in change_log
        ]

        logged_set = set(logged_events)
        changed_set = set(changed_events)

        missing_log_events = sorted(
            changed_set - logged_set
        )

        extra_log_events = sorted(
            logged_set - changed_set
        )

        if changed_set:
            precision = (
                len(changed_set & logged_set) / len(logged_set)
                if logged_set else 0
            )

            recall = (
                len(changed_set & logged_set) / len(changed_set)
            )

            f1 = (
                2 * precision * recall / (precision + recall)
                if precision + recall else 0
            )
        else:
            f1 = 1.0 if not logged_set else 0.0

        reason_quality = (
            sum(
                bool(str(_get(item, "reason", "") or "").strip())
                for item in change_log
            ) / len(change_log)
            if change_log else 1.0
        )

        adaptation_score = round(
            20 * (0.80 * f1 + 0.20 * reason_quality),
            2
        )

    # --------------------------------------------------
    # 5. CONSISTENCY SCORE (10)
    # --------------------------------------------------

    consistency_penalty = min(
        10,
        max(0, validation_errors) * 2
    )

    # Detect actual overlapping volunteer assignments.
    # Event intervals use [start, start + duration).

    assignments = {}

    for event in completed_events:
        event_id = _get(event, "id")
        source = input_by_id.get(event_id)

        if source is None:
            continue

        start = _get(event, "slot")

        if start is None:
            continue

        duration = _get(source, "duration", 0)
        end = start + duration

        for volunteer_id in _get(event, "volunteers", []):
            assignments.setdefault(volunteer_id, []).append(
                (start, end, event_id)
            )

    for volunteer_id, intervals in assignments.items():
        intervals.sort(key=lambda item: item[0])

        for i in range(len(intervals)):
            start1, end1, event1 = intervals[i]

            for j in range(i + 1, len(intervals)):
                start2, end2, event2 = intervals[j]

                if start2 >= end1:
                    break

                if start1 < end2 and start2 < end1:
                    consistency_penalty += 2

    # Check spend reconciliation.
    calculated_spend = sum(
        _get(e, "cost", 0)
        for e in output_events
    )

    if abs(calculated_spend - spend) > 0.01:
        consistency_penalty += 5

    consistency_score = round(
        max(0, 10 - consistency_penalty),
        2
    )

    # --------------------------------------------------
    # FINAL SCORE
    # --------------------------------------------------

    category_scores = {
        "completion": completion_score,
        "budget_efficiency": budget_score,
        "resource_allocation": resource_score,
        "adaptation": adaptation_score,
        "consistency": consistency_score,
    }

    total_score = round(sum(category_scores.values()), 2)

    return {
        "total_score": total_score,
        "maximum_score": 100,
        "category_scores": category_scores,
        "weights": WEIGHTS,
        "metrics": {
            "raw_completed_events": raw_completed,
            "total_events": total_events,
            "priority_weighted_completion": round(
                priority_ratio * 100, 2
            ),
            "total_spend": spend,
            "usable_budget": budget,
            "reference_cost": reference_cost,
            "actual_cost_for_efficiency": actual_cost,
            "budget_efficiency_ratio": (
                round(reference_cost / actual_cost, 4)
                if actual_cost > 0 else 0
            ),
            "infeasible_reference_events": infeasible_events,
            "staffing_coverage_percent": round(
                staffing_ratio * 100, 2
            ),
            "workload_balance_percent": round(
                balance_ratio * 100, 2
            ),
            "changed_events": changed_events,
            "missing_change_log_events": missing_log_events,
            "extra_change_log_events": extra_log_events,
            "validation_errors": validation_errors,
        },
    }
