"""
Tests for the restocking endpoints (shortages and restocking orders).
"""
from datetime import datetime, timedelta
from decimal import Decimal

import pytest


def shortages_by_sku(client):
    """Current shortage rows keyed by SKU."""
    response = client.get("/api/restocking/shortages")
    assert response.status_code == 200
    return {row["sku"]: row for row in response.json()}


def place_order(client, items, budget=1_000_000):
    """Submit a restocking order and return the raw response."""
    return client.post("/api/restocking-orders", json={"budget": budget, "items": items})


class TestRestockingData:
    """Consistency of the data the restocking flow relies on."""

    def test_every_forecast_has_valid_cost_and_lead_time(self, client):
        """Every demand SKU needs a positive unit_cost and lead_time_days."""
        forecasts = client.get("/api/demand").json()
        assert len(forecasts) > 0
        for forecast in forecasts:
            assert forecast["unit_cost"] > 0, forecast["item_sku"]
            assert forecast["lead_time_days"] > 0, forecast["item_sku"]

    def test_inventory_cost_matches_forecast_cost(self, client):
        """Inventory unit_cost must equal the authoritative forecast unit_cost."""
        forecasts = {f["item_sku"]: f for f in client.get("/api/demand").json()}
        inventory = client.get("/api/inventory").json()
        inventory_skus = set()
        for item in inventory:
            if item["sku"] in forecasts:
                inventory_skus.add(item["sku"])
                assert abs(item["unit_cost"] - forecasts[item["sku"]]["unit_cost"]) < 0.01, item["sku"]
        assert inventory_skus == set(forecasts), "every forecast SKU needs an inventory record"


class TestRestockingShortages:
    """GET /api/restocking/shortages"""

    def test_shortage_structure(self, client):
        """Each row has the documented fields and a non-negative shortage."""
        response = client.get("/api/restocking/shortages")
        assert response.status_code == 200
        rows = response.json()
        assert len(rows) == len(client.get("/api/demand").json())
        for row in rows:
            for field in ["sku", "name", "unit_cost", "lead_time_days",
                          "forecasted_demand", "on_hand", "outstanding", "shortage"]:
                assert field in row
            assert row["shortage"] >= 0

    def test_shortage_formula(self, client):
        """shortage = forecast - on hand (all warehouses) - outstanding, floored at 0."""
        inventory = client.get("/api/inventory").json()
        for row in shortages_by_sku(client).values():
            on_hand = sum(i["quantity_on_hand"] for i in inventory if i["sku"] == row["sku"])
            assert row["on_hand"] == on_hand
            assert row["shortage"] == max(row["forecasted_demand"] - on_hand - row["outstanding"], 0)

    def test_mix_of_short_and_covered_skus(self, client):
        """Realistic stock: some SKUs are short, some are fully covered."""
        shortages = [r["shortage"] for r in shortages_by_sku(client).values()]
        assert any(s > 0 for s in shortages)
        assert any(s == 0 for s in shortages)

    def test_outstanding_orders_reduce_shortage(self, client):
        """A submitted order raises outstanding and lowers the remaining shortage."""
        before = shortages_by_sku(client)["VLV-506"]
        assert before["shortage"] >= 5

        assert place_order(client, [{"sku": "VLV-506", "quantity": 5}]).status_code == 201

        after = shortages_by_sku(client)["VLV-506"]
        assert after["outstanding"] == before["outstanding"] + 5
        assert after["shortage"] == before["shortage"] - 5


class TestRestockingOrders:
    """POST and GET /api/restocking-orders"""

    def test_list_empty(self, client):
        """No orders yet."""
        response = client.get("/api/restocking-orders")
        assert response.status_code == 200
        assert response.json() == []

    def test_create_order_structure(self, client):
        """A valid order returns 201 with the full structure."""
        response = place_order(client, [{"sku": "GSK-203", "quantity": 10}], budget=500)
        assert response.status_code == 201
        order = response.json()
        for field in ["id", "order_number", "items", "total_cost", "budget",
                      "lead_time_days", "order_date", "expected_delivery", "status"]:
            assert field in order
        assert order["status"] == "Submitted"
        assert order["order_number"].startswith("RST-")
        assert order["budget"] == 500

    def test_totals_are_cent_exact(self, client):
        """64.90 * 3 is 194.70000000000002 in float math; the server must return 194.70."""
        order = place_order(client, [{"sku": "VLV-506", "quantity": 3}]).json()
        assert Decimal(str(order["items"][0]["line_total"])) == Decimal("194.70")
        assert Decimal(str(order["total_cost"])) == Decimal("194.70")

    def test_prices_come_from_demand_forecasts(self, client):
        """Line prices equal demand_forecasts.unit_cost, and client prices are ignored."""
        forecast = next(f for f in client.get("/api/demand").json() if f["item_sku"] == "GSK-203")
        response = client.post("/api/restocking-orders", json={
            "budget": 1000,
            "items": [{"sku": "GSK-203", "quantity": 2, "unit_cost": 0.01}],
        })
        assert response.status_code == 201
        line = response.json()["items"][0]
        assert line["unit_cost"] == forecast["unit_cost"]
        assert abs(line["line_total"] - forecast["unit_cost"] * 2) < 0.001

    def test_lead_time_is_longest_item(self, client):
        """Order lead time is the max item lead time; delivery date follows from it."""
        forecasts = {f["item_sku"]: f for f in client.get("/api/demand").json()}
        order = place_order(client, [
            {"sku": "FLT-405", "quantity": 1},
            {"sku": "WDG-001", "quantity": 1},
        ]).json()
        expected = max(forecasts["FLT-405"]["lead_time_days"], forecasts["WDG-001"]["lead_time_days"])
        assert order["lead_time_days"] == expected
        assert datetime.fromisoformat(order["expected_delivery"]) == \
            datetime.fromisoformat(order["order_date"]) + timedelta(days=expected)

    def test_orders_listed_newest_first(self, client):
        """Created orders appear in GET, newest first."""
        first = place_order(client, [{"sku": "VLV-506", "quantity": 1}]).json()
        second = place_order(client, [{"sku": "SNR-420", "quantity": 1}]).json()
        listed = client.get("/api/restocking-orders").json()
        assert [o["id"] for o in listed] == [second["id"], first["id"]]

    @pytest.mark.parametrize("payload", [
        {"budget": 0, "items": [{"sku": "VLV-506", "quantity": 1}]},
        {"budget": -5, "items": [{"sku": "VLV-506", "quantity": 1}]},
        {"budget": 100, "items": [{"sku": "VLV-506", "quantity": 0}]},
        {"budget": 100, "items": [{"sku": "VLV-506", "quantity": -2}]},
        {"items": [{"sku": "VLV-506", "quantity": 1}]},
        {"budget": 100},
    ])
    def test_schema_validation_returns_422(self, client, payload):
        """Non-positive budget or quantity and missing fields are rejected by validation."""
        assert client.post("/api/restocking-orders", json=payload).status_code == 422
        assert client.get("/api/restocking-orders").json() == []

    def test_empty_items_returns_400(self, client):
        """An order without items is rejected."""
        assert place_order(client, []).status_code == 400

    def test_duplicate_sku_returns_400(self, client):
        """The same SKU twice is rejected."""
        response = place_order(client, [
            {"sku": "VLV-506", "quantity": 1},
            {"sku": "VLV-506", "quantity": 1},
        ])
        assert response.status_code == 400

    def test_unknown_sku_returns_400(self, client):
        """SKUs that are not in the demand forecast are rejected."""
        assert place_order(client, [{"sku": "NOPE-000", "quantity": 1}]).status_code == 400

    def test_over_budget_returns_400_and_creates_nothing(self, client):
        """Total above the budget is rejected and no order is stored."""
        response = place_order(client, [{"sku": "VLV-506", "quantity": 3}], budget=194.69)
        assert response.status_code == 400
        assert client.get("/api/restocking-orders").json() == []

    def test_exact_budget_is_allowed(self, client):
        """A total equal to the budget is accepted."""
        assert place_order(client, [{"sku": "VLV-506", "quantity": 3}], budget=194.70).status_code == 201

    def test_invalid_catalog_data_returns_400(self, client):
        """A SKU with a non-positive price in the catalog cannot be ordered."""
        import main
        forecast = next(f for f in main.demand_forecasts if f["item_sku"] == "VLV-506")
        original = forecast["unit_cost"]
        forecast["unit_cost"] = 0
        try:
            assert place_order(client, [{"sku": "VLV-506", "quantity": 1}]).status_code == 400
        finally:
            forecast["unit_cost"] = original

    def test_quantity_over_shortage_returns_409(self, client):
        """Requesting more than the remaining shortage is a conflict and creates nothing."""
        shortage = shortages_by_sku(client)["VLV-506"]["shortage"]
        response = place_order(client, [{"sku": "VLV-506", "quantity": shortage + 1}])
        assert response.status_code == 409
        assert "VLV-506" in response.json()["detail"]
        assert client.get("/api/restocking-orders").json() == []

    def test_covered_sku_returns_409(self, client):
        """A SKU with no shortage cannot be ordered at all."""
        assert shortages_by_sku(client)["BRG-102"]["shortage"] == 0
        assert place_order(client, [{"sku": "BRG-102", "quantity": 1}]).status_code == 409

    def test_exact_shortage_is_allowed_then_second_order_conflicts(self, client):
        """Ordering the full shortage works; outstanding quantity then blocks a duplicate order."""
        shortage = shortages_by_sku(client)["SNR-420"]["shortage"]
        assert shortage > 0
        assert place_order(client, [{"sku": "SNR-420", "quantity": shortage}]).status_code == 201

        assert shortages_by_sku(client)["SNR-420"]["shortage"] == 0
        assert place_order(client, [{"sku": "SNR-420", "quantity": 1}]).status_code == 409
        assert len(client.get("/api/restocking-orders").json()) == 1

    def test_conflict_in_one_line_creates_no_order(self, client):
        """If one line conflicts, the whole order is rejected."""
        shortage = shortages_by_sku(client)["VLV-506"]["shortage"]
        response = place_order(client, [
            {"sku": "SNR-420", "quantity": 1},
            {"sku": "VLV-506", "quantity": shortage + 1},
        ])
        assert response.status_code == 409
        assert client.get("/api/restocking-orders").json() == []

    def test_does_not_affect_orders_or_dashboard(self, client):
        """Restocking orders are separate from regular orders and dashboard numbers."""
        orders_before = len(client.get("/api/orders").json())
        summary_before = client.get("/api/dashboard/summary").json()

        assert place_order(client, [{"sku": "VLV-506", "quantity": 2}]).status_code == 201

        assert len(client.get("/api/orders").json()) == orders_before
        assert client.get("/api/dashboard/summary").json() == summary_before
