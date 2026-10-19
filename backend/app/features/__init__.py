"""Deterministic context features for ORB signals (Analyst Framework, steps 1-2).

Everything here is computed by code from point-in-time data and stored under
`data/research/` (never in the canonical bar store). The canonical ORB baseline, its data
and the M8 holdout are untouched: all bar reads go through the holdout-guarded access classes.
"""
