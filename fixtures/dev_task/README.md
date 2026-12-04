# Batch C development task

`stats.py` currently counts empty/None/missing labels. The requirement is to
skip empty/None labels and keep the rest of the API unchanged. The independent
tests in `test_stats.py` are the acceptance criterion.
