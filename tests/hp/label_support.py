"""Independent expected display labels for retained integration scenarios."""


def expected_backing_label(origin_label):
    if len(origin_label) < 2:
        return origin_label + "..."
    count = max(1, len(origin_label) // 5)
    return origin_label[:count] + "..." + origin_label[-count:]
