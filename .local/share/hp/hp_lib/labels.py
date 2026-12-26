"""Shared display labels; ownership and selection never depend on these names."""


def backing_tab_label(origin_label):
    """Surround the full origin label with square brackets."""
    return f"[{origin_label}]"
