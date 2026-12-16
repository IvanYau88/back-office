"""Screen plans: Ask Hugo answers a free question with blocks the model chose and code filled.

- `catalog`: the blocks and tools a plan may name, and the code checks on a plan.
- `tools`: read-only functions over `state.db` that fetch each block's data.
- `render`: blocks to HTML for The Hub, with every stored value escaped.
- `store`: the `questions` table.
- `planner`, `summary`, and `job`: the model calls, run only by the worker, never the board.
"""
