"""Stage 6a: the always-on runtime.

A scheduler turns due timers into events, and one worker, holding the lease, runs pending
events in batches. Everything is in `state.db`, and every change is in `raw_log`.
"""
