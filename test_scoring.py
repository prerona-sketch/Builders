
import unittest

from schemas import (
    OptimizationRequest,
    OptimizationResponse,
)

from scoring import score_schedule


def make_request():
    """Create a small festival independent of demo_data.py."""

    return OptimizationRequest.model_validate({
        "budget": 100,
        "budget_is_remaining": True,
        "venues": [
            {
                "id": "V1",
                "capacity": 200,
                "cost_per_slot": 10,
            }
        ],
        "events": [
            {
                "id": "E1",
                "name": "Technical Workshop",
                "attendance": 100,
                "priority": 4,
                "duration": 3,
                "min_staff": 1,
                "base_cost": 10,
            },
            {
                "id": "E2",
                "name": "Music Event",
                "attendance": 100,
                "priority": 1,
                "duration": 2,
                "min_staff": 1,
                "base_cost": 10,
            },
        ],
        "volunteers": [
            {
                "id": "W1",
                "available_slots": list(range(10)),
                "max_hours": 8,
            }
        ],
    })



def make_response(events, budget=100):
    """Create a valid optimization response."""

    total_spend = sum(event["cost"] for event in events)

    return OptimizationResponse.model_validate({
        "version": 1,
        "now": 0,
        "usable_budget": budget,
        "events": events,
        "total_spend": total_spend,
        "remaining_funds": budget - total_spend,
        "unassigned_volunteers": [],
        "change_log": [],
    })



class TestScoring(unittest.TestCase):

    def test_priority_weighted_completion(self):
        request = make_request()

        response = make_response([
            {
                "id": "E1",
                "status": "SCHEDULED",
                "slot": 1,
                "venue": "V1",
                "volunteers": ["W1"],
                "cost": 10,
            },
            {
                "id": "E2",
                "status": "CANCELLED",
                "slot": None,
                "venue": None,
                "volunteers": [],
                "cost": 0,
            },
        ], budget=1000)

        result = score_schedule(request, response)

        # Priority 1 is critical (weight 4), priority 4 is the lowest (weight 1):
        # E1 (priority 4) completed = 1 of total weight 5.
        self.assertEqual(
            result["category_scores"]["completion"],
            6.0
        )

    def test_overlapping_volunteer_assignments(self):
        request = make_request()

        response = make_response([
            {
                "id": "E1",
                "status": "SCHEDULED",
                "slot": 1,
                "venue": "V1",
                "volunteers": ["W1"],
                "cost": 10,
            },
            {
                "id": "E2",
                "status": "SCHEDULED",
                "slot": 3,
                "venue": "V1",
                "volunteers": ["W1"],
                "cost": 10,
            },
        ],budget=1000)

        result = score_schedule(request, response)

        # E1 occupies slots 1, 2, 3.
        # E2 occupies slots 3, 4.
        # W1 is double-booked at slot 3.
        self.assertLess(
            result["category_scores"]["consistency"],
            10
        )

    def test_dictionary_and_pydantic_inputs_match(self):
        request = make_request()

        response = make_response([
            {
                "id": "E1",
                "status": "SCHEDULED",
                "slot": 1,
                "venue": "V1",
                "volunteers": ["W1"],
                "cost": 10,
            },
            {
                "id": "E2",
                "status": "CANCELLED",
                "slot": None,
                "venue": None,
                "volunteers": [],
                "cost": 0,
            },
        ])

        model_result = score_schedule(request, response)

        dictionary_result = score_schedule(
            request.model_dump(),
            response.model_dump()
        )

        self.assertEqual(
            model_result["category_scores"],
            dictionary_result["category_scores"]
        )


    def test_reference_cost_uses_cheapest_feasible_venue(self):
        request = make_request()

        request.budget = 1000

        # Add a cheaper venue that can host both events.
        request.venues.append(
            {
                "id": "V2",
                "capacity": 200,
                "cost_per_slot": 5,
            }
        )

        response = make_response([
            {
                "id": "E1",
                "status": "SCHEDULED",
                "slot": 1,
                "venue": "V1",
                "volunteers": ["W1"],
                "cost": 640,
            },
            {
                "id": "E2",
                "status": "CANCELLED",
                "slot": None,
                "venue": None,
                "volunteers": [],
                "cost": 0,
            },
        ],budget=1000)

        from scoring import calculate_reference_cost

        reference, infeasible = calculate_reference_cost(
            request, response
        )

        # E1: base 10 + venue (5 * 3) + staffing (200 * 1 * 3)
        self.assertEqual(reference, 625)
        self.assertEqual(infeasible, [])

    def test_excess_staffing_reduces_budget_efficiency(self):
        request = make_request()
        request.budget = 2000

        # Add a second volunteer.
        request.volunteers.append({
            "id": "W2",
            "available_slots": list(range(10)),
            "max_hours": 8,
        })

        # Add a cheaper alternative venue.
        request.venues.append({
            "id": "V2",
            "capacity": 200,
            "cost_per_slot": 5,
        })

        response = make_response([
            {
                "id": "E1",
                "status": "SCHEDULED",
                "slot": 1,
                "venue": "V1",
                "volunteers": ["W1", "W2"],
                "cost": 1240,
            },
            {
                "id": "E2",
                "status": "CANCELLED",
                "slot": None,
                "venue": None,
                "volunteers": [],
                "cost": 0,
            },
        ], budget=2000)

        result = score_schedule(request, response)

        # Reference cost with minimum staffing = 625.
        # Actual cost with excess staffing = 1240.
        self.assertEqual(
            result["category_scores"]["budget_efficiency"],
            10.08
        )

    def test_infeasible_venue_gets_zero_budget_efficiency(self):
        request = make_request()
        request.budget = 1000

        # E1 requires capacity for 250 people,
        # but V1 can accommodate only 200.
        request.events[0].attendance = 250

        response = make_response([
            {
                "id": "E1",
                "status": "SCHEDULED",
                "slot": 1,
                "venue": "V1",
                "volunteers": ["W1"],
                "cost": 640,
            },
            {
                "id": "E2",
                "status": "CANCELLED",
                "slot": None,
                "venue": None,
                "volunteers": [],
                "cost": 0,
            },
        ], budget=1000)

        result = score_schedule(request, response)

        self.assertEqual(
            result["category_scores"]["budget_efficiency"],
            0.0
        )

        self.assertEqual(
            result["metrics"]["infeasible_reference_events"],
            ["E1"]
        )
    def test_cancelled_event_does_not_affect_budget_efficiency(self):
        request = make_request()
        request.budget = 1000

        response = make_response([
            {
                "id": "E1",
                "status": "SCHEDULED",
                "slot": 1,
                "venue": "V1",
                "volunteers": ["W1"],
                "cost": 640,
            },
            {
                "id": "E2",
                "status": "CANCELLED",
                "slot": None,
                "venue": None,
                "volunteers": [],
                "cost": 0,
            },
        ], budget=1000)

        result = score_schedule(request, response)

        # Cancelled event has zero cost under our schema.
        self.assertEqual(response.total_spend, 640)

        # Only delivered event cost is used for efficiency.
        self.assertEqual(
            result["metrics"]["actual_cost_for_efficiency"],
            640
        )

        self.assertEqual(
            result["category_scores"]["budget_efficiency"],
            20.0
        )
if __name__ == "__main__":
    unittest.main()
