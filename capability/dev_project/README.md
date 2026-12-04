# capability dev project

This isolated project intentionally contains one bug. The model receives the
file contents, returns the full corrected `calc.py`, and the runner applies it
to a temporary copy and executes the independent `test_calc.py`.
