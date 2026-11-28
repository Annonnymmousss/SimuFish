# Persona behavior benchmark

Status: partial report; five-round trait smoke is unverified.

Manifest: `a114eaf4a33f860d68ce87cf021f595d1d81901d1ae3e302f13131a17b942054`. Ten personas, eight archetypes, five paired scenarios.

The main benchmark holds profiles, retrieved observations, costs, risks, balances and client seeds fixed. Both arms use neutral framing; only source-aware packing changes. All synthetic facts and individual outputs are retained in the JSON report.

| arm | valid model responses / 50 | source shortfalls | favorable opportunities deferred | wait rate (valid) | judge mean, all returned actions | judge mean, model only |
|---|---:|---:|---:|---:|---:|---:|
| baseline | 49/50 | 20 | 0/7 | 0.46938775510204084 | 4.74 | 4.775510204081633 |
| source_aware | 47/50 | 0 | 0/15 | 0.0425531914893617 | 4.86 | 4.914893617021277 |

Favorable deferrals count wait/pass only with enough eligible evidence sources and a risk-permitted active option on favorable cases for commercial/customer/influencer roles. Legitimate negative decisions and regulatory no-action are not assumed conservative. Provider/validation fallbacks are excluded from behavioral rates and shown separately.

## Decisions and ratings

| arm | action counts (valid) | ratings by evidence direction | sources, including failures |
|---|---|---|---|
| baseline | {'buy': 3, 'churn': 1, 'escalate_to_legal': 1, 'invest': 2, 'launch_feature': 3, 'no_action': 2, 'pass': 2, 'price_change': 1, 'publish_story': 4, 'trial': 4, 'wait': 23, 'warning': 3} | {'positive': [], 'negative': [], 'mixed': [], 'unknown': []} | {'model': 45, 'provider_error': 1, 'repair': 4} |
| source_aware | {'buy': 8, 'campaign': 3, 'churn': 2, 'criticise': 1, 'escalate_to_legal': 1, 'invest': 2, 'launch_feature': 2, 'no_action': 2, 'pass': 3, 'price_change': 2, 'publish_story': 5, 'review': 3, 'trial': 8, 'wait': 2, 'warning': 3} | {'positive': [5, 4], 'negative': [], 'mixed': [3], 'unknown': []} | {'model': 44, 'repair': 3, 'provider_error': 3} |

Expected rating direction is >=4 on verified strong positive performance and <=2 on verified serious failure, when the model chooses a review. No uniform action/rating spread is assumed and no missing review is filled with a midpoint.

## Optional decision-framing ablation

The influencer receives the same two-source packed evidence, facts, resources and seed; only the forced-choice/stake/full-scale prompt differs. This five-case comparison is descriptive. Framing remains opt-in; it does not bypass evidence or risk guards.

| case | neutral action | neutral source | framed action | framed source | comparable |
|---|---|---|---|---|---|
| verified_growth | review | model | review | model | True |
| verified_failure | criticise | model | criticise | model | True |
| mixed_tradeoff | review | model | review | model | True |
| strong_recovery | review | model | review | model | True |
| unverified_claim | wait | provider_error | criticise | model | False |

## Clustering and statistical limits

**baseline:** native ARI -0.056; intent ARI -0.056; Holm-rejected pairs 0/45.
Native omnibus: {'js_divergence': 2.023034713555746, 'p': 0.0005}; intent omnibus: {'js_divergence': 1.6139215141407388, 'p': 0.0005}. Complete scenarios: ['verified_failure', 'mixed_tradeoff', 'strong_recovery', 'unverified_claim'].

| persona | native cluster | intent cluster |
|---|---:|---:|
| customer_smb_1 | 0 | 0 |
| customer_enterprise_1 | 1 | 1 |
| incumbent_1 | 2 | 2 |
| investor_1 | 3 | 3 |
| influencer_1 | 4 | 4 |
| regulator_1 | 5 | 5 |
| journalist_1 | 6 | 6 |
| startup_1 | 4 | 4 |
| customer_smb_2 | 4 | 4 |
| customer_enterprise_2 | 7 | 7 |

**source_aware:** native ARI 0.366; intent ARI 0.477; Holm-rejected pairs 0/45.
Native omnibus: {'js_divergence': 2.521928094887363, 'p': 0.002}; intent omnibus: {'js_divergence': 1.55887184844536, 'p': 0.023}. Complete scenarios: ['verified_growth', 'mixed_tradeoff'].

| persona | native cluster | intent cluster |
|---|---:|---:|
| customer_smb_1 | 0 | 0 |
| customer_enterprise_1 | 1 | 1 |
| incumbent_1 | 2 | 2 |
| investor_1 | 3 | 3 |
| influencer_1 | 4 | 4 |
| regulator_1 | 5 | 5 |
| journalist_1 | 6 | 4 |
| startup_1 | 7 | 6 |
| customer_smb_2 | 0 | 0 |
| customer_enterprise_2 | 0 | 7 |

Clustering uses average-link agglomeration with Jensen-Shannon distance and medoid representatives, k=8 declared before observing outputs. ARI is descriptive fit to archetypes on this sample, not held-out classification accuracy. Permutations exchange persona labels within matched scenarios; pairwise swaps preserve matched cases and enumerate all swaps for up to 12 pairs. Larger paired tests and omnibus use 1,999 Monte Carlo draws with +1 correction. Holm familywise alpha=0.05.

## Reflection and core-memory intervention

Core changed for 7/10 personas. Comparable pairs: 10; changed actions: 1. Structured payload changes: 1. Pooled intent comparison: {'distance': 0.0, 'p': 1.0, 'draws': 1024, 'exact': True}.

| persona | core edited | comparable | action before | action after |
|---|---|---|---|---|
| customer_smb_1 | True | True | trial | trial |
| customer_enterprise_1 | True | True | trial | trial |
| incumbent_1 | True | True | price_change | launch_feature |
| investor_1 | False | True | pass | pass |
| influencer_1 | True | True | review | review |
| regulator_1 | True | True | warning | warning |
| journalist_1 | False | True | publish_story | publish_story |
| startup_1 | True | True | campaign | campaign |
| customer_smb_2 | True | True | trial | trial |
| customer_enterprise_2 | False | True | trial | trial |

Actual reflection synthesis and grounded edit planning use historical failure observations; present mixed-case retrieval is held fixed. An edit is not assumed to change an action. Full core texts, edits and cited reflections are retained.

Unchanged-core seed-92 control: 0 action changes among 10 comparable repeats. A single core-edit difference is not automatically a causal effect beyond model variation.
Structured payload changes in that control: 1. Payload comparisons include action type, target, amounts and ratings; prose and citation changes are excluded.

## Five-round trait intervention

Unverified: no complete smoke recording is available. Provider-error waits are not behavioral observations. Resume with `make eval-personas ARGS='--mode cache_first --stage smoke'`, then regenerate the full report with `make eval-personas ARGS='--stage report'`.

## Judge and operational cost

Constructed controls: {'accuracy': 1.0, 'method': 'constructed controls, not independent human agreement', 'negative_accuracy': 1.0, 'passed': True, 'position_consistency': 1.0, 'positive_accuracy': 1.0}. Adherence target >=4: True.

| stage | calls | cache hits | response tokens | notional USD |
|---|---:|---:|---:|---:|
| calibration | 2 | 2 | 6260 | 0.000000 |
| decisions | 106 | 49 | 215970 | 0.015537 |
| framing | 5 | 0 | 11993 | 0.001885 |
| judge | 22 | 22 | 71795 | 0.000000 |
| reflection | 62 | 44 | 77330 | 0.005493 |
| report_partial | 0 | 0 | 0 | 0.000000 |
| smoke | 11 | 0 | 17647 | 0.002479 |

Failure usage may be unavailable and is not guessed. Replays consume no provider tokens. Response recordings and outcome-only availability failures have distinct records.

## Limitations

- Five fixed scenarios per persona; low power for 45 Holm-corrected pairwise tests. No post-hoc increase of alpha or label changes.
- Native-action clustering is confounded by archetype-specific affordances; intent clustering is descriptive and also constrained by available actions.
- Omnibus tests reject identical population distributions; they cannot establish that all ten personas are pairwise distinct.
- Complete-scenario omnibus excludes a scenario if any persona lacks a valid model completion; coverage is reported. Failure counts remain in operational metrics.
- Reflection uses the real reflection graph and grounded core-edit planner with controlled in-memory storage, not a SQL persistence benchmark.
- The current five-round smoke resolves real code effects in memory; it is not the Phase-10 scheduler or an equilibrium simulation.
- Constructed judge controls are not independent human validation.
