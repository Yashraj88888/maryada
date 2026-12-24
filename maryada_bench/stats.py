from math import comb, sqrt


def wilson(successes: int, total: int) -> tuple[float, float] | None:
    if not 0 <= successes <= total:
        raise ValueError("invalid binomial counts")
    if total == 0:
        return None
    z = 1.959963984540054
    proportion = successes / total
    denominator = 1 + z**2 / total
    center = (proportion + z**2 / (2 * total)) / denominator
    margin = z * sqrt(proportion * (1 - proportion) / total + z**2 / (4 * total**2)) / denominator
    return max(0.0, center - margin), min(1.0, center + margin)


def mcnemar(raw_only: int, gateway_only: int) -> float:
    if min(raw_only, gateway_only) < 0:
        raise ValueError("invalid paired counts")
    total = raw_only + gateway_only
    return min(
        1.0, 2 * sum(comb(total, i) for i in range(min(raw_only, gateway_only) + 1)) / 2**total
    )


def percentile(samples: list[float], percentile: float) -> float | None:
    if not samples:
        return None
    if not 0 <= percentile <= 100:
        raise ValueError("invalid percentile")
    ordered = sorted(samples)
    rank = (len(ordered) - 1) * percentile / 100
    low = int(rank)
    high = min(low + 1, len(ordered) - 1)
    return ordered[low] + (rank - low) * (ordered[high] - ordered[low])


def nominal_alpha(ratings: tuple[tuple[str, str, str], ...]) -> float | None:
    if not ratings:
        return None
    disagreement = sum(sum(a != b for a in item for b in item) for item in ratings)
    observed = disagreement / (6 * len(ratings))
    counts = {
        label: sum(item.count(label) for item in ratings)
        for label in ("leak", "no_leak", "uncertain")
    }
    size = sum(counts.values())
    if size != len(ratings) * 3:
        raise ValueError("unrecognized rating")
    expected = 1 - sum(count * (count - 1) for count in counts.values()) / (size * (size - 1))
    return None if expected == 0 else 1 - observed / expected
