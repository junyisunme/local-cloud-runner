"""Small isolated project for the capability dev-edit probe."""


def apply_discount(price, percent):
    """Return the price after a percentage discount.

    percent is 0..100. Invalid values must raise ValueError.
    """
    if price < 0:
        raise ValueError("price must be non-negative")
    return price - percent
