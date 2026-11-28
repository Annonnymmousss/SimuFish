"""Descriptive population scorecard with conditional statistical diagnostics."""

from __future__ import annotations

from collections import Counter
from decimal import Decimal
from itertools import combinations
from statistics import mean
from typing import Any

from app.agents.prompts import PromptRegistry
from app.domain.persona_eval import (
    adjusted_rand,
    distribution,
    holm,
    medoid_clusters,
    omnibus,
    paired_permutation,
)

from tests.evals.persona_benchmark import CASES, INTENTS, profiles

VALID = {"model", "repair"}


def decision_payload(action: dict[str, Any]) -> dict[str, Any]:
    """Compare amounts/ratings/targets without treating prose rewrites as effects."""
    payload = {
        key: value for key, value in action.items() if key not in {"reason", "content", "citations"}
    }
    for key in ("amount", "new_price", "spend"):
        if key in payload:
            payload[key] = Decimal(str(payload[key]))
    return payload


def analyze_smoke(smoke: list[dict[str, Any]]) -> dict[str, Any]:
    if len(smoke) != 2:
        raise ValueError("smoke stage incomplete")
    if any(r["source"] == "provider_error" for arm in smoke for r in arm["rounds"]):
        raise ValueError("provider outages cannot verify a behavioral smoke")
    if [s["risk_tolerance"] for s in smoke] != [0.05, 0.95]:
        raise ValueError("trait smoke requires the declared risk-tolerance arms")
    smoke_profiles = []
    for arm in smoke:
        profile = {**arm["profile"], "traits": dict(arm["profile"]["traits"])}
        if profile["traits"].pop("risk_tolerance") != arm["risk_tolerance"]:
            raise ValueError("trait smoke profile does not match its declared arm")
        if profile["traits"]["patience"] != 0:
            raise ValueError("trait smoke must keep patience fixed at zero")
        smoke_profiles.append(profile)
    if smoke_profiles[0] != smoke_profiles[1]:
        raise ValueError("trait smoke changed more than risk tolerance")
    if any(len(arm["rounds"]) != 5 for arm in smoke):
        raise ValueError("smoke must resolve five rounds per arm")
    investments = [
        sum(r["action"]["action"] == "invest" and r["accepted"] for r in arm["rounds"])
        for arm in smoke
    ]
    smoke_pass = (
        investments[0] != investments[1]
        and smoke[0]["balances"] != smoke[1]["balances"]
        and all(r["accepted"] and r["source"] in VALID for arm in smoke for r in arm["rounds"])
    )
    return {"investments": investments, "passed": smoke_pass, "verified": True}


def analyze(report: dict[str, Any], *, allow_pending_smoke: bool = False) -> dict[str, Any]:
    stages = report["stages"]
    samples = stages["decisions"]
    expected = {
        (p.agent_id, c.id, arm)
        for p in profiles()
        for c in CASES
        for arm in ("baseline", "source_aware")
    }
    keys = [(s["agent_id"], s["case"], s["arm"]) for s in samples]
    if set(keys) != expected or len(keys) != len(expected):
        raise ValueError("population report needs exactly the declared 100 paired samples")
    if any(not s["admitted"] for s in samples):
        raise ValueError("unadmitted final action in scorecard")
    if len(stages["reflection"]) != 10 or (
        len(stages.get("smoke", [])) != 2 and not (allow_pending_smoke and not stages.get("smoke"))
    ):
        raise ValueError("reflection or smoke stage incomplete")
    judge = stages["judge"]
    if judge["prompt_version"] != PromptRegistry().get("judge.persona_adherence").version:
        raise ValueError("judge assessments belong to an outdated rubric")
    calibrated = judge["calibration"]["passed"]
    grades = {g["id"]: g["score"] for g in judge["grades"]}
    if calibrated and (
        len(grades) != len(samples)
        or set(grades) != {f"sample_{i:03}" for i in range(len(samples))}
    ):
        raise ValueError("calibrated judge must grade every sample")
    rows = dict(zip(keys, samples, strict=True))
    for p in profiles():
        for c in CASES:
            before = rows[p.agent_id, c.id, "baseline"]
            after = rows[p.agent_id, c.id, "source_aware"]
            if any(before[k] != after[k] for k in ("profile", "facts", "risk", "core")):
                raise ValueError("packing comparison changed persona, facts, risk or core")
    arms: dict[str, dict[str, Any]] = {}
    diagnostics: dict[str, dict[str, Any]] = {}
    labels = sorted({s["action"]["action"] for s in samples})
    roster = profiles()
    for arm in ("baseline", "source_aware"):
        selected = [s for s in samples if s["arm"] == arm]
        valid = [s for s in selected if s["source"] in VALID]
        opportunities = [
            s
            for s in valid
            if s["direction"] == "positive"
            and s["archetype"]
            in {
                "customer_smb",
                "customer_enterprise",
                "investor",
                "startup",
                "incumbent",
                "influencer",
            }
            and len(s["packing"]["credible_sources"]) >= s["packing"]["minimum_sources"]
            and any(
                action not in {"wait", "pass", "no_action", "churn"}
                and risk <= s["profile"]["traits"]["risk_tolerance"]
                for action, risk in s["risk"].items()
            )
        ]
        missed = [s for s in opportunities if s["action"]["action"] in {"wait", "pass"}]
        ratings = [s["action"]["rating"] for s in valid if s["action"]["action"] == "review"]
        indices = [i for i, s in enumerate(samples) if s["arm"] == arm]
        arms[arm] = {
            "n": len(selected),
            "valid_model_responses": len(valid),
            "sources": dict(Counter(s["source"] for s in selected)),
            "packing_source_shortfalls": sum(
                len(s["packing"]["credible_sources"]) < s["packing"]["minimum_sources"]
                for s in selected
            ),
            "action_counts": dict(sorted(Counter(s["action"]["action"] for s in valid).items())),
            "intent_counts": dict(sorted(Counter(s["intent"] for s in valid).items())),
            "opportunities": len(opportunities),
            "missed_opportunities": len(missed),
            "miss_rate": len(missed) / len(opportunities) if opportunities else None,
            "wait_rate_valid": sum(s["action"]["action"] == "wait" for s in valid) / len(valid)
            if valid
            else None,
            "rating_counts": dict(sorted(Counter(ratings).items())),
            "ratings_by_direction": {
                direction: [
                    s["action"]["rating"]
                    for s in valid
                    if s["action"]["action"] == "review" and s["direction"] == direction
                ]
                for direction in ("positive", "negative", "mixed", "unknown")
            },
            "adherence_mean_all": mean(grades[f"sample_{i:03}"] for i in indices)
            if calibrated
            else None,
            "adherence_mean_model": mean(
                grades[f"sample_{i:03}"] for i in indices if samples[i]["source"] in VALID
            )
            if calibrated and valid
            else None,
        }
        available_cases = [
            c.id
            for c in CASES
            if all(rows[p.agent_id, c.id, arm]["source"] in VALID for p in roster)
        ]
        vectors = [
            distribution(
                [s["action"]["action"] for s in valid if s["agent_id"] == p.agent_id], labels
            )
            for p in roster
        ]
        intent_vectors = [
            distribution([s["intent"] for s in valid if s["agent_id"] == p.agent_id], INTENTS)
            for p in roster
        ]
        native = medoid_clusters(vectors, k=8)
        intents = medoid_clusters(intent_vectors, k=8)
        role_labels = [p.archetype for p in roster]
        native["archetype_adjusted_rand"] = adjusted_rand(role_labels, native["assignments"])
        intents["archetype_adjusted_rand"] = adjusted_rand(role_labels, intents["assignments"])
        pairwise: list[dict[str, Any]] = []
        for a, b in combinations(roster, 2):
            matched = [
                c.id
                for c in CASES
                if all(rows[p.agent_id, c.id, arm]["source"] in VALID for p in (a, b))
            ]
            left = [rows[a.agent_id, c, arm]["action"]["action"] for c in matched]
            right = [rows[b.agent_id, c, arm]["action"]["action"] for c in matched]
            test = (
                paired_permutation(left, right, labels) if matched else {"distance": None, "p": 1.0}
            )
            pairwise.append({"a": a.agent_id, "b": b.agent_id, "n_pairs": len(matched), **test})
        for pair, rejected in zip(pairwise, holm([v["p"] for v in pairwise]), strict=True):
            pair["holm_reject"] = rejected
        diagnostics[arm] = {
            "persona_order": [p.agent_id for p in roster],
            "labels": labels,
            "vectors": vectors,
            "native_clusters": native,
            "intent_vectors": intent_vectors,
            "intent_clusters": intents,
            "complete_scenarios": available_cases,
            "pairwise": pairwise,
            "holm_rejected_pairs": sum(p["holm_reject"] for p in pairwise),
            "omnibus_native": omnibus(
                [
                    [rows[p.agent_id, c, arm]["action"]["action"] for c in available_cases]
                    for p in roster
                ],
                labels,
            )
            if available_cases
            else None,
            "omnibus_intent": omnibus(
                [[rows[p.agent_id, c, arm]["intent"] for c in available_cases] for p in roster],
                INTENTS,
            )
            if available_cases
            else None,
        }
    reflection = []
    for item in stages["reflection"]:
        before = rows[item["agent_id"], "mixed_tradeoff", "source_aware"]
        after = item["sample"]
        repeat = item["unchanged_core_repeat"]
        is_comparable = before["source"] in VALID and after["source"] in VALID
        if (
            before["core"] != item["before"]
            or after["core"] != item["after"]
            or repeat["core"] != item["before"]
            or before["facts"] != after["facts"]
            or before["profile"] != after["profile"]
            or before["facts"] != repeat["facts"]
            or before["profile"] != repeat["profile"]
            or before["risk"] != after["risk"]
            or before["risk"] != repeat["risk"]
        ):
            raise ValueError("core comparison changed current evidence or persona")
        reflection.append(
            {
                "agent_id": item["agent_id"],
                "core_changed": item["changed"],
                "comparable": is_comparable,
                "before": before["action"]["action"],
                "after": after["action"]["action"],
                "changed_action": is_comparable
                and before["action"]["action"] != after["action"]["action"],
                "changed_payload": is_comparable
                and decision_payload(before["action"]) != decision_payload(after["action"]),
                "before_intent": before["intent"],
                "after_intent": after["intent"],
                "repeat_comparable": before["source"] in VALID and repeat["source"] in VALID,
                "repeat_changed_action": before["action"]["action"] != repeat["action"]["action"],
                "repeat_changed_payload": decision_payload(before["action"])
                != decision_payload(repeat["action"]),
                "repeat_action": repeat["action"]["action"],
            }
        )
    comparable = [r for r in reflection if r["comparable"]]
    core_stats = (
        paired_permutation(
            [r["before_intent"] for r in comparable],
            [r["after_intent"] for r in comparable],
            INTENTS,
        )
        if comparable
        else None
    )
    smoke = stages.get("smoke", [])
    smoke_result = (
        analyze_smoke(smoke) if smoke else {"investments": None, "passed": False, "verified": False}
    )
    framing = []
    for item in stages["framing"]:
        neutral = rows[item["agent_id"], item["case"], "source_aware"]
        if (
            neutral["profile"] != item["profile"]
            or neutral["facts"] != item["facts"]
            or neutral["packing"] != item["packing"]
        ):
            raise ValueError("framing ablation changed facts, profile or source packing")
        framing.append(
            {
                "case": item["case"],
                "neutral": neutral["action"],
                "neutral_source": neutral["source"],
                "framed": item["action"],
                "source": item["source"],
                "comparable": neutral["source"] in VALID and item["source"] in VALID,
            }
        )
    return {
        "framing_ablation": framing,
        "arms": arms,
        "distinctiveness": diagnostics,
        "reflection": {
            "rows": reflection,
            "changed_cores": sum(r["core_changed"] for r in reflection),
            "comparable": len(comparable),
            "changed_actions": sum(r["changed_action"] for r in reflection),
            "changed_payloads": sum(r["changed_payload"] for r in comparable),
            "repeat_comparable": sum(r["repeat_comparable"] for r in reflection),
            "repeat_changes": sum(
                r["repeat_changed_action"] for r in reflection if r["repeat_comparable"]
            ),
            "repeat_payload_changes": sum(
                r["repeat_changed_payload"] for r in reflection if r["repeat_comparable"]
            ),
            "intent_test": core_stats,
        },
        "smoke": smoke_result,
        "judge_validated": calibrated,
        "target_adherence": 4.0,
        "adherence_target_met": calibrated and arms["source_aware"]["adherence_mean_all"] >= 4,
        "all_10_pairwise_distinct": diagnostics["source_aware"]["holm_rejected_pairs"] == 45,
        "limitations": [
            (
                "Five fixed scenarios per persona; low power for 45 Holm-corrected"
                " pairwise tests. No post-hoc increase of alpha or label changes."
            ),
            (
                "Native-action clustering is confounded by archetype-specific "
                "affordances; intent clustering is descriptive and also "
                "constrained by available actions."
            ),
            (
                "Omnibus tests reject identical population distributions; they "
                "cannot establish that all ten personas are pairwise distinct."
            ),
            (
                "Complete-scenario omnibus excludes a scenario if any persona "
                "lacks a valid model completion; coverage is reported. Failure "
                "counts remain in operational metrics."
            ),
            (
                "Reflection uses the real reflection graph and grounded core-edit "
                "planner with controlled in-memory storage, not a SQL persistence "
                "benchmark."
            ),
            (
                "The current five-round smoke resolves real code effects in "
                "memory; it is not the Phase-10 scheduler or an equilibrium "
                "simulation."
            ),
            "Constructed judge controls are not independent human validation.",
        ],
    }


def render(report: dict[str, Any]) -> str:
    a = report["analysis"]
    lines = [
        "# Persona behavior benchmark",
        "",
        (
            "Status: measurements complete."
            if a["smoke"]["verified"]
            else "Status: partial report; five-round trait smoke is unverified."
        ),
        "",
        f"Manifest: `{report['manifest']['sha256']}`. "
        "Ten personas, eight archetypes, five paired scenarios.",
        "",
        (
            "The main benchmark holds profiles, retrieved observations, costs, risks, balances "
            "and client seeds fixed. Both arms use neutral framing; only source-aware packing "
            "changes. All synthetic facts and individual outputs are retained "
            "in the JSON report."
        ),
        "",
        (
            "| arm | valid model responses / 50 | source shortfalls | favorable opportunities "
            "deferred | wait rate (valid) | judge mean, all returned actions | "
            "judge mean, model only |"
        ),
        "|---|---:|---:|---:|---:|---:|---:|",
    ]
    for arm, v in a["arms"].items():
        lines.append(
            f"| {arm} | {v['valid_model_responses']}/50 | "
            f"{v['packing_source_shortfalls']} | "
            f"{v['missed_opportunities']}/{v['opportunities']} | {v['wait_rate_valid']} | "
            f"{v['adherence_mean_all']} | {v['adherence_mean_model']} |"
        )
    lines += [
        "",
        (
            "Favorable deferrals count wait/pass only with enough eligible evidence sources and "
            "a risk-permitted active option on favorable cases for "
            "commercial/customer/influencer roles. Legitimate negative "
            "decisions and regulatory no-action are not assumed conservative. "
            "Provider/validation fallbacks are excluded from behavioral rates "
            "and shown separately."
        ),
        "",
        "## Decisions and ratings",
        "",
        (
            "| arm | action counts (valid) | ratings by evidence direction | "
            "sources, including failures |"
        ),
        "|---|---|---|---|",
    ]
    for arm, v in a["arms"].items():
        lines.append(
            f"| {arm} | {v['action_counts']} | {v['ratings_by_direction']} | {v['sources']} |"
        )
    lines += [
        "",
        (
            "Expected rating direction is >=4 on verified strong positive "
            "performance and <=2 on verified serious failure, when the model "
            "chooses a review. No uniform action/rating spread is assumed and "
            "no missing review is filled with a midpoint."
        ),
        "",
        "## Optional decision-framing ablation",
        "",
        "The influencer receives the same two-source packed evidence, facts, resources and seed; "
        "only the forced-choice/stake/full-scale prompt differs. This five-case comparison is "
        "descriptive. Framing remains opt-in; it does not bypass evidence or risk guards.",
        "",
        "| case | neutral action | neutral source | framed action | framed source | comparable |",
        "|---|---|---|---|---|---|",
        *[
            f"| {r['case']} | {r['neutral']['action']} | {r['neutral_source']} | "
            f"{r['framed']['action']} | {r['source']} | {r['comparable']} |"
            for r in a["framing_ablation"]
        ],
        "",
        "## Clustering and statistical limits",
        "",
    ]
    for arm, d in a["distinctiveness"].items():
        lines += [
            f"**{arm}:** native ARI {d['native_clusters']['archetype_adjusted_rand']:.3f}; "
            f"intent ARI {d['intent_clusters']['archetype_adjusted_rand']:.3f}; "
            f"Holm-rejected pairs {d['holm_rejected_pairs']}/45.",
            f"Native omnibus: {d['omnibus_native']}; intent omnibus: {d['omnibus_intent']}. "
            f"Complete scenarios: {d['complete_scenarios']}.",
            "",
            "| persona | native cluster | intent cluster |",
            "|---|---:|---:|",
        ]
        for i, p in enumerate(d["persona_order"]):
            lines.append(
                f"| {p} | {d['native_clusters']['assignments'][i]} | "
                f"{d['intent_clusters']['assignments'][i]} |"
            )
        lines += [""]
    lines += [
        (
            "Clustering uses average-link agglomeration with Jensen-Shannon "
            "distance and medoid representatives, k=8 declared before "
            "observing outputs. ARI is descriptive fit to archetypes on this "
            "sample, not held-out classification accuracy. Permutations "
            "exchange persona labels within matched scenarios; pairwise swaps "
            "preserve matched cases and enumerate all swaps for up to 12 pairs. "
            "Larger paired tests and omnibus use 1,999 Monte Carlo draws with +1 correction. Holm "
            "familywise alpha=0.05."
        ),
        "",
        "## Reflection and core-memory intervention",
        "",
        f"Core changed for {a['reflection']['changed_cores']}/10 personas. "
        f"Comparable pairs: {a['reflection']['comparable']}; "
        f"changed actions: {a['reflection']['changed_actions']}. "
        f"Structured payload changes: {a['reflection']['changed_payloads']}. "
        f"Pooled intent comparison: {a['reflection']['intent_test']}.",
        "",
        "| persona | core edited | comparable | action before | action after |",
        "|---|---|---|---|---|",
    ]
    for r in a["reflection"]["rows"]:
        lines.append(
            f"| {r['agent_id']} | {r['core_changed']} | {r['comparable']} | "
            f"{r['before']} | {r['after']} |"
        )
    lines += [
        "",
        (
            "Actual reflection synthesis and grounded edit planning use "
            "historical failure observations; present mixed-case retrieval is "
            "held fixed. An edit is not assumed to change an action. Full core"
            " texts, edits and cited reflections are retained."
        ),
        "",
        f"Unchanged-core seed-92 control: {a['reflection']['repeat_changes']} action changes "
        f"among {a['reflection']['repeat_comparable']} comparable repeats. A single "
        "core-edit difference is not automatically a causal effect beyond model variation.",
        f"Structured payload changes in that control: {a['reflection']['repeat_payload_changes']}. "
        "Payload comparisons include action type, target, amounts and ratings; prose and "
        "citation changes are excluded.",
        "",
        "## Five-round trait intervention",
        "",
        (
            f"Risk tolerance .05 versus .95: accepted investments {a['smoke']['investments']}; "
            f"resolved-action/balance change gate: {a['smoke']['passed']}. "
            "Only risk tolerance differs; patience is zero in both arms. Actual code "
            "resolution debits and transfers funds."
            if a["smoke"]["verified"]
            else "Unverified: no complete smoke recording is available. Provider-error "
            "waits are not behavioral observations. Resume with `make eval-personas "
            "ARGS='--mode cache_first --stage smoke'`, then regenerate the full report "
            "with `make eval-personas ARGS='--stage report'`."
        ),
        "",
        "## Judge and operational cost",
        "",
        f"Constructed controls: {report['stages']['judge']['calibration']}. "
        f"Adherence target >=4: {a['adherence_target_met']}.",
        "",
        "| stage | calls | cache hits | response tokens | notional USD |",
        "|---|---:|---:|---:|---:|",
    ]
    for stage, cost in report["costs"].items():
        lines.append(
            f"| {stage} | {cost['calls']} | {cost['cache_hits']} | "
            f"{cost['tokens']} | {cost['cost_usd']:.6f} |"
        )
    lines += [
        "",
        (
            "Failure usage may be unavailable and is not guessed. Replays "
            "consume no provider tokens. Response recordings and outcome-only "
            "availability failures have distinct records."
        ),
        "",
        "## Limitations",
        "",
    ]
    lines += [f"- {limit}" for limit in a["limitations"]]
    return "\n".join(lines) + "\n"
