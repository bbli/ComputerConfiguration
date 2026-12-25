"""Shared display labels; ownership and selection never depend on these names."""


def backing_tab_label(origin_label):
    """Keep 20% at either end of the origin, replacing its middle with '...'.

    Counts use Unicode code points, rounded down with at least one per end.
    Always include the marker, even for short origins. Empty or single-character
    origins use a trailing marker to avoid repeating the same character.
    """
    if len(origin_label) < 2:
        return origin_label + "..."
    keep = max(1, len(origin_label) // 5)
    return origin_label[:keep] + "..." + origin_label[-keep:]
