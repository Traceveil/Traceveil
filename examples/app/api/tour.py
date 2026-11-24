from fastapi import APIRouter, Query

router = APIRouter(prefix="/tour", tags=["Tour"])

PRICES = {"book": 12.0, "pen": 1.5, "lamp": 40.0}
TAX = {"EU": 0.20, "US": 0.07}


def price_of(sku: str) -> float:
    return PRICES[sku]  # KeyError for unknown SKUs


def tax_rate(region: str) -> float:
    if region in TAX:
        return TAX[region]
    return 0.0


@router.get("/invoice")
def invoice(skus: list[str] = Query(["book", "pen"]), region: str = "EU"):  # noqa: B008
    """Sync endpoint (runs in the threadpool) with a nested call tree.
    Try `?skus=nope` to see an unhandled exception in a nested call."""
    subtotal = 0.0
    for sku in skus:
        subtotal += price_of(sku)
    rate = tax_rate(region)
    return {"subtotal": subtotal, "tax": round(subtotal * rate, 2)}


@router.get("/fallback")
async def fallback(sku: str = "unknown"):
    """An exception that is caught: the response is 200 even though
    price_of raised. Compare this trace with /tour/invoice?skus=nope."""
    try:
        price = price_of(sku)
    except KeyError:
        price = 0.0
    return {"sku": sku, "price": price}


@router.get("/truncated")
def truncated(n: int = 3000):
    """Produces more events than the default max_events (5000) when
    line capture is on, so the trace is marked as truncated."""
    total = 0
    for i in range(n):
        total += i
    return {"total": total}
