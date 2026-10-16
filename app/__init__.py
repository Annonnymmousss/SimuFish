"""SimuFish — multi-agent scenario simulator with a persistent memory layer.

Layering rule (PRD 12.1): inner layers never import outer ones. The allowed
direction is api/workers -> services -> agents -> memory -> llm -> infra -> core -> domain.
Enforced by `lint-imports` (import-linter) and tests/unit/test_layering.py.
"""

__version__ = "0.1.0"
