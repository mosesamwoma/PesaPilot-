from decimal import Decimal


def kes(amount: Decimal | None) -> str:
    if amount is None:
        return "KES 0"
    value = Decimal(amount)
    if value == value.to_integral():
        return f"KES {int(value):,}"
    return f"KES {value:,.2f}"


def clip(text: str, limit: int = 3400) -> str:
    return text if len(text) <= limit else text[: limit - 3] + "..."


def esc(text: str) -> str:
    return text.replace("*", "").replace("_", " ").replace("~", "").replace("`", "")
