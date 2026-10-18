"""LangGraph definitions: state, reducers, nodes, edges, checkpointer wiring.

The rule every node in this package follows: **one responsibility each**. Calling
a model, validating what came back, and deciding where to go next are three
nodes, not one. It costs a few lines of wiring and buys three things that matter
once a run is 20 rounds long — each step is separately visible in a trace, each is
separately testable, and a crash resumes at the step that failed rather than
redoing the whole turn.
"""
