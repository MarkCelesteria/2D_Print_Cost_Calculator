"""Price single jobs and mixed orders with the same discount and cost rules."""
from decimal import Decimal, ROUND_HALF_UP

from printcost.core.pages import format_page_plan


def money(value):
    return float(Decimal(str(value)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))


def print_costs(result, sheet_price):
    # Duplex pricing can change the selling price of a sheet, not its material cost.
    ink = result["ink_total"]
    paper = sheet_price * result["sheets"]
    expenses = {k: (ink + paper) * pct / 100
                for k, pct in result["percentages"].items() if k != "profit"}
    return {"ink": ink, "paper": paper, "services": 0.0, **expenses}


def quote(gross, costs, bulk=0, discount=None):
    gross = money(gross)
    lines = []
    bulk = min(100, max(0, bulk))
    if bulk:
        lines.append((f"Bulk discount ({bulk:g}%)", money(gross * bulk / 100)))
    if discount:
        pct = min(max(0, discount["pct"]), 100 - bulk)
        combined = money(gross * (bulk + pct) / 100)
        amount = money(combined - sum(v for _, v in lines))
        if amount:
            lines.append((f"{discount['name']} ({pct:g}%)", amount))
    return _totals(gross, costs, lines)


def _totals(gross, costs, lines):
    discount = money(sum(v for _, v in lines))
    total = money(gross - discount)
    cost = money(sum(costs.values()))
    return dict(gross=gross, discount_lines=lines, discount_amount=discount,
                discount_pct=discount * 100 / gross if gross else 0, total=total,
                costs=costs, estimated_cost=cost, estimated_profit=money(total - cost))


def service(name, quantity, price, cost):
    name = name.strip()
    if not name or quantity < 1 or price <= 0 or cost < 0:
        raise ValueError("Enter a service name, positive quantity and price, and a nonnegative cost.")
    return dict(name=name, quantity=quantity, price=price, unit_cost=cost, num_pages=0,
                gross=money(quantity * price), costs={"services": money(quantity * cost)})


def print_item(receipt, bulk, discount):
    """Freeze the calculated job without carrying large page scans into sales history."""
    r = receipt["result"]
    name = ", ".join(receipt["files"])
    if receipt.get("idphoto"):
        name = "ID photos · " + receipt["idphoto"]["summary"] + " · " + name
    elif receipt.get("poster"):
        name = "Poster · " + receipt["poster"]["grid"] + " · " + name
    mode = {"color": "Color", "bw": "B&W", "grayscale": "Grayscale"}[receipt["mode"]]
    layout = (receipt.get("layout") or {}).get("name", "")
    count = r["num_pages"]
    pages = f"Pages {format_page_plan(receipt['pages'])}" if receipt.get("pages") else (
        f"{count} page{'s' if count != 1 else ''}")
    detail = " · ".join(filter(None, [pages, receipt["paper"],
                                      receipt["paper_type"], mode, receipt["quality"].title(), layout]))
    return dict(name=name, detail=detail, num_pages=r["num_pages"], gross=r["gross"],
                costs=dict(r["costs"]), bulk=bulk, discount=dict(discount) if discount else None)


def order_total(items, discount=None):
    """Bulk stays per print job. An explicit job discount takes priority over the order discount."""
    lines, costs = [], {}
    gross = pages = 0
    for item in items:
        selected = item.get("discount") or discount
        q = quote(item["gross"], item["costs"], item.get("bulk", 0), selected)
        gross += q["gross"]
        pages += item["num_pages"]
        for key, value in item["costs"].items():
            costs[key] = costs.get(key, 0) + value
        lines.append(dict(item, selected_discount=selected, **q))
    deductions = [("Discounts", money(sum(line["discount_amount"] for line in lines)))]
    result = _totals(money(gross), costs, deductions)
    result.update(num_pages=pages, items=lines,
                  loss_count=sum(line["estimated_profit"] < 0 for line in lines))
    return result
