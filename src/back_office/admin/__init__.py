"""The admin page: a local, read-only view of tasks and logs, plus recorded decisions.

Nothing in this package may import the model adapter, so the page cannot call Ollama or touch
the GPU. `tests/test_admin_isolation.py` proves it.
"""
