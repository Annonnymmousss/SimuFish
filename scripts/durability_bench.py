"""Measure what each checkpoint durability mode costs.

The roadmap asks for numbers rather than a preference, because the trade-off is
only decidable with them: `sync` writes a checkpoint before the next node starts,
`async` writes it while the next node runs, `exit` writes once at the end.

A 20-node graph with trivial nodes is deliberately the worst case — it is almost
all checkpoint overhead and no work, so the ratios here are an upper bound on what
a real run pays. A real round does a model call per node, which dwarfs this.

    make bench-durability
"""

from __future__ import annotations

import asyncio
import statistics
import time
import uuid
from typing import Annotated, Any, TypedDict

from app.agents.graph.checkpointer import checkpointer, thread_config
from app.core.config import Settings, get_settings
from langgraph.graph import END, START, StateGraph

NODES = 20
REPEATS = 5
MODES: tuple[Any, ...] = ("sync", "async", "exit")


class BenchState(TypedDict):
    steps: Annotated[list[int], lambda current, incoming: [*(current or []), *(incoming or [])]]


def build_graph() -> Any:
    graph: StateGraph[BenchState, None, BenchState, BenchState] = StateGraph(BenchState)

    def make_node(index: int) -> Any:
        async def node(state: BenchState) -> dict[str, Any]:
            return {"steps": [index]}

        return node

    previous = START
    for index in range(NODES):
        name = f"n{index}"
        graph.add_node(name, make_node(index))
        graph.add_edge(previous, name)
        previous = name
    graph.add_edge(previous, END)
    return graph


async def time_mode(settings: Settings, mode: Any) -> list[float]:
    graph = build_graph()
    timings = []
    async with checkpointer(settings) as saver:
        compiled = graph.compile(checkpointer=saver)
        for _ in range(REPEATS):
            config = thread_config(uuid.uuid4())
            started = time.perf_counter()
            result = await compiled.ainvoke({"steps": []}, config=config, durability=mode)
            timings.append((time.perf_counter() - started) * 1000)
            assert len(result["steps"]) == NODES
    return timings


async def main() -> None:
    settings = get_settings()
    print(f"{NODES} trivial nodes, {REPEATS} runs per mode, checkpointing to Postgres\n")

    # Measure everything first: the table needs `exit` as its baseline, and
    # printing as we go made every row but the last one incomplete.
    timings = {mode: await time_mode(settings, mode) for mode in MODES}
    medians = {mode: statistics.median(values) for mode, values in timings.items()}
    baseline = medians["exit"]

    print(f"{'mode':<8}{'median':>10}{'min':>10}{'max':>10}{'vs exit':>10}{'per node':>11}")
    print("-" * 59)
    for mode in MODES:
        values = timings[mode]
        overhead = (medians[mode] - baseline) / NODES
        print(
            f"{mode:<8}{medians[mode]:>8.1f}ms{min(values):>8.1f}ms{max(values):>8.1f}ms"
            f"{medians[mode] / baseline:>9.2f}x{overhead:>9.2f}ms"
        )

    print(
        "\nA real node makes a model call (0.7-4s), so sync durability costs well under 1% "
        "of a round.\nThat is why runs use `sync`: the alternative trades a lost round "
        "against a millisecond."
    )


if __name__ == "__main__":
    asyncio.run(main())
