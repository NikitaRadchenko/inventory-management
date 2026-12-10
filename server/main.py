import threading
from datetime import datetime, timedelta
from decimal import Decimal, ROUND_HALF_UP
from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from typing import List, Optional
from pydantic import BaseModel, Field
from mock_data import inventory_items, orders, demand_forecasts, backlog_items, spending_summary, monthly_spending, category_spending, recent_transactions, purchase_orders, suppliers, supplier_offers

app = FastAPI(title="Factory Inventory Management System")

# Quarter mapping for date filtering
QUARTER_MAP = {
    'Q1-2025': ['2025-01', '2025-02', '2025-03'],
    'Q2-2025': ['2025-04', '2025-05', '2025-06'],
    'Q3-2025': ['2025-07', '2025-08', '2025-09'],
    'Q4-2025': ['2025-10', '2025-11', '2025-12']
}

def filter_by_month(items: list, month: Optional[str]) -> list:
    """Filter items by month/quarter based on order_date field"""
    if not month or month == 'all':
        return items

    if month.startswith('Q'):
        # Handle quarters
        if month in QUARTER_MAP:
            months = QUARTER_MAP[month]
            return [item for item in items if any(m in item.get('order_date', '') for m in months)]
    else:
        # Direct month match
        return [item for item in items if month in item.get('order_date', '')]

    return items

def apply_filters(items: list, warehouse: Optional[str] = None, category: Optional[str] = None,
                 status: Optional[str] = None) -> list:
    """Apply common filters to a list of items"""
    filtered = items

    if warehouse and warehouse != 'all':
        filtered = [item for item in filtered if item.get('warehouse') == warehouse]

    if category and category != 'all':
        filtered = [item for item in filtered if item.get('category', '').lower() == category.lower()]

    if status and status != 'all':
        filtered = [item for item in filtered if item.get('status', '').lower() == status.lower()]

    return filtered

# CORS middleware
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Data models
class InventoryItem(BaseModel):
    id: str
    sku: str
    name: str
    category: str
    warehouse: str
    quantity_on_hand: int
    reorder_point: int
    unit_cost: float
    location: str
    last_updated: str

class Order(BaseModel):
    id: str
    order_number: str
    customer: str
    items: List[dict]
    status: str
    order_date: str
    expected_delivery: str
    total_value: float
    actual_delivery: Optional[str] = None
    warehouse: Optional[str] = None
    category: Optional[str] = None

class DemandForecast(BaseModel):
    id: str
    item_sku: str
    item_name: str
    current_demand: int
    forecasted_demand: int
    trend: str
    period: str

class BacklogItem(BaseModel):
    id: str
    order_id: str
    item_sku: str
    item_name: str
    quantity_needed: int
    quantity_available: int
    days_delayed: int
    priority: str
    has_purchase_order: Optional[bool] = False

class PurchaseOrder(BaseModel):
    id: str
    backlog_item_id: str
    supplier_name: str
    quantity: int
    unit_cost: float
    expected_delivery_date: str
    status: str
    created_date: str
    notes: Optional[str] = None

class CreatePurchaseOrderRequest(BaseModel):
    backlog_item_id: str
    supplier_name: str
    quantity: int
    unit_cost: float
    expected_delivery_date: str
    notes: Optional[str] = None

class Supplier(BaseModel):
    id: str
    name: str
    country: str

class SupplierOffer(BaseModel):
    supplier_id: str
    supplier_name: str
    country: str
    unit_cost: float
    lead_time_days: int
    # Weighted price/lead-time score (lower is better), see score_offers()
    score: float
    recommended: bool

class RestockingRequestItem(BaseModel):
    sku: str
    quantity: int = Field(gt=0)
    # The user's choice (the recommendation or a manual override); price and lead
    # time are looked up server-side from this supplier's offer, never taken from the client
    supplier_id: str

class CreateRestockingOrderRequest(BaseModel):
    budget: float = Field(gt=0, allow_inf_nan=False)
    items: List[RestockingRequestItem]

class RestockingOrderItem(BaseModel):
    sku: str
    name: str
    quantity: int
    supplier_id: str
    supplier_name: str
    # Quoted price and lead time, snapshotted from the supplier offer at order time
    unit_cost: float
    lead_time_days: int
    line_total: float

class RestockingOrder(BaseModel):
    id: str
    order_number: str
    items: List[RestockingOrderItem]
    total_cost: float
    budget: float
    lead_time_days: int
    order_date: str
    expected_delivery: str
    status: str

class RestockingShortage(BaseModel):
    sku: str
    name: str
    forecasted_demand: int
    on_hand: int
    outstanding: int
    shortage: int
    recommended_supplier_id: Optional[str] = None
    offers: List[SupplierOffer] = []

# Submitted restocking orders (in memory only, kept separate from `orders` so
# dashboard and report numbers are not affected)
restocking_orders: list = []
restocking_lock = threading.Lock()
CENTS = Decimal("0.01")

def to_money(value) -> Decimal:
    """Convert a number to an exact Decimal rounded to cents.
    Going through str() avoids binary float artifacts such as 0.1 + 0.2."""
    return Decimal(str(value)).quantize(CENTS, rounding=ROUND_HALF_UP)

# Supplier recommendation: each offer is scored against the other offers for the SAME SKU.
# price and lead time are min-max normalised to 0..1 (0 = best offer for that SKU), then
# combined; the lowest score wins. Price is weighted a little higher than speed.
PRICE_WEIGHT = 0.6
LEAD_TIME_WEIGHT = 0.4

suppliers_by_id = {s["id"]: s for s in suppliers}

def _normalise(value, low, high) -> float:
    """0 for the best (lowest) value, 1 for the worst; 0 when all offers are equal."""
    return 0.0 if high == low else (value - low) / (high - low)

def score_offers(sku: str) -> list:
    """All valid offers for a SKU with a score, sorted best first, exactly one marked recommended.
    Ties on score are broken by lower price, then shorter lead time, then supplier id,
    so the recommendation is deterministic."""
    raw = [o for o in supplier_offers
           if o["sku"] == sku and o["supplier_id"] in suppliers_by_id
           and o["unit_cost"] > 0 and o["lead_time_days"] > 0]
    if not raw:
        return []
    prices = [o["unit_cost"] for o in raw]
    leads = [o["lead_time_days"] for o in raw]
    scored = []
    for o in raw:
        supplier = suppliers_by_id[o["supplier_id"]]
        score = (PRICE_WEIGHT * _normalise(o["unit_cost"], min(prices), max(prices))
                 + LEAD_TIME_WEIGHT * _normalise(o["lead_time_days"], min(leads), max(leads)))
        scored.append({
            "supplier_id": o["supplier_id"],
            "supplier_name": supplier["name"],
            "country": supplier["country"],
            "unit_cost": o["unit_cost"],
            "lead_time_days": o["lead_time_days"],
            "score": round(score, 4),
            "recommended": False,
        })
    scored.sort(key=lambda o: (o["score"], o["unit_cost"], o["lead_time_days"], o["supplier_id"]))
    scored[0]["recommended"] = True
    return scored

def compute_shortages() -> list:
    """Per forecast SKU: shortage = forecasted demand - stock on hand (all warehouses)
    - quantity already requested in submitted restocking orders (outstanding).
    There is no goods-receiving step, so every submitted order stays outstanding.
    The shortage is never negative."""
    on_hand = {}
    for item in inventory_items:
        on_hand[item["sku"]] = on_hand.get(item["sku"], 0) + item["quantity_on_hand"]

    outstanding = {}
    for order in restocking_orders:
        for line in order["items"]:
            outstanding[line["sku"]] = outstanding.get(line["sku"], 0) + line["quantity"]

    result = []
    for forecast in demand_forecasts:
        sku = forecast["item_sku"]
        stock = on_hand.get(sku, 0)
        pending = outstanding.get(sku, 0)
        offers = score_offers(sku)
        result.append({
            "sku": sku,
            "name": forecast["item_name"],
            "recommended_supplier_id": offers[0]["supplier_id"] if offers else None,
            "offers": offers,
            "forecasted_demand": forecast["forecasted_demand"],
            "on_hand": stock,
            "outstanding": pending,
            "shortage": max(forecast["forecasted_demand"] - stock - pending, 0),
        })
    return result

# API endpoints
@app.get("/")
def root():
    return {"message": "Factory Inventory Management System API", "version": "1.0.0"}

@app.get("/api/inventory", response_model=List[InventoryItem])
def get_inventory(
    warehouse: Optional[str] = None,
    category: Optional[str] = None
):
    """Get all inventory items with optional filtering"""
    return apply_filters(inventory_items, warehouse, category)

@app.get("/api/inventory/{item_id}", response_model=InventoryItem)
def get_inventory_item(item_id: str):
    """Get a specific inventory item"""
    item = next((item for item in inventory_items if item["id"] == item_id), None)
    if not item:
        raise HTTPException(status_code=404, detail="Item not found")
    return item

@app.get("/api/orders", response_model=List[Order])
def get_orders(
    warehouse: Optional[str] = None,
    category: Optional[str] = None,
    status: Optional[str] = None,
    month: Optional[str] = None
):
    """Get all orders with optional filtering"""
    filtered_orders = apply_filters(orders, warehouse, category, status)
    filtered_orders = filter_by_month(filtered_orders, month)
    return filtered_orders

@app.get("/api/orders/{order_id}", response_model=Order)
def get_order(order_id: str):
    """Get a specific order"""
    order = next((order for order in orders if order["id"] == order_id), None)
    if not order:
        raise HTTPException(status_code=404, detail="Order not found")
    return order

@app.get("/api/demand", response_model=List[DemandForecast])
def get_demand_forecasts():
    """Get demand forecasts"""
    return demand_forecasts

@app.get("/api/backlog", response_model=List[BacklogItem])
def get_backlog():
    """Get backlog items with purchase order status"""
    # Add has_purchase_order flag to each backlog item
    result = []
    for item in backlog_items:
        item_dict = dict(item)
        # Check if this backlog item has a purchase order
        has_po = any(po["backlog_item_id"] == item["id"] for po in purchase_orders)
        item_dict["has_purchase_order"] = has_po
        result.append(item_dict)
    return result

@app.get("/api/dashboard/summary")
def get_dashboard_summary(
    warehouse: Optional[str] = None,
    category: Optional[str] = None,
    status: Optional[str] = None,
    month: Optional[str] = None
):
    """Get summary statistics for dashboard with optional filtering"""
    # Filter inventory
    filtered_inventory = apply_filters(inventory_items, warehouse, category)

    # Filter orders
    filtered_orders = apply_filters(orders, warehouse, category, status)
    filtered_orders = filter_by_month(filtered_orders, month)

    total_inventory_value = sum(item["quantity_on_hand"] * item["unit_cost"] for item in filtered_inventory)
    low_stock_items = len([item for item in filtered_inventory if item["quantity_on_hand"] <= item["reorder_point"]])
    pending_orders = len([order for order in filtered_orders if order["status"] in ["Processing", "Backordered"]])
    total_backlog_items = len(backlog_items)

    return {
        "total_inventory_value": round(total_inventory_value, 2),
        "low_stock_items": low_stock_items,
        "pending_orders": pending_orders,
        "total_backlog_items": total_backlog_items,
        "total_orders_value": sum(order["total_value"] for order in filtered_orders)
    }

@app.get("/api/spending/summary")
def get_spending_summary():
    """Get spending summary statistics"""
    return spending_summary

@app.get("/api/spending/monthly")
def get_monthly_spending():
    """Get monthly spending breakdown"""
    return monthly_spending

@app.get("/api/spending/categories")
def get_category_spending():
    """Get spending by category"""
    return category_spending

@app.get("/api/spending/transactions")
def get_recent_transactions():
    """Get recent transactions"""
    return recent_transactions

@app.get("/api/reports/quarterly")
def get_quarterly_reports():
    """Get quarterly performance reports"""
    # Calculate quarterly statistics from orders
    quarters = {}

    for order in orders:
        order_date = order.get('order_date', '')
        # Determine quarter
        if '2025-01' in order_date or '2025-02' in order_date or '2025-03' in order_date:
            quarter = 'Q1-2025'
        elif '2025-04' in order_date or '2025-05' in order_date or '2025-06' in order_date:
            quarter = 'Q2-2025'
        elif '2025-07' in order_date or '2025-08' in order_date or '2025-09' in order_date:
            quarter = 'Q3-2025'
        elif '2025-10' in order_date or '2025-11' in order_date or '2025-12' in order_date:
            quarter = 'Q4-2025'
        else:
            continue

        if quarter not in quarters:
            quarters[quarter] = {
                'quarter': quarter,
                'total_orders': 0,
                'total_revenue': 0,
                'delivered_orders': 0,
                'avg_order_value': 0
            }

        quarters[quarter]['total_orders'] += 1
        quarters[quarter]['total_revenue'] += order.get('total_value', 0)
        if order.get('status') == 'Delivered':
            quarters[quarter]['delivered_orders'] += 1

    # Calculate averages and fulfillment rate
    result = []
    for q, data in quarters.items():
        if data['total_orders'] > 0:
            data['avg_order_value'] = round(data['total_revenue'] / data['total_orders'], 2)
            data['fulfillment_rate'] = round((data['delivered_orders'] / data['total_orders']) * 100, 1)
        result.append(data)

    # Sort by quarter
    result.sort(key=lambda x: x['quarter'])
    return result

@app.get("/api/reports/monthly-trends")
def get_monthly_trends():
    """Get month-over-month trends"""
    months = {}

    for order in orders:
        order_date = order.get('order_date', '')
        if not order_date:
            continue

        # Extract month (format: YYYY-MM-DD)
        month = order_date[:7]  # Gets YYYY-MM

        if month not in months:
            months[month] = {
                'month': month,
                'order_count': 0,
                'revenue': 0,
                'delivered_count': 0
            }

        months[month]['order_count'] += 1
        months[month]['revenue'] += order.get('total_value', 0)
        if order.get('status') == 'Delivered':
            months[month]['delivered_count'] += 1

    # Convert to list and sort
    result = list(months.values())
    result.sort(key=lambda x: x['month'])
    return result

@app.get("/api/suppliers", response_model=List[Supplier])
def get_suppliers():
    """Suppliers available for restocking"""
    return suppliers

@app.get("/api/restocking/shortages", response_model=List[RestockingShortage])
def get_restocking_shortages():
    """Remaining shortage per forecast SKU, net of stock and outstanding restocking orders"""
    return compute_shortages()

@app.get("/api/restocking-orders", response_model=List[RestockingOrder])
def get_restocking_orders():
    """Submitted restocking orders, newest first"""
    return list(reversed(restocking_orders))

@app.post("/api/restocking-orders", response_model=RestockingOrder, status_code=201)
def create_restocking_order(request: CreateRestockingOrderRequest):
    """Submit a restocking order.

    Each item names the supplier chosen by the user. The unit price and lead time are
    looked up from that supplier's offer for the SKU and stored on the line as the quote;
    client-supplied prices are never used.
    Errors: 400 invalid request, unknown SKU, supplier that does not offer the SKU, or
    over budget; 409 quantity exceeds remaining shortage.
    """
    if not request.items:
        raise HTTPException(status_code=400, detail="Order must contain at least one item")

    skus = [item.sku for item in request.items]
    if len(set(skus)) != len(skus):
        raise HTTPException(status_code=400, detail="Duplicate SKUs in order")

    forecasts = {f["item_sku"]: f for f in demand_forecasts}

    # Validate catalog data and compute exact money amounts
    lines = []
    for item in request.items:
        forecast = forecasts.get(item.sku)
        if forecast is None:
            raise HTTPException(status_code=400, detail=f"Unknown SKU {item.sku}")
        offer = next((o for o in score_offers(item.sku) if o["supplier_id"] == item.supplier_id), None)
        if offer is None:
            raise HTTPException(
                status_code=400,
                detail=f"Supplier {item.supplier_id} has no valid offer for SKU {item.sku}"
            )
        price = to_money(offer["unit_cost"])
        lines.append({
            "sku": item.sku,
            "name": forecast["item_name"],
            "quantity": item.quantity,
            "supplier_id": offer["supplier_id"],
            "supplier_name": offer["supplier_name"],
            "unit_cost": price,
            "line_total": price * item.quantity,
            "lead_time_days": offer["lead_time_days"],
        })

    total_cost = sum((line["line_total"] for line in lines), Decimal("0"))
    if total_cost > Decimal(str(request.budget)):
        raise HTTPException(
            status_code=400,
            detail=f"Order total {total_cost} exceeds budget {request.budget}"
        )

    # The lock makes the shortage check and the append one step, so two concurrent
    # submissions cannot both claim the same remaining shortage
    with restocking_lock:
        remaining = {s["sku"]: s["shortage"] for s in compute_shortages()}
        for line in lines:
            if line["quantity"] > remaining[line["sku"]]:
                raise HTTPException(
                    status_code=409,
                    detail=f"Quantity {line['quantity']} for {line['sku']} exceeds remaining shortage {remaining[line['sku']]}"
                )

        now = datetime.now().replace(microsecond=0)
        lead_time_days = max(line["lead_time_days"] for line in lines)
        sequence = len(restocking_orders) + 1
        order = {
            "id": str(sequence),
            "order_number": f"RST-{now.year}-{sequence:04d}",
            "items": [
                {
                    "sku": line["sku"],
                    "name": line["name"],
                    "quantity": line["quantity"],
                    "supplier_id": line["supplier_id"],
                    "supplier_name": line["supplier_name"],
                    "unit_cost": float(line["unit_cost"]),
                    "lead_time_days": line["lead_time_days"],
                    "line_total": float(line["line_total"]),
                }
                for line in lines
            ],
            "total_cost": float(total_cost),
            "budget": request.budget,
            # The order arrives when its slowest line (given each line's chosen supplier) arrives
            "lead_time_days": lead_time_days,
            "order_date": now.isoformat(),
            "expected_delivery": (now + timedelta(days=lead_time_days)).isoformat(),
            "status": "Submitted",
        }
        restocking_orders.append(order)
    return order

if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=8001)
