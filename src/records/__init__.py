"""Saved runs. The recorder, a separate container, writes one `RunRecord` per run.

The bug finder never imports this package: what it hands over is a `FinishedRun`, and only the
recorder decides that a run gave no answer.
"""
