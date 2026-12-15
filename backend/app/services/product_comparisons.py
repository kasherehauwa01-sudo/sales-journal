"""Chart alignment with explicit empty calendar buckets and named comparisons."""
from datetime import timedelta


def comparison_modes(data):
    if not data.compare:
        return []
    return list(dict.fromkeys(data.comparison_modes or [data.comparison_mode]))


def complete_points(rows, start, end, group_by):
    def bucket(day):
        if group_by == "month":
            return day.replace(day=1)
        if group_by == "week":
            return day - timedelta(days=day.weekday())
        return day
    values = {row["period"]: row for row in rows}
    keys = []
    day = start
    while day <= end:
        key = bucket(day)
        if not keys or keys[-1] != key:
            keys.append(key)
        day += timedelta(days=1)
    return [values.get(key, {"period": key, "revenue": 0.0, "units": 0.0}) for key in keys]


def align_comparisons(current, comparisons):
    count = max([len(current), *(len(points) for points in comparisons.values())])
    result = []
    for index in range(count):
        row = dict(current[index]) if index < len(current) else {"period": None, "revenue": None, "units": None}
        row["index"] = index
        for mode, points in comparisons.items():
            previous = points[index] if index < len(points) else {}
            row[f"{mode}_date"] = previous.get("period")
            for metric in ("revenue", "units"):
                row[f"{mode}_{metric}"] = previous.get(metric)
        result.append(row)
    return result
