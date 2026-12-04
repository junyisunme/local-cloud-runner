"""Small isolated project for the Batch C foreground/background acceptance."""


def summarize_counts(rows):
    """Aggregate rows into label -> count.

    rows is a list of dicts with a ``label`` key. Empty/None labels are
    skipped. The result is a dict sorted by label.
    """
    counts = {}
    for row in rows:
        label = row.get("label")
        counts[label] = counts.get(label, 0) + 1
    return dict(sorted(counts.items()))
