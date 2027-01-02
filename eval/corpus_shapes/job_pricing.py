"""Prices of print jobs, as the order desk quotes them."""

SETUP_FEE = 45.0
PLATE_PRICE = 18.5


def discount_for(sheets):
    """Large runs are cheaper: from 5,000 and from 20,000 sheets."""

    if sheets >= 20_000:
        return 0.15
    if sheets >= 5_000:
        return 0.08
    return 0.0


def rush_surcharge(hours_left):
    """What a job costs extra when it has to be ready soon."""

    if hours_left < 24:
        return 0.50
    if hours_left < 72:
        return 0.20
    return 0.0


def spoilage(sheets, colours):
    """Sheets printed on top of the order, to make up for the ones that go wrong."""

    base = 150 if colours > 1 else 80
    return base + round(sheets * 0.02)


def price(sheets, colours, paper_price, hours_left):
    total_sheets = sheets + spoilage(sheets, colours)
    printing = SETUP_FEE + colours * PLATE_PRICE + total_sheets * paper_price
    printing *= 1 - discount_for(sheets)
    return round(printing * (1 + rush_surcharge(hours_left)), 2)
