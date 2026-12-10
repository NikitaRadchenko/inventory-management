"""
Tests for the restocking endpoints (shortages, suppliers and restocking orders).
"""
from datetime import datetime, timedelta
from decimal import Decimal

import pytest


def shortages_by_sku(client):
    """Current shortage rows keyed by SKU."""
    response = client.get("/api/restocking/shortages")
    assert response.status_code == 200
    return {row["sku"]: row for row in response.json()}


def offer_for(client, sku, supplier_id=None):
    """A supplier offer for a SKU: the recommended one unless a supplier is named."""
    offers = shortages_by_sku(client)[sku]["offers"]
    if supplier_id is None:
        return next(o for o in offers if o["recommended"])
    return next(o for o in offers if o["supplier_id"] == supplier_id)


def line(client, sku, quantity, supplier_id=None):
    """An order line for the API; defaults to the recommended supplier."""
    offer = offer_for(client, sku, supplier_id)
    return {"sku": sku, "quantity": quantity, "supplier_id": offer["supplier_id"]}


def place_order(client, items, budget=1_000_000):
    """Submit a restocking order and return the raw response."""
    return client.post("/api/restocking-orders", json={"budget": budget, "items": items})


class TestRestockingData:
    """Consistency of the data the restocking flow relies on."""

    def test_every_forecast_sku_has_multiple_valid_offers(self, client):
        """Each demand SKU can be sourced from at least two suppliers with positive price and lead time."""
        rows = shortages_by_sku(client)
        assert len(rows) > 0
        for sku, row in rows.items():
            assert len(row["offers"]) >= 2, sku
            for offer in row["offers"]:
                assert offer["unit_cost"] > 0, sku
                assert offer["lead_time_days"] > 0, sku

    def test_offers_reference_known_suppliers_and_are_unique(self, client):
        """Offers point at real suppliers, with one offer per (SKU, supplier)."""
        import main
        supplier_ids = {s["id"] for s in client.get("/api/suppliers").json()}
        seen = set()
        for offer in main.supplier_offers:
            assert offer["supplier_id"] in supplier_ids
            key = (offer["sku"], offer["supplier_id"])
            assert key not in seen
            seen.add(key)

    def test_offers_exist_only_for_forecast_skus(self, client):
        """Offer data does not reference SKUs outside the demand forecast."""
        import main
        forecast_skus = {f["item_sku"] for f in client.get("/api/demand").json()}
        assert {o["sku"] for o in main.supplier_offers} <= forecast_skus

    def test_forecasts_no_longer_carry_a_procurement_price(self, client):
        """Suppliers are the only price source: the old forecast fields are gone."""
        for forecast in client.get("/api/demand").json():
            assert "unit_cost" not in forecast
            assert "lead_time_days" not in forecast

    def test_inventory_covers_every_forecast_sku(self, client):
        """Every forecast SKU needs an inventory record so on-hand stock can be computed."""
        forecast_skus = {f["item_sku"] for f in client.get("/api/demand").json()}
        inventory_skus = {i["sku"] for i in client.get("/api/inventory").json()}
        assert forecast_skus <= inventory_skus


class TestSuppliersEndpoint:
    """GET /api/suppliers"""

    def test_list_suppliers(self, client):
        """Suppliers have an id, name and country."""
        response = client.get("/api/suppliers")
        assert response.status_code == 200
        data = response.json()
        assert len(data) >= 3
        for supplier in data:
            for field in ["id", "name", "country"]:
                assert supplier[field]
        assert len({s["id"] for s in data}) == len(data)


class TestSupplierRecommendation:
    """The recommended supplier balances price and lead time per SKU."""

    def test_exactly_one_recommended_offer_and_it_is_first(self, client):
        """Offers are sorted best first with a single recommended flag on the winner."""
        for sku, row in shortages_by_sku(client).items():
            flags = [o["recommended"] for o in row["offers"]]
            assert flags.count(True) == 1, sku
            assert row["offers"][0]["recommended"] is True
            assert row["recommended_supplier_id"] == row["offers"][0]["supplier_id"]
            scores = [o["score"] for o in row["offers"]]
            assert scores == sorted(scores)

    def test_score_formula(self, client):
        """score = 0.6 * normalised price + 0.4 * normalised lead time within the SKU's offers."""
        for sku, row in shortages_by_sku(client).items():
            prices = [o["unit_cost"] for o in row["offers"]]
            leads = [o["lead_time_days"] for o in row["offers"]]
            for offer in row["offers"]:
                price_part = (offer["unit_cost"] - min(prices)) / (max(prices) - min(prices))
                lead_part = (offer["lead_time_days"] - min(leads)) / (max(leads) - min(leads))
                assert abs(offer["score"] - (0.6 * price_part + 0.4 * lead_part)) < 0.001, sku

    def test_recommendation_varies_between_skus(self, client):
        """The mock data is realistic enough that one supplier does not win everything."""
        winners = {r["recommended_supplier_id"] for r in shortages_by_sku(client).values()}
        assert len(winners) >= 3

    def test_better_on_both_axes_always_wins(self, client, monkeypatch):
        """An offer that is both cheaper and faster is recommended."""
        import main
        monkeypatch.setattr(main, "supplier_offers", [
            {"sku": "VLV-506", "supplier_id": "SUP-001", "unit_cost": 70.0, "lead_time_days": 10},
            {"sku": "VLV-506", "supplier_id": "SUP-002", "unit_cost": 60.0, "lead_time_days": 5},
            {"sku": "VLV-506", "supplier_id": "SUP-003", "unit_cost": 65.0, "lead_time_days": 20},
        ])
        assert shortages_by_sku(client)["VLV-506"]["recommended_supplier_id"] == "SUP-002"

    def test_ties_break_by_price_then_lead_time_then_id(self, client, monkeypatch):
        """Equal scores resolve deterministically: lower price, then faster, then supplier id."""
        import main
        # Two identical offers: only the supplier id can decide
        monkeypatch.setattr(main, "supplier_offers", [
            {"sku": "VLV-506", "supplier_id": "SUP-002", "unit_cost": 60.0, "lead_time_days": 5},
            {"sku": "VLV-506", "supplier_id": "SUP-001", "unit_cost": 60.0, "lead_time_days": 5},
        ])
        row = shortages_by_sku(client)["VLV-506"]
        assert [o["supplier_id"] for o in row["offers"]] == ["SUP-001", "SUP-002"]
        assert row["recommended_supplier_id"] == "SUP-001"

    def test_single_offer_is_recommended(self, client, monkeypatch):
        """With one supplier there is nothing to compare, and it is the recommendation."""
        import main
        monkeypatch.setattr(main, "supplier_offers", [
            {"sku": "VLV-506", "supplier_id": "SUP-002", "unit_cost": 60.0, "lead_time_days": 5},
        ])
        row = shortages_by_sku(client)["VLV-506"]
        assert row["recommended_supplier_id"] == "SUP-002"
        assert row["offers"][0]["score"] == 0

    def test_sku_without_offers_has_none_recommended(self, client, monkeypatch):
        """A SKU with no suppliers is listed but has nothing to recommend."""
        import main
        monkeypatch.setattr(main, "supplier_offers",
                            [o for o in main.supplier_offers if o["sku"] != "VLV-506"])
        row = shortages_by_sku(client)["VLV-506"]
        assert row["offers"] == []
        assert row["recommended_supplier_id"] is None

    def test_invalid_offers_are_ignored(self, client, monkeypatch):
        """Offers with a non-positive price or an unknown supplier are never offered."""
        import main
        monkeypatch.setattr(main, "supplier_offers", [
            {"sku": "VLV-506", "supplier_id": "SUP-001", "unit_cost": 0, "lead_time_days": 5},
            {"sku": "VLV-506", "supplier_id": "SUP-999", "unit_cost": 50.0, "lead_time_days": 5},
            {"sku": "VLV-506", "supplier_id": "SUP-002", "unit_cost": 60.0, "lead_time_days": 0},
            {"sku": "VLV-506", "supplier_id": "SUP-003", "unit_cost": 61.0, "lead_time_days": 9},
        ])
        row = shortages_by_sku(client)["VLV-506"]
        assert [o["supplier_id"] for o in row["offers"]] == ["SUP-003"]


class TestRestockingShortages:
    """GET /api/restocking/shortages"""

    def test_shortage_structure(self, client):
        """Each row has the documented fields and a non-negative shortage."""
        response = client.get("/api/restocking/shortages")
        assert response.status_code == 200
        rows = response.json()
        assert len(rows) == len(client.get("/api/demand").json())
        for row in rows:
            for field in ["sku", "name", "forecasted_demand", "on_hand", "outstanding",
                          "shortage", "recommended_supplier_id", "offers"]:
                assert field in row
            assert row["shortage"] >= 0
            for offer in row["offers"]:
                for field in ["supplier_id", "supplier_name", "country", "unit_cost",
                              "lead_time_days", "score", "recommended"]:
                    assert field in offer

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

        assert place_order(client, [line(client, "VLV-506", 5)]).status_code == 201

        after = shortages_by_sku(client)["VLV-506"]
        assert after["outstanding"] == before["outstanding"] + 5
        assert after["shortage"] == before["shortage"] - 5

    def test_shortage_is_independent_of_the_chosen_supplier(self, client):
        """Which supplier fills an order does not change how much is still short."""
        offers = shortages_by_sku(client)["VLV-506"]["offers"]
        assert len(offers) >= 2
        before = shortages_by_sku(client)["VLV-506"]["shortage"]
        slowest = max(offers, key=lambda o: o["lead_time_days"])["supplier_id"]
        assert place_order(client, [line(client, "VLV-506", 4, slowest)]).status_code == 201
        assert shortages_by_sku(client)["VLV-506"]["shortage"] == before - 4


class TestRestockingOrders:
    """POST and GET /api/restocking-orders"""

    def test_list_empty(self, client):
        """No orders yet."""
        response = client.get("/api/restocking-orders")
        assert response.status_code == 200
        assert response.json() == []

    def test_create_order_structure(self, client):
        """A valid order returns 201 with the full structure, including supplier details per line."""
        response = place_order(client, [line(client, "GSK-203", 10)], budget=500)
        assert response.status_code == 201
        order = response.json()
        for field in ["id", "order_number", "items", "total_cost", "budget",
                      "lead_time_days", "order_date", "expected_delivery", "status"]:
            assert field in order
        assert order["status"] == "Submitted"
        assert order["order_number"].startswith("RST-")
        assert order["budget"] == 500
        for field in ["sku", "name", "quantity", "supplier_id", "supplier_name",
                      "unit_cost", "lead_time_days", "line_total"]:
            assert field in order["items"][0]

    def test_totals_are_cent_exact(self, client):
        """68.90 * 3 is 206.70000000000002 in float math; the server must return 206.70."""
        order = place_order(client, [line(client, "VLV-506", 3, "SUP-002")]).json()
        assert order["items"][0]["unit_cost"] == 68.9
        assert Decimal(str(order["items"][0]["line_total"])) == Decimal("206.70")
        assert Decimal(str(order["total_cost"])) == Decimal("206.70")

    def test_quoted_price_comes_from_the_supplier_offer(self, client):
        """The line stores the chosen supplier's price and lead time; a client price is ignored."""
        offer = offer_for(client, "GSK-203", "SUP-003")
        response = client.post("/api/restocking-orders", json={
            "budget": 1000,
            "items": [{"sku": "GSK-203", "quantity": 2, "supplier_id": "SUP-003", "unit_cost": 0.01}],
        })
        assert response.status_code == 201
        item = response.json()["items"][0]
        assert item["supplier_id"] == "SUP-003"
        assert item["supplier_name"] == offer["supplier_name"]
        assert item["unit_cost"] == offer["unit_cost"]
        assert item["lead_time_days"] == offer["lead_time_days"]
        assert abs(item["line_total"] - offer["unit_cost"] * 2) < 0.001

    def test_manual_override_is_preserved(self, client):
        """Choosing a non-recommended supplier is stored on the order and returned by GET."""
        offers = shortages_by_sku(client)["FLT-405"]["offers"]
        override = next(o for o in offers if not o["recommended"])
        order = place_order(client, [line(client, "FLT-405", 7, override["supplier_id"])]).json()
        assert order["items"][0]["supplier_id"] == override["supplier_id"]
        assert order["items"][0]["unit_cost"] == override["unit_cost"]

        listed = client.get("/api/restocking-orders").json()[0]
        assert listed["items"][0]["supplier_id"] == override["supplier_id"]
        assert listed["items"][0]["supplier_name"] == override["supplier_name"]

    def test_different_suppliers_in_one_order(self, client):
        """One order can mix suppliers; each line keeps its own supplier and quote."""
        a = offer_for(client, "VLV-506", "SUP-002")
        b = offer_for(client, "SNR-420", "SUP-005")
        order = place_order(client, [
            {"sku": "VLV-506", "quantity": 2, "supplier_id": "SUP-002"},
            {"sku": "SNR-420", "quantity": 3, "supplier_id": "SUP-005"},
        ]).json()
        by_sku = {i["sku"]: i for i in order["items"]}
        assert by_sku["VLV-506"]["supplier_id"] == "SUP-002"
        assert by_sku["SNR-420"]["supplier_id"] == "SUP-005"
        expected_total = Decimal(str(a["unit_cost"])) * 2 + Decimal(str(b["unit_cost"])) * 3
        assert Decimal(str(order["total_cost"])) == expected_total.quantize(Decimal("0.01"))

    def test_quote_is_a_snapshot(self, client, monkeypatch):
        """Later catalog price changes do not rewrite what a submitted order was quoted."""
        import main
        quoted = offer_for(client, "VLV-506", "SUP-002")["unit_cost"]
        assert place_order(client, [line(client, "VLV-506", 2, "SUP-002")]).status_code == 201

        changed = [dict(o) for o in main.supplier_offers]
        for offer in changed:
            if offer["sku"] == "VLV-506" and offer["supplier_id"] == "SUP-002":
                offer["unit_cost"] = quoted * 2
        monkeypatch.setattr(main, "supplier_offers", changed)

        listed = client.get("/api/restocking-orders").json()[0]
        assert listed["items"][0]["unit_cost"] == quoted

    def test_lead_time_is_longest_line_of_chosen_suppliers(self, client):
        """Order lead time is the max line lead time (given each line's supplier)."""
        fast = offer_for(client, "FLT-405", "SUP-002")
        slow = offer_for(client, "WDG-001", "SUP-003")
        order = place_order(client, [
            {"sku": "FLT-405", "quantity": 1, "supplier_id": "SUP-002"},
            {"sku": "WDG-001", "quantity": 1, "supplier_id": "SUP-003"},
        ]).json()
        expected = max(fast["lead_time_days"], slow["lead_time_days"])
        assert order["lead_time_days"] == expected == slow["lead_time_days"]
        assert datetime.fromisoformat(order["expected_delivery"]) == \
            datetime.fromisoformat(order["order_date"]) + timedelta(days=expected)

    def test_switching_supplier_changes_lead_time_and_price(self, client):
        """The same SKU and quantity gives a different quote per supplier."""
        offers = shortages_by_sku(client)["WDG-001"]["offers"]
        cheapest = min(offers, key=lambda o: o["unit_cost"])
        fastest = min(offers, key=lambda o: o["lead_time_days"])
        assert cheapest["supplier_id"] != fastest["supplier_id"]

        slow_order = place_order(client, [line(client, "WDG-001", 1, cheapest["supplier_id"])]).json()
        fast_order = place_order(client, [line(client, "WDG-001", 1, fastest["supplier_id"])]).json()
        assert slow_order["total_cost"] < fast_order["total_cost"]
        assert slow_order["lead_time_days"] > fast_order["lead_time_days"]

    def test_orders_listed_newest_first(self, client):
        """Created orders appear in GET, newest first."""
        first = place_order(client, [line(client, "VLV-506", 1)]).json()
        second = place_order(client, [line(client, "SNR-420", 1)]).json()
        listed = client.get("/api/restocking-orders").json()
        assert [o["id"] for o in listed] == [second["id"], first["id"]]

    @pytest.mark.parametrize("payload", [
        {"budget": 0, "items": [{"sku": "VLV-506", "quantity": 1, "supplier_id": "SUP-002"}]},
        {"budget": -5, "items": [{"sku": "VLV-506", "quantity": 1, "supplier_id": "SUP-002"}]},
        {"budget": 100, "items": [{"sku": "VLV-506", "quantity": 0, "supplier_id": "SUP-002"}]},
        {"budget": 100, "items": [{"sku": "VLV-506", "quantity": -2, "supplier_id": "SUP-002"}]},
        {"budget": 100, "items": [{"sku": "VLV-506", "quantity": 1}]},
        {"items": [{"sku": "VLV-506", "quantity": 1, "supplier_id": "SUP-002"}]},
        {"budget": 100},
    ])
    def test_schema_validation_returns_422(self, client, payload):
        """Non-positive budget or quantity, a missing supplier and missing fields fail validation."""
        assert client.post("/api/restocking-orders", json=payload).status_code == 422
        assert client.get("/api/restocking-orders").json() == []

    def test_empty_items_returns_400(self, client):
        """An order without items is rejected."""
        assert place_order(client, []).status_code == 400

    def test_duplicate_sku_returns_400(self, client):
        """The same SKU twice is rejected, even with different suppliers."""
        response = place_order(client, [
            {"sku": "VLV-506", "quantity": 1, "supplier_id": "SUP-002"},
            {"sku": "VLV-506", "quantity": 1, "supplier_id": "SUP-001"},
        ])
        assert response.status_code == 400

    def test_unknown_sku_returns_400(self, client):
        """SKUs that are not in the demand forecast are rejected."""
        assert place_order(client, [{"sku": "NOPE-000", "quantity": 1, "supplier_id": "SUP-002"}]).status_code == 400

    def test_unknown_supplier_returns_400(self, client):
        """A supplier id that does not exist is rejected and nothing is stored."""
        response = place_order(client, [{"sku": "VLV-506", "quantity": 1, "supplier_id": "SUP-999"}])
        assert response.status_code == 400
        assert "SUP-999" in response.json()["detail"]
        assert client.get("/api/restocking-orders").json() == []

    def test_supplier_that_does_not_offer_the_sku_returns_400(self, client):
        """A real supplier without an offer for this SKU cannot be chosen."""
        import main
        offered = {o["supplier_id"] for o in main.supplier_offers if o["sku"] == "VLV-506"}
        not_offering = next(s["id"] for s in main.suppliers if s["id"] not in offered)
        response = place_order(client, [{"sku": "VLV-506", "quantity": 1, "supplier_id": not_offering}])
        assert response.status_code == 400
        assert client.get("/api/restocking-orders").json() == []

    def test_over_budget_returns_400_and_creates_nothing(self, client):
        """Total above the budget is rejected and no order is stored."""
        response = place_order(client, [line(client, "VLV-506", 3, "SUP-002")], budget=206.69)
        assert response.status_code == 400
        assert client.get("/api/restocking-orders").json() == []

    def test_budget_uses_the_chosen_suppliers_price(self, client):
        """A budget that fits the cheap supplier can be too small for the fast, dearer one."""
        offers = shortages_by_sku(client)["WDG-001"]["offers"]
        cheapest = min(offers, key=lambda o: o["unit_cost"])
        dearest = max(offers, key=lambda o: o["unit_cost"])
        budget = cheapest["unit_cost"] * 10
        assert place_order(client, [line(client, "WDG-001", 10, dearest["supplier_id"])], budget=budget).status_code == 400
        assert place_order(client, [line(client, "WDG-001", 10, cheapest["supplier_id"])], budget=budget).status_code == 201

    def test_exact_budget_is_allowed(self, client):
        """A total equal to the budget is accepted."""
        assert place_order(client, [line(client, "VLV-506", 3, "SUP-002")], budget=206.70).status_code == 201

    def test_invalid_offer_data_returns_400(self, client, monkeypatch):
        """An offer with a non-positive price cannot be ordered."""
        import main
        broken = [dict(o) for o in main.supplier_offers]
        for offer in broken:
            if offer["sku"] == "VLV-506" and offer["supplier_id"] == "SUP-002":
                offer["unit_cost"] = 0
        monkeypatch.setattr(main, "supplier_offers", broken)
        response = place_order(client, [{"sku": "VLV-506", "quantity": 1, "supplier_id": "SUP-002"}])
        assert response.status_code == 400

    def test_quantity_over_shortage_returns_409(self, client):
        """Requesting more than the remaining shortage is a conflict and creates nothing."""
        shortage = shortages_by_sku(client)["VLV-506"]["shortage"]
        response = place_order(client, [line(client, "VLV-506", shortage + 1)])
        assert response.status_code == 409
        assert "VLV-506" in response.json()["detail"]
        assert client.get("/api/restocking-orders").json() == []

    def test_covered_sku_returns_409(self, client):
        """A SKU with no shortage cannot be ordered at all."""
        assert shortages_by_sku(client)["BRG-102"]["shortage"] == 0
        assert place_order(client, [line(client, "BRG-102", 1)]).status_code == 409

    def test_exact_shortage_is_allowed_then_second_order_conflicts(self, client):
        """Ordering the full shortage works; outstanding quantity then blocks a duplicate order."""
        shortage = shortages_by_sku(client)["SNR-420"]["shortage"]
        assert shortage > 0
        assert place_order(client, [line(client, "SNR-420", shortage)]).status_code == 201

        assert shortages_by_sku(client)["SNR-420"]["shortage"] == 0
        assert place_order(client, [line(client, "SNR-420", 1)]).status_code == 409
        assert len(client.get("/api/restocking-orders").json()) == 1

    def test_conflict_in_one_line_creates_no_order(self, client):
        """If one line conflicts, the whole order is rejected."""
        shortage = shortages_by_sku(client)["VLV-506"]["shortage"]
        response = place_order(client, [
            line(client, "SNR-420", 1),
            line(client, "VLV-506", shortage + 1),
        ])
        assert response.status_code == 409
        assert client.get("/api/restocking-orders").json() == []

    def test_does_not_affect_orders_or_dashboard(self, client):
        """Restocking orders are separate from regular orders and dashboard numbers."""
        orders_before = len(client.get("/api/orders").json())
        summary_before = client.get("/api/dashboard/summary").json()

        assert place_order(client, [line(client, "VLV-506", 2)]).status_code == 201

        assert len(client.get("/api/orders").json()) == orders_before
        assert client.get("/api/dashboard/summary").json() == summary_before
