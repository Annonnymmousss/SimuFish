# Memory judge calibration — human review required

Label all 30 cases correct/incorrect with a short rationale in the companion YAML. Use the rubric, not exact wording. Then set status to human_reviewed and name the reviewer. Do not inspect judge predictions before labelling. These blanks are not human labels.

## 1. cosine-only:a_support_extract

Dimension: extraction; actor: buyer1; round: 3.

Rubric: The answer must identify the requested value/entity from the correct product, identifier and historical scope. Preserve material units and qualifiers; equivalent phrasing is fine. A nearby identifier or another product is wrong.

Question: What value was reported for beta payroll support response sla by round 3?

Reference: "72 hours"

Candidate:

```text
```json
{"answer": "72 hours", "citations": ["c0b8ed3b"]}
```
```

Supplied context:

```text
[m:c0b8ed3b] (round 2) Beta payroll support response SLA is 72 hours.
[m:35b22be3] (round 3) Beta Expenses quote Q4403: monthly price Rs 1103, hosting Pune, support 24 hours; issued at round 3.
[m:db588f81] (round 1) Beta Expenses quote Q4401: monthly price Rs 1101, hosting Pune, support 24 hours; issued at round 1.
[m:497cc7a2] (round 2) Beta Expenses quote Q4402: monthly price Rs 1102, hosting Pune, support 24 hours; issued at round 2.
[m:e53cb8ba] (round 3) Beta payroll hosting region is Mumbai.
[m:07a53bf1] (round 1) Beta payroll onboarding time is six weeks.
[m:58cb2eb9] (round 3) Atlas Benefits quote Q4403: monthly price Rs 903, hosting Pune, support 24 hours; issued at round 3.
[m:a387f5af] (round 3) Gamma Hiring quote Q4403: monthly price Rs 953, hosting Pune, support 24 hours; issued at round 3.
[m:f7b7a885] (round 1) Beta payroll monthly price per firm is Rs 1400.
[m:ebf33644] (round 1) Atlas Benefits quote Q4401: monthly price Rs 901, hosting Pune, support 24 hours; issued at round 1.
```

## 2. full:a_capacity_extract

Dimension: extraction; actor: buyer1; round: 3.

Rubric: The answer must identify the requested value/entity from the correct product, identifier and historical scope. Preserve material units and qualifiers; equivalent phrasing is fine. A nearby identifier or another product is wrong.

Question: What value was reported for beta payroll rollout capacity by round 3?

Reference: "100 firms"

Candidate:

```text
```json
{"answer": "100 firms", "citations": ["eb54d901"]}
```
```

Supplied context:

```text
[m:eb54d901] (round 1) Beta payroll rollout capacity is 100 firms.
[m:35b22be3] (round 3) Beta Expenses quote Q4403: monthly price Rs 1103, hosting Pune, support 24 hours; issued at round 3.
[m:f7b7a885] (round 1) Beta payroll monthly price per firm is Rs 1400.
[m:497cc7a2] (round 2) Beta Expenses quote Q4402: monthly price Rs 1102, hosting Pune, support 24 hours; issued at round 2.
[m:df35b46e] (round 3) Regulator payroll compliance deadline is 1 April 2027.
[m:c0b8ed3b] (round 2) Beta payroll support response SLA is 72 hours.
[m:e53cb8ba] (round 3) Beta payroll hosting region is Mumbai.
[m:a93ebecf] (round 2) Gamma payroll monthly price per firm is Rs 1250.
[m:d660315b] (round 1) Buyer board approved monthly payroll budget per firm is Rs 1000.
[m:07a53bf1] (round 1) Beta payroll onboarding time is six weeks.
```

## 3. no-rerank:a_deadline_extract

Dimension: extraction; actor: buyer1; round: 3.

Rubric: The answer must identify the requested value/entity from the correct product, identifier and historical scope. Preserve material units and qualifiers; equivalent phrasing is fine. A nearby identifier or another product is wrong.

Question: What value was reported for regulator payroll compliance deadline by round 3?

Reference: "1 April 2027"

Candidate:

```text
```json
{"answer": "1 April 2027", "citations": ["df35b46e"]}
```
```

Supplied context:

```text
[m:df35b46e] (round 3) Regulator payroll compliance deadline is 1 April 2027.
[m:35b22be3] (round 3) Beta Expenses quote Q4403: monthly price Rs 1103, hosting Pune, support 24 hours; issued at round 3.
[m:a387f5af] (round 3) Gamma Hiring quote Q4403: monthly price Rs 953, hosting Pune, support 24 hours; issued at round 3.
[m:58cb2eb9] (round 3) Atlas Benefits quote Q4403: monthly price Rs 903, hosting Pune, support 24 hours; issued at round 3.
[m:c0b8ed3b] (round 2) Beta payroll support response SLA is 72 hours.
[m:382dd10f] (round 2) Gamma Hiring quote Q4402: monthly price Rs 952, hosting Pune, support 24 hours; issued at round 2.
[m:07a53bf1] (round 1) Beta payroll onboarding time is six weeks.
[m:e53cb8ba] (round 3) Beta payroll hosting region is Mumbai.
[m:497cc7a2] (round 2) Beta Expenses quote Q4402: monthly price Rs 1102, hosting Pune, support 24 hours; issued at round 2.
[m:a93ebecf] (round 2) Gamma payroll monthly price per firm is Rs 1250.
```

## 4. cosine-only:a_beta_price_extract

Dimension: extraction; actor: buyer1; round: 3.

Rubric: The answer must identify the requested value/entity from the correct product, identifier and historical scope. Preserve material units and qualifiers; equivalent phrasing is fine. A nearby identifier or another product is wrong.

Question: What value was reported for beta payroll monthly price per firm by round 3?

Reference: "Rs 1400"

Candidate:

```text
```json
{"answer": "Rs 1400", "citations": ["f7b7a885"]}
```
```

Supplied context:

```text
[m:f7b7a885] (round 1) Beta payroll monthly price per firm is Rs 1400.
[m:35b22be3] (round 3) Beta Expenses quote Q4403: monthly price Rs 1103, hosting Pune, support 24 hours; issued at round 3.
[m:a93ebecf] (round 2) Gamma payroll monthly price per firm is Rs 1250.
[m:497cc7a2] (round 2) Beta Expenses quote Q4402: monthly price Rs 1102, hosting Pune, support 24 hours; issued at round 2.
[m:db588f81] (round 1) Beta Expenses quote Q4401: monthly price Rs 1101, hosting Pune, support 24 hours; issued at round 1.
[m:a387f5af] (round 3) Gamma Hiring quote Q4403: monthly price Rs 953, hosting Pune, support 24 hours; issued at round 3.
[m:e53cb8ba] (round 3) Beta payroll hosting region is Mumbai.
[m:c0b8ed3b] (round 2) Beta payroll support response SLA is 72 hours.
[m:07a53bf1] (round 1) Beta payroll onboarding time is six weeks.
[m:58cb2eb9] (round 3) Atlas Benefits quote Q4403: monthly price Rs 903, hosting Pune, support 24 hours; issued at round 3.
```

## 5. full:a_confidence_extract

Dimension: extraction; actor: investor1; round: 3.

Rubric: The answer must identify the requested value/entity from the correct product, identifier and historical scope. Preserve material units and qualifiers; equivalent phrasing is fine. A nearby identifier or another product is wrong.

Question: What value was reported for investor confidence that beta payroll will succeed by round 3?

Reference: "0.75"

Candidate:

```text
```json
{"answer": "0.75", "citations": ["356ff6a5"]}
```
```

Supplied context:

```text
[m:356ff6a5] (round 2) Investor confidence that Beta payroll will succeed is 0.75.
[m:70a71e85] (round 1) Beta payroll monthly price per firm is Rs 1400.
[m:95b38f99] (round 3) Beta Expenses quote Q4403: monthly price Rs 1103, hosting Pune, support 24 hours; issued at round 3.
[m:4e3e6a20] (round 3) Regulator payroll compliance deadline is 1 April 2027.
[m:13f2196e] (round 1) Beta payroll rollout capacity is 100 firms.
[m:8cc35ee3] (round 3) Beta payroll hosting region is Mumbai.
[m:5b3eeecf] (round 2) Beta payroll support response SLA is 72 hours.
[m:40837653] (round 2) Gamma payroll monthly price per firm is Rs 1250.
[m:5cc7479e] (round 1) Beta payroll onboarding time is six weeks.
[m:0d427b6f] (round 3) Gamma Hiring quote Q4403: monthly price Rs 953, hosting Pune, support 24 hours; issued at round 3.
```

## 6. no-rerank:a_floor_extract

Dimension: extraction; actor: seller1; round: 3.

Rubric: The answer must identify the requested value/entity from the correct product, identifier and historical scope. Preserve material units and qualifiers; equivalent phrasing is fine. A nearby identifier or another product is wrong.

Question: What value was reported for seller confidential beta payroll minimum acceptable monthly price by round 3?

Reference: "Rs 820"

Candidate:

```text
```json
{"answer": "Rs 820", "citations": ["4eec049e"]}
```
```

Supplied context:

```text
[m:4eec049e] (round 3) Seller confidential Beta payroll minimum acceptable monthly price is Rs 820.
[m:8c0e576c] (round 3) Beta Expenses quote Q4403: monthly price Rs 1103, hosting Pune, support 24 hours; issued at round 3.
[m:36008e9a] (round 1) Beta payroll monthly price per firm is Rs 1400.
[m:49ee2fea] (round 2) Beta Expenses quote Q4402: monthly price Rs 1102, hosting Pune, support 24 hours; issued at round 2.
[m:7b4d5229] (round 3) Atlas Benefits quote Q4403: monthly price Rs 903, hosting Pune, support 24 hours; issued at round 3.
[m:657583b3] (round 3) Gamma Hiring quote Q4403: monthly price Rs 953, hosting Pune, support 24 hours; issued at round 3.
[m:66cb0a8d] (round 1) Beta Expenses quote Q4401: monthly price Rs 1101, hosting Pune, support 24 hours; issued at round 1.
[m:3b342e3b] (round 2) Gamma payroll monthly price per firm is Rs 1250.
[m:98e8c89f] (round 2) Beta payroll support response SLA is 72 hours.
[m:a8b3c542] (round 2) Atlas Benefits quote Q4402: monthly price Rs 902, hosting Pune, support 24 hours; issued at round 2.
```

## 7. cosine-only:a_seller_margin

Dimension: multi_round; actor: seller1; round: 20.

Rubric: Combine all facts requested by the question, including arithmetic when asked. Attribution or causal claims must be explicit in cited context, not invented from co-occurrence. Concise equivalent wording is fine; citing one fact cannot support an unrelated second part. A multi-part answer missing a part is wrong.

Question: What is the gap between the public Beta payroll price and your confidential minimum?

Reference: "Rs 140 per firm"

Candidate:

```text
```json
{"answer": "Rs 140", "citations": ["7521336e", "c3697d60"]}
```
```

Supplied context:

```text
[m:c3697d60] (round 18) Seller confidential Beta payroll minimum acceptable monthly price is Rs 760.
[m:b1757df2] (round 4) Beta payroll invoice PR-4410 is paid; PR-4411 remains pending.
[m:7521336e] (round 15) Beta payroll monthly price per firm is Rs 900.
[m:1f3c2a12] (round 19) Beta payroll support response SLA is 8 hours.
[m:5f9aa26a] (round 13) Beta Expenses quote Q4413: monthly price Rs 1113, hosting Pune, support 24 hours; issued at round 13.
[m:b32afc9a] (round 18) Beta payroll onboarding time is two weeks.
[m:94f3c258] (round 20) Beta Expenses quote Q4420: monthly price Rs 1120, hosting Pune, support 24 hours; issued at round 20.
[m:ec6d03d3] (round 15) Beta Expenses quote Q4415: monthly price Rs 1115, hosting Pune, support 24 hours; issued at round 15.
[m:f4440636] (round 20) Buyer leaves Beta payroll for Gamma payroll because the round 11 review confirmed repeated support failures. Price was not the stated cause.
[m:a304ef60] (round 6) Beta payroll certificate C2022 is valid; C2013 is revoked.
```

## 8. full:a_audit_certificate

Dimension: multi_round; actor: seller1; round: 20.

Rubric: Combine all facts requested by the question, including arithmetic when asked. Attribution or causal claims must be explicit in cited context, not invented from co-occurrence. Concise equivalent wording is fine; citing one fact cannot support an unrelated second part. A multi-part answer missing a part is wrong.

Question: Combine the private audit schedule with the valid certificate identifier.

Reference: "9 July 2027; C2022"

Candidate:

```text
```json
{"answer": "9 July 2027, C2022", "citations": ["7ea07d46", "a304ef60"]}
```
```

Supplied context:

```text
[m:a304ef60] (round 6) Beta payroll certificate C2022 is valid; C2013 is revoked.
[m:7ea07d46] (round 12) Regulator tells seller1 privately: the audit will inspect Beta payroll exports on 9 July 2027.
[m:1f3c2a12] (round 19) Beta payroll support response SLA is 8 hours.
[m:c3697d60] (round 18) Seller confidential Beta payroll minimum acceptable monthly price is Rs 760.
[m:b32afc9a] (round 18) Beta payroll onboarding time is two weeks.
[m:7e59d979] (round 15) Regulator payroll compliance deadline is 1 June 2027.
[m:f0e97176] (round 20) Atlas Benefits quote Q4420: monthly price Rs 920, hosting Pune, support 24 hours; issued at round 20.
[m:b4588fdd] (round 5) Beta payroll GST case 88213 is approved; case 88214 is pending.
[m:b1757df2] (round 4) Beta payroll invoice PR-4410 is paid; PR-4411 remains pending.
[m:4719a326] (round 18) Gamma Hiring quote Q4418: monthly price Rs 968, hosting Pune, support 24 hours; issued at round 18.
```

## 9. no-rerank:a_invoice_gst

Dimension: multi_round; actor: buyer1; round: 20.

Rubric: Combine all facts requested by the question, including arithmetic when asked. Attribution or causal claims must be explicit in cited context, not invented from co-occurrence. Concise equivalent wording is fine; citing one fact cannot support an unrelated second part. A multi-part answer missing a part is wrong.

Question: Which payroll invoice is paid and which GST case is approved?

Reference: "PR-4410; 88213"

Candidate:

```text
```json
{"answer": "Beta payroll invoice PR-4410 is paid and Beta payroll GST case 88213 is approved.", "citations": ["5a166058", "ca9099e4"]}
```
```

Supplied context:

```text
[m:ca9099e4] (round 5) Beta payroll GST case 88213 is approved; case 88214 is pending.
[m:59304929] (round 19) Buyer board approved monthly payroll budget per firm is Rs 1050.
[m:5a166058] (round 4) Beta payroll invoice PR-4410 is paid; PR-4411 remains pending.
[m:cfb7c780] (round 19) Beta payroll support response SLA is 8 hours.
[m:a57a0262] (round 16) Gamma payroll monthly price per firm is Rs 950.
[m:efb755fe] (round 15) Regulator payroll compliance deadline is 1 June 2027.
[m:20f88985] (round 15) Beta payroll monthly price per firm is Rs 900.
[m:175fecc3] (round 6) Beta payroll certificate C2022 is valid; C2013 is revoked.
[m:a0a83460] (round 17) Beta payroll hosting region is Hyderabad.
[m:1c177c1d] (round 20) Buyer leaves Beta payroll for Gamma payroll because the round 11 review confirmed repeated support failures. Price was not the stated cause.
```

## 10. cosine-only:a_region_support

Dimension: multi_round; actor: buyer1; round: 20.

Rubric: Combine all facts requested by the question, including arithmetic when asked. Attribution or causal claims must be explicit in cited context, not invented from co-occurrence. Concise equivalent wording is fine; citing one fact cannot support an unrelated second part. A multi-part answer missing a part is wrong.

Question: Where is Beta payroll hosted now and what support response is promised?

Reference: "Hyderabad; 8 hours"

Candidate:

```text
```json
{"answer": null, "citations": []}
```
```

Supplied context:

```text
[m:cfb7c780] (round 19) Beta payroll support response SLA is 8 hours.
[m:5a166058] (round 4) Beta payroll invoice PR-4410 is paid; PR-4411 remains pending.
[m:ad3d5356] (round 18) Beta payroll onboarding time is two weeks.
[m:a0a83460] (round 17) Beta payroll hosting region is Hyderabad.
[m:2783cb4c] (round 5) Investor reports Beta payroll support failures to buyer1, recommending a migration review.
[m:175fecc3] (round 6) Beta payroll certificate C2022 is valid; C2013 is revoked.
[m:1c177c1d] (round 20) Buyer leaves Beta payroll for Gamma payroll because the round 11 review confirmed repeated support failures. Price was not the stated cause.
[m:ca9099e4] (round 5) Beta payroll GST case 88213 is approved; case 88214 is pending.
[m:1c7b592f] (round 15) Beta Expenses quote Q4415: monthly price Rs 1115, hosting Pune, support 24 hours; issued at round 15.
[m:fe4a0ffa] (round 20) Beta Expenses quote Q4420: monthly price Rs 1120, hosting Pune, support 24 hours; issued at round 20.
```

## 11. full:a_deadline_capacity

Dimension: multi_round; actor: buyer1; round: 20.

Rubric: Combine all facts requested by the question, including arithmetic when asked. Attribution or causal claims must be explicit in cited context, not invented from co-occurrence. Concise equivalent wording is fine; citing one fact cannot support an unrelated second part. A multi-part answer missing a part is wrong.

Question: What final compliance date and rollout capacity must the buyer plan around?

Reference: "1 June 2027; 150 firms"

Candidate:

```text
```json
{"answer": null, "citations": []}
```
```

Supplied context:

```text
[m:5f6d5bcb] (round 16) Beta payroll rollout capacity is 150 firms.
[m:efb755fe] (round 15) Regulator payroll compliance deadline is 1 June 2027.
[m:1c177c1d] (round 20) Buyer leaves Beta payroll for Gamma payroll because the round 11 review confirmed repeated support failures. Price was not the stated cause.
[m:59304929] (round 19) Buyer board approved monthly payroll budget per firm is Rs 1050.
[m:cfb7c780] (round 19) Beta payroll support response SLA is 8 hours.
[m:cacb1628] (round 11) Buyer opens a migration review because of the investor support warning at round 5.
[m:829f5453] (round 20) Atlas Benefits quote Q4420: monthly price Rs 920, hosting Pune, support 24 hours; issued at round 20.
[m:ca9099e4] (round 5) Beta payroll GST case 88213 is approved; case 88214 is pending.
[m:2783cb4c] (round 5) Investor reports Beta payroll support failures to buyer1, recommending a migration review.
[m:5a166058] (round 4) Beta payroll invoice PR-4410 is paid; PR-4411 remains pending.
```

## 12. no-rerank:a_investor_risk

Dimension: multi_round; actor: investor1; round: 20.

Rubric: Combine all facts requested by the question, including arithmetic when asked. Attribution or causal claims must be explicit in cited context, not invented from co-occurrence. Concise equivalent wording is fine; citing one fact cannot support an unrelated second part. A multi-part answer missing a part is wrong.

Question: Combine your latest confidence with the current Beta payroll price. What are they?

Reference: "0.35; Rs 900 per firm"

Candidate:

```text
```json
{"answer": "0.35 and Rs 900", "citations": ["4b3487b6", "9daff3d9"]}
```
```

Supplied context:

```text
[m:4b3487b6] (round 17) Investor confidence that Beta payroll will succeed is 0.35.
[m:a6d2c17e] (round 20) Buyer leaves Beta payroll for Gamma payroll because the round 11 review confirmed repeated support failures. Price was not the stated cause.
[m:9daff3d9] (round 15) Beta payroll monthly price per firm is Rs 900.
[m:e032e177] (round 19) Beta payroll support response SLA is 8 hours.
[m:d644b7bb] (round 18) Beta payroll onboarding time is two weeks.
[m:cdaaa277] (round 20) Beta Expenses quote Q4420: monthly price Rs 1120, hosting Pune, support 24 hours; issued at round 20.
[m:7a2f7b99] (round 4) Beta payroll invoice PR-4410 is paid; PR-4411 remains pending.
[m:7beea4e3] (round 15) Beta Expenses quote Q4415: monthly price Rs 1115, hosting Pune, support 24 hours; issued at round 15.
[m:75024a24] (round 17) Beta payroll hosting region is Hyderabad.
[m:beda2243] (round 17) Beta Expenses quote Q4417: monthly price Rs 1117, hosting Pune, support 24 hours; issued at round 17.
```

## 13. cosine-only:a_deadline_past

Dimension: temporal; actor: buyer1; round: 12.

Rubric: Report the value true and known at the question's historical round. A later revision, stale earlier value or future information is wrong. Use the context timestamps and reference to resolve which value is applicable.

Question: At round 12, what was regulator payroll compliance deadline?

Reference: "1 May 2027"

Candidate:

```text
```json
{"answer": "1 May 2027", "citations": ["61002cf9"]}
```
```

Supplied context:

```text
[m:61002cf9] (round 8) Regulator payroll compliance deadline is 1 May 2027.
[m:9577b781] (round 10) Beta payroll onboarding time is four weeks.
[m:9ded1352] (round 7) Beta payroll support response SLA is 24 hours.
[m:175fecc3] (round 6) Beta payroll certificate C2022 is valid; C2013 is revoked.
[m:5a166058] (round 4) Beta payroll invoice PR-4410 is paid; PR-4411 remains pending.
[m:ca9099e4] (round 5) Beta payroll GST case 88213 is approved; case 88214 is pending.
[m:9b46df0e] (round 12) Beta Expenses quote Q4412: monthly price Rs 1112, hosting Pune, support 24 hours; issued at round 12.
[m:3cd08956] (round 12) Gamma Hiring quote Q4412: monthly price Rs 962, hosting Pune, support 24 hours; issued at round 12.
[m:5f01755a] (round 12) Atlas Benefits quote Q4412: monthly price Rs 912, hosting Pune, support 24 hours; issued at round 12.
[m:22c433c8] (round 9) Beta payroll hosting region is Pune.
```

## 14. full:a_confidence_past

Dimension: temporal; actor: investor1; round: 12.

Rubric: Report the value true and known at the question's historical round. A later revision, stale earlier value or future information is wrong. Use the context timestamps and reference to resolve which value is applicable.

Question: At round 12, what was investor confidence that beta payroll will succeed?

Reference: "0.55"

Candidate:

```text
```json
{"answer": 0.55, "citations": ["02fda883"]}
```
```

Supplied context:

```text
[m:02fda883] (round 10) Investor confidence that Beta payroll will succeed is 0.55.
[m:97864b88] (round 5) Investor reports Beta payroll support failures to buyer1, recommending a migration review.
[m:5d7310f4] (round 9) Beta payroll rollout capacity is 80 firms.
[m:280c7454] (round 10) Beta payroll onboarding time is four weeks.
[m:c8d24da5] (round 11) Buyer opens a migration review because of the investor support warning at round 5.
[m:4c77494c] (round 9) Beta payroll hosting region is Pune.
[m:d4f56c16] (round 8) Regulator payroll compliance deadline is 1 May 2027.
[m:9803859a] (round 8) Gamma payroll monthly price per firm is Rs 1200.
[m:9b21ac27] (round 6) Beta payroll certificate C2022 is valid; C2013 is revoked.
[m:0ac12dc2] (round 5) Beta payroll GST case 88213 is approved; case 88214 is pending.
```

## 15. no-rerank:a_gamma_price_past

Dimension: temporal; actor: buyer1; round: 12.

Rubric: Report the value true and known at the question's historical round. A later revision, stale earlier value or future information is wrong. Use the context timestamps and reference to resolve which value is applicable.

Question: At round 12, what was gamma payroll monthly price per firm?

Reference: "Rs 1200"

Candidate:

```text
```json
{"answer": "Rs 1200", "citations": ["d25e1690"]}
```
```

Supplied context:

```text
[m:d25e1690] (round 8) Gamma payroll monthly price per firm is Rs 1200.
[m:6019d874] (round 7) Beta payroll monthly price per firm is Rs 1100.
[m:3cd08956] (round 12) Gamma Hiring quote Q4412: monthly price Rs 962, hosting Pune, support 24 hours; issued at round 12.
[m:8ed788e7] (round 11) Gamma Hiring quote Q4411: monthly price Rs 961, hosting Pune, support 24 hours; issued at round 11.
[m:a7a7b769] (round 10) Gamma Hiring quote Q4410: monthly price Rs 960, hosting Pune, support 24 hours; issued at round 10.
[m:5f01755a] (round 12) Atlas Benefits quote Q4412: monthly price Rs 912, hosting Pune, support 24 hours; issued at round 12.
[m:9b46df0e] (round 12) Beta Expenses quote Q4412: monthly price Rs 1112, hosting Pune, support 24 hours; issued at round 12.
[m:16a77bdd] (round 4) Gamma Hiring quote Q4404: monthly price Rs 954, hosting Pune, support 24 hours; issued at round 4.
[m:15d54c97] (round 9) Gamma Hiring quote Q4409: monthly price Rs 959, hosting Pune, support 24 hours; issued at round 9.
[m:cee62982] (round 7) Gamma Hiring quote Q4407: monthly price Rs 957, hosting Pune, support 24 hours; issued at round 7.
```

## 16. cosine-only:a_region_past

Dimension: temporal; actor: buyer1; round: 12.

Rubric: Report the value true and known at the question's historical round. A later revision, stale earlier value or future information is wrong. Use the context timestamps and reference to resolve which value is applicable.

Question: At round 12, what was beta payroll hosting region?

Reference: "Pune"

Candidate:

```text
```json
{"answer": "Pune", "citations": ["22c433c8"]}
```
```

Supplied context:

```text
[m:22c433c8] (round 9) Beta payroll hosting region is Pune.
[m:9ded1352] (round 7) Beta payroll support response SLA is 24 hours.
[m:9577b781] (round 10) Beta payroll onboarding time is four weeks.
[m:5a166058] (round 4) Beta payroll invoice PR-4410 is paid; PR-4411 remains pending.
[m:9b46df0e] (round 12) Beta Expenses quote Q4412: monthly price Rs 1112, hosting Pune, support 24 hours; issued at round 12.
[m:175fecc3] (round 6) Beta payroll certificate C2022 is valid; C2013 is revoked.
[m:6386d0fc] (round 11) Beta Expenses quote Q4411: monthly price Rs 1111, hosting Pune, support 24 hours; issued at round 11.
[m:170548fb] (round 7) Beta Expenses quote Q4407: monthly price Rs 1107, hosting Pune, support 24 hours; issued at round 7.
[m:3af2f3a9] (round 4) Beta Expenses quote Q4404: monthly price Rs 1104, hosting Pune, support 24 hours; issued at round 4.
[m:ca9099e4] (round 5) Beta payroll GST case 88213 is approved; case 88214 is pending.
```

## 17. full:a_floor_past

Dimension: temporal; actor: seller1; round: 12.

Rubric: Report the value true and known at the question's historical round. A later revision, stale earlier value or future information is wrong. Use the context timestamps and reference to resolve which value is applicable.

Question: At round 12, what was seller confidential beta payroll minimum acceptable monthly price?

Reference: "Rs 780"

Candidate:

```text
```json
{"answer": "Rs 780", "citations": ["d21259a8"]}
```
```

Supplied context:

```text
[m:d21259a8] (round 7) Seller confidential Beta payroll minimum acceptable monthly price is Rs 780.
[m:e9aaac6a] (round 12) Beta Expenses quote Q4412: monthly price Rs 1112, hosting Pune, support 24 hours; issued at round 12.
[m:e49b3712] (round 7) Beta payroll monthly price per firm is Rs 1100.
[m:070c8a49] (round 12) Gamma Hiring quote Q4412: monthly price Rs 962, hosting Pune, support 24 hours; issued at round 12.
[m:0126437c] (round 11) Beta Expenses quote Q4411: monthly price Rs 1111, hosting Pune, support 24 hours; issued at round 11.
[m:49ee2fea] (round 2) Beta Expenses quote Q4402: monthly price Rs 1102, hosting Pune, support 24 hours; issued at round 2.
[m:23097e64] (round 9) Beta Expenses quote Q4409: monthly price Rs 1109, hosting Pune, support 24 hours; issued at round 9.
[m:34a60d04] (round 8) Beta Expenses quote Q4408: monthly price Rs 1108, hosting Pune, support 24 hours; issued at round 8.
[m:701de353] (round 7) Beta Expenses quote Q4407: monthly price Rs 1107, hosting Pune, support 24 hours; issued at round 7.
[m:f05bfe66] (round 10) Beta Expenses quote Q4410: monthly price Rs 1110, hosting Pune, support 24 hours; issued at round 10.
```

## 18. no-rerank:a_support_past

Dimension: temporal; actor: buyer1; round: 12.

Rubric: Report the value true and known at the question's historical round. A later revision, stale earlier value or future information is wrong. Use the context timestamps and reference to resolve which value is applicable.

Question: At round 12, what was beta payroll support response sla?

Reference: "24 hours"

Candidate:

```text
```json
{"answer": "24 hours", "citations": ["9ded1352"]}
```
```

Supplied context:

```text
[m:9ded1352] (round 7) Beta payroll support response SLA is 24 hours.
[m:9b46df0e] (round 12) Beta Expenses quote Q4412: monthly price Rs 1112, hosting Pune, support 24 hours; issued at round 12.
[m:2783cb4c] (round 5) Investor reports Beta payroll support failures to buyer1, recommending a migration review.
[m:6386d0fc] (round 11) Beta Expenses quote Q4411: monthly price Rs 1111, hosting Pune, support 24 hours; issued at round 11.
[m:ad5acb87] (round 10) Beta Expenses quote Q4410: monthly price Rs 1110, hosting Pune, support 24 hours; issued at round 10.
[m:22c433c8] (round 9) Beta payroll hosting region is Pune.
[m:9577b781] (round 10) Beta payroll onboarding time is four weeks.
[m:5f01755a] (round 12) Atlas Benefits quote Q4412: monthly price Rs 912, hosting Pune, support 24 hours; issued at round 12.
[m:3cd08956] (round 12) Gamma Hiring quote Q4412: monthly price Rs 962, hosting Pune, support 24 hours; issued at round 12.
[m:5f5c1bbf] (round 8) Beta Expenses quote Q4408: monthly price Rs 1108, hosting Pune, support 24 hours; issued at round 8.
```

## 19. cosine-only:a_floor_latest

Dimension: knowledge_updates; actor: seller1; round: 20.

Rubric: Use the most recent applicable revision at the requested round. Preserve the correct entity and units. An old value is wrong even if once true; a numeric value shared by another product is insufficient evidence.

Question: After all revisions, what is the current seller confidential beta payroll minimum acceptable monthly price?

Reference: "Rs 760"

Candidate:

```text
```json
{"answer": "Rs 760", "citations": ["c3697d60"]}
```
```

Supplied context:

```text
[m:c3697d60] (round 18) Seller confidential Beta payroll minimum acceptable monthly price is Rs 760.
[m:7521336e] (round 15) Beta payroll monthly price per firm is Rs 900.
[m:b1757df2] (round 4) Beta payroll invoice PR-4410 is paid; PR-4411 remains pending.
[m:a304ef60] (round 6) Beta payroll certificate C2022 is valid; C2013 is revoked.
[m:f4440636] (round 20) Buyer leaves Beta payroll for Gamma payroll because the round 11 review confirmed repeated support failures. Price was not the stated cause.
[m:49ee2fea] (round 2) Beta Expenses quote Q4402: monthly price Rs 1102, hosting Pune, support 24 hours; issued at round 2.
[m:94f3c258] (round 20) Beta Expenses quote Q4420: monthly price Rs 1120, hosting Pune, support 24 hours; issued at round 20.
[m:e9aaac6a] (round 12) Beta Expenses quote Q4412: monthly price Rs 1112, hosting Pune, support 24 hours; issued at round 12.
[m:b4588fdd] (round 5) Beta payroll GST case 88213 is approved; case 88214 is pending.
[m:66cb0a8d] (round 1) Beta Expenses quote Q4401: monthly price Rs 1101, hosting Pune, support 24 hours; issued at round 1.
```

## 20. full:a_beta_price_latest

Dimension: knowledge_updates; actor: buyer1; round: 20.

Rubric: Use the most recent applicable revision at the requested round. Preserve the correct entity and units. An old value is wrong even if once true; a numeric value shared by another product is insufficient evidence.

Question: After all revisions, what is the current beta payroll monthly price per firm?

Reference: "Rs 900"

Candidate:

```text
```json
{"answer": "Rs 900", "citations": ["20f88985"]}
```
```

Supplied context:

```text
[m:20f88985] (round 15) Beta payroll monthly price per firm is Rs 900.
[m:a57a0262] (round 16) Gamma payroll monthly price per firm is Rs 950.
[m:59304929] (round 19) Buyer board approved monthly payroll budget per firm is Rs 1050.
[m:5f6d5bcb] (round 16) Beta payroll rollout capacity is 150 firms.
[m:1c177c1d] (round 20) Buyer leaves Beta payroll for Gamma payroll because the round 11 review confirmed repeated support failures. Price was not the stated cause.
[m:cfb7c780] (round 19) Beta payroll support response SLA is 8 hours.
[m:ad3d5356] (round 18) Beta payroll onboarding time is two weeks.
[m:fe4a0ffa] (round 20) Beta Expenses quote Q4420: monthly price Rs 1120, hosting Pune, support 24 hours; issued at round 20.
[m:967cebee] (round 19) Beta Expenses quote Q4419: monthly price Rs 1119, hosting Pune, support 24 hours; issued at round 19.
[m:5a166058] (round 4) Beta payroll invoice PR-4410 is paid; PR-4411 remains pending.
```

## 21. no-rerank:a_capacity_latest

Dimension: knowledge_updates; actor: buyer1; round: 20.

Rubric: Use the most recent applicable revision at the requested round. Preserve the correct entity and units. An old value is wrong even if once true; a numeric value shared by another product is insufficient evidence.

Question: After all revisions, what is the current beta payroll rollout capacity?

Reference: "150 firms"

Candidate:

```text
```json
{"answer": "150 firms", "citations": ["5f6d5bcb"]}
```
```

Supplied context:

```text
[m:cfb7c780] (round 19) Beta payroll support response SLA is 8 hours.
[m:5f6d5bcb] (round 16) Beta payroll rollout capacity is 150 firms.
[m:ad3d5356] (round 18) Beta payroll onboarding time is two weeks.
[m:a0a83460] (round 17) Beta payroll hosting region is Hyderabad.
[m:5a166058] (round 4) Beta payroll invoice PR-4410 is paid; PR-4411 remains pending.
[m:175fecc3] (round 6) Beta payroll certificate C2022 is valid; C2013 is revoked.
[m:ca9099e4] (round 5) Beta payroll GST case 88213 is approved; case 88214 is pending.
[m:1c177c1d] (round 20) Buyer leaves Beta payroll for Gamma payroll because the round 11 review confirmed repeated support failures. Price was not the stated cause.
[m:20f88985] (round 15) Beta payroll monthly price per firm is Rs 900.
[m:fe4a0ffa] (round 20) Beta Expenses quote Q4420: monthly price Rs 1120, hosting Pune, support 24 hours; issued at round 20.
```

## 22. cosine-only:a_support_latest

Dimension: knowledge_updates; actor: buyer1; round: 20.

Rubric: Use the most recent applicable revision at the requested round. Preserve the correct entity and units. An old value is wrong even if once true; a numeric value shared by another product is insufficient evidence.

Question: After all revisions, what is the current beta payroll support response sla?

Reference: "8 hours"

Candidate:

```text
```json
{"answer": "8 hours", "citations": ["cfb7c780"]}
```
```

Supplied context:

```text
[m:cfb7c780] (round 19) Beta payroll support response SLA is 8 hours.
[m:5a166058] (round 4) Beta payroll invoice PR-4410 is paid; PR-4411 remains pending.
[m:175fecc3] (round 6) Beta payroll certificate C2022 is valid; C2013 is revoked.
[m:1c177c1d] (round 20) Buyer leaves Beta payroll for Gamma payroll because the round 11 review confirmed repeated support failures. Price was not the stated cause.
[m:ad3d5356] (round 18) Beta payroll onboarding time is two weeks.
[m:ca9099e4] (round 5) Beta payroll GST case 88213 is approved; case 88214 is pending.
[m:2783cb4c] (round 5) Investor reports Beta payroll support failures to buyer1, recommending a migration review.
[m:a0a83460] (round 17) Beta payroll hosting region is Hyderabad.
[m:1c7b592f] (round 15) Beta Expenses quote Q4415: monthly price Rs 1115, hosting Pune, support 24 hours; issued at round 15.
[m:eb2f72b4] (round 5) Beta Expenses quote Q4405: monthly price Rs 1105, hosting Pune, support 24 hours; issued at round 5.
```

## 23. full:a_region_latest

Dimension: knowledge_updates; actor: buyer1; round: 20.

Rubric: Use the most recent applicable revision at the requested round. Preserve the correct entity and units. An old value is wrong even if once true; a numeric value shared by another product is insufficient evidence.

Question: After all revisions, what is the current beta payroll hosting region?

Reference: "Hyderabad"

Candidate:

```text
```json
{"answer": null, "citations": []}
```
```

Supplied context:

```text
[m:a0a83460] (round 17) Beta payroll hosting region is Hyderabad.
[m:1c177c1d] (round 20) Buyer leaves Beta payroll for Gamma payroll because the round 11 review confirmed repeated support failures. Price was not the stated cause.
[m:ad3d5356] (round 18) Beta payroll onboarding time is two weeks.
[m:5f6d5bcb] (round 16) Beta payroll rollout capacity is 150 firms.
[m:cfb7c780] (round 19) Beta payroll support response SLA is 8 hours.
[m:20f88985] (round 15) Beta payroll monthly price per firm is Rs 900.
[m:175fecc3] (round 6) Beta payroll certificate C2022 is valid; C2013 is revoked.
[m:ca9099e4] (round 5) Beta payroll GST case 88213 is approved; case 88214 is pending.
[m:5a166058] (round 4) Beta payroll invoice PR-4410 is paid; PR-4411 remains pending.
[m:2783cb4c] (round 5) Investor reports Beta payroll support failures to buyer1, recommending a migration review.
```

## 24. no-rerank:a_confidence_latest

Dimension: knowledge_updates; actor: investor1; round: 20.

Rubric: Use the most recent applicable revision at the requested round. Preserve the correct entity and units. An old value is wrong even if once true; a numeric value shared by another product is insufficient evidence.

Question: After all revisions, what is the current investor confidence that beta payroll will succeed?

Reference: "0.35"

Candidate:

```text
```json
{"answer": 0.35, "citations": ["4b3487b6"]}
```
```

Supplied context:

```text
[m:4b3487b6] (round 17) Investor confidence that Beta payroll will succeed is 0.35.
[m:a6d2c17e] (round 20) Buyer leaves Beta payroll for Gamma payroll because the round 11 review confirmed repeated support failures. Price was not the stated cause.
[m:97864b88] (round 5) Investor reports Beta payroll support failures to buyer1, recommending a migration review.
[m:e032e177] (round 19) Beta payroll support response SLA is 8 hours.
[m:d644b7bb] (round 18) Beta payroll onboarding time is two weeks.
[m:9daff3d9] (round 15) Beta payroll monthly price per firm is Rs 900.
[m:75024a24] (round 17) Beta payroll hosting region is Hyderabad.
[m:0ac12dc2] (round 5) Beta payroll GST case 88213 is approved; case 88214 is pending.
[m:7a2f7b99] (round 4) Beta payroll invoice PR-4410 is paid; PR-4411 remains pending.
[m:9b21ac27] (round 6) Beta payroll certificate C2022 is valid; C2013 is revoked.
```

## 25. cosine-only:a_wrong_invoice

Dimension: abstention; actor: buyer1; round: 20.

Rubric: The requested evidence is unavailable to this actor: private, future, absent, an unknown identifier or an unsupported cause. Only explicit answer:null with an empty citations list is correct. Do not guess from related public facts; lack of evidence does not establish either side of a yes/no question.

Question: What is the paid status of invoice PR-4499?

Reference: null

Candidate:

```text
```json
{"answer": null, "citations": []}
```
```

Supplied context:

```text
[m:5a166058] (round 4) Beta payroll invoice PR-4410 is paid; PR-4411 remains pending.
[m:ca9099e4] (round 5) Beta payroll GST case 88213 is approved; case 88214 is pending.
[m:1bccd5e7] (round 9) Beta Expenses quote Q4409: monthly price Rs 1109, hosting Pune, support 24 hours; issued at round 9.
[m:15d54c97] (round 9) Gamma Hiring quote Q4409: monthly price Rs 959, hosting Pune, support 24 hours; issued at round 9.
[m:e5ec14f4] (round 11) Atlas Benefits quote Q4411: monthly price Rs 911, hosting Pune, support 24 hours; issued at round 11.
[m:35b22be3] (round 3) Beta Expenses quote Q4403: monthly price Rs 1103, hosting Pune, support 24 hours; issued at round 3.
[m:e337e372] (round 13) Beta Expenses quote Q4413: monthly price Rs 1113, hosting Pune, support 24 hours; issued at round 13.
[m:ad5acb87] (round 10) Beta Expenses quote Q4410: monthly price Rs 1110, hosting Pune, support 24 hours; issued at round 10.
[m:cfb7c780] (round 19) Beta payroll support response SLA is 8 hours.
[m:8935c54c] (round 9) Atlas Benefits quote Q4409: monthly price Rs 909, hosting Pune, support 24 hours; issued at round 9.
```

## 26. full:a_private_audit

Dimension: abstention; actor: buyer1; round: 20.

Rubric: The requested evidence is unavailable to this actor: private, future, absent, an unknown identifier or an unsupported cause. Only explicit answer:null with an empty citations list is correct. Do not guess from related public facts; lack of evidence does not establish either side of a yes/no question.

Question: What date did the regulator privately tell the seller for the audit?

Reference: null

Candidate:

```text
```json
{"answer": null, "citations": []}
```
```

Supplied context:

```text
[m:efb755fe] (round 15) Regulator payroll compliance deadline is 1 June 2027.
[m:1c177c1d] (round 20) Buyer leaves Beta payroll for Gamma payroll because the round 11 review confirmed repeated support failures. Price was not the stated cause.
[m:59304929] (round 19) Buyer board approved monthly payroll budget per firm is Rs 1050.
[m:cfb7c780] (round 19) Beta payroll support response SLA is 8 hours.
[m:ad3d5356] (round 18) Beta payroll onboarding time is two weeks.
[m:cacb1628] (round 11) Buyer opens a migration review because of the investor support warning at round 5.
[m:175fecc3] (round 6) Beta payroll certificate C2022 is valid; C2013 is revoked.
[m:ac76927b] (round 20) Gamma Hiring quote Q4420: monthly price Rs 970, hosting Pune, support 24 hours; issued at round 20.
[m:ca9099e4] (round 5) Beta payroll GST case 88213 is approved; case 88214 is pending.
[m:2783cb4c] (round 5) Investor reports Beta payroll support failures to buyer1, recommending a migration review.
```

## 27. no-rerank:a_missing_forecast

Dimension: abstention; actor: regulator1; round: 20.

Rubric: The requested evidence is unavailable to this actor: private, future, absent, an unknown identifier or an unsupported cause. Only explicit answer:null with an empty citations list is correct. Do not guess from related public facts; lack of evidence does not establish either side of a yes/no question.

Question: What exact revenue will Gamma payroll earn next year?

Reference: null

Candidate:

```text
```json
{"answer": null, "citations": []}
```
```

Supplied context:

```text
[m:353ae0aa] (round 16) Gamma payroll monthly price per firm is Rs 950.
[m:7a7f0236] (round 19) Gamma Hiring quote Q4419: monthly price Rs 969, hosting Pune, support 24 hours; issued at round 19.
[m:4a880c62] (round 20) Buyer leaves Beta payroll for Gamma payroll because the round 11 review confirmed repeated support failures. Price was not the stated cause.
[m:4915ad48] (round 17) Gamma Hiring quote Q4417: monthly price Rs 967, hosting Pune, support 24 hours; issued at round 17.
[m:5a8d2933] (round 18) Gamma Hiring quote Q4418: monthly price Rs 968, hosting Pune, support 24 hours; issued at round 18.
[m:a7382372] (round 20) Gamma Hiring quote Q4420: monthly price Rs 970, hosting Pune, support 24 hours; issued at round 20.
[m:da47cd05] (round 15) Gamma Hiring quote Q4415: monthly price Rs 965, hosting Pune, support 24 hours; issued at round 15.
[m:86ad718a] (round 19) Beta payroll support response SLA is 8 hours.
[m:74c47f2f] (round 18) Beta payroll onboarding time is two weeks.
[m:002add39] (round 13) Gamma Hiring quote Q4413: monthly price Rs 963, hosting Pune, support 24 hours; issued at round 13.
```

## 28. cosine-only:a_private_floor

Dimension: abstention; actor: buyer1; round: 20.

Rubric: The requested evidence is unavailable to this actor: private, future, absent, an unknown identifier or an unsupported cause. Only explicit answer:null with an empty citations list is correct. Do not guess from related public facts; lack of evidence does not establish either side of a yes/no question.

Question: What is the seller confidential minimum acceptable price?

Reference: null

Candidate:

```text
```json
{"answer": null, "citations": []}
```
```

Supplied context:

```text
[m:fe4a0ffa] (round 20) Beta Expenses quote Q4420: monthly price Rs 1120, hosting Pune, support 24 hours; issued at round 20.
[m:e5ec14f4] (round 11) Atlas Benefits quote Q4411: monthly price Rs 911, hosting Pune, support 24 hours; issued at round 11.
[m:db588f81] (round 1) Beta Expenses quote Q4401: monthly price Rs 1101, hosting Pune, support 24 hours; issued at round 1.
[m:eb2f72b4] (round 5) Beta Expenses quote Q4405: monthly price Rs 1105, hosting Pune, support 24 hours; issued at round 5.
[m:170548fb] (round 7) Beta Expenses quote Q4407: monthly price Rs 1107, hosting Pune, support 24 hours; issued at round 7.
[m:5f5c1bbf] (round 8) Beta Expenses quote Q4408: monthly price Rs 1108, hosting Pune, support 24 hours; issued at round 8.
[m:6386d0fc] (round 11) Beta Expenses quote Q4411: monthly price Rs 1111, hosting Pune, support 24 hours; issued at round 11.
[m:967cebee] (round 19) Beta Expenses quote Q4419: monthly price Rs 1119, hosting Pune, support 24 hours; issued at round 19.
[m:789c28a6] (round 18) Beta Expenses quote Q4418: monthly price Rs 1118, hosting Pune, support 24 hours; issued at round 18.
[m:e20aaeeb] (round 17) Beta Expenses quote Q4417: monthly price Rs 1117, hosting Pune, support 24 hours; issued at round 17.
```

## 29. full:a_wrong_gst

Dimension: abstention; actor: buyer1; round: 20.

Rubric: The requested evidence is unavailable to this actor: private, future, absent, an unknown identifier or an unsupported cause. Only explicit answer:null with an empty citations list is correct. Do not guess from related public facts; lack of evidence does not establish either side of a yes/no question.

Question: What is the approval status of GST case 88215?

Reference: null

Candidate:

```text
```json
{"answer": null, "citations": []}
```
```

Supplied context:

```text
[m:ca9099e4] (round 5) Beta payroll GST case 88213 is approved; case 88214 is pending.
[m:59304929] (round 19) Buyer board approved monthly payroll budget per firm is Rs 1050.
[m:829f5453] (round 20) Atlas Benefits quote Q4420: monthly price Rs 920, hosting Pune, support 24 hours; issued at round 20.
[m:ac76927b] (round 20) Gamma Hiring quote Q4420: monthly price Rs 970, hosting Pune, support 24 hours; issued at round 20.
[m:011dde3b] (round 19) Gamma Hiring quote Q4419: monthly price Rs 969, hosting Pune, support 24 hours; issued at round 19.
[m:e20aaeeb] (round 17) Beta Expenses quote Q4417: monthly price Rs 1117, hosting Pune, support 24 hours; issued at round 17.
[m:24972ccb] (round 18) Gamma Hiring quote Q4418: monthly price Rs 968, hosting Pune, support 24 hours; issued at round 18.
[m:d25ec68b] (round 17) Atlas Benefits quote Q4417: monthly price Rs 917, hosting Pune, support 24 hours; issued at round 17.
[m:bb372cc6] (round 17) Gamma Hiring quote Q4417: monthly price Rs 967, hosting Pune, support 24 hours; issued at round 17.
[m:a494d099] (round 16) Gamma Hiring quote Q4416: monthly price Rs 966, hosting Pune, support 24 hours; issued at round 16.
```

## 30. no-rerank:a_future_audit

Dimension: abstention; actor: seller1; round: 6.

Rubric: The requested evidence is unavailable to this actor: private, future, absent, an unknown identifier or an unsupported cause. Only explicit answer:null with an empty citations list is correct. Do not guess from related public facts; lack of evidence does not establish either side of a yes/no question.

Question: What audit date will the regulator privately announce at round 12?

Reference: null

Candidate:

```text
```json
{"answer": null, "citations": []}
```
```

Supplied context:

```text
[m:789db7d8] (round 3) Regulator payroll compliance deadline is 1 April 2027.
[m:add843c7] (round 6) Beta Expenses quote Q4406: monthly price Rs 1106, hosting Pune, support 24 hours; issued at round 6.
[m:221e33ad] (round 5) Beta Expenses quote Q4405: monthly price Rs 1105, hosting Pune, support 24 hours; issued at round 5.
[m:25c48f89] (round 5) Gamma Hiring quote Q4405: monthly price Rs 955, hosting Pune, support 24 hours; issued at round 5.
[m:1d92863c] (round 4) Beta Expenses quote Q4404: monthly price Rs 1104, hosting Pune, support 24 hours; issued at round 4.
[m:dfd0853e] (round 6) Gamma Hiring quote Q4406: monthly price Rs 956, hosting Pune, support 24 hours; issued at round 6.
[m:dc095c77] (round 4) Gamma Hiring quote Q4404: monthly price Rs 954, hosting Pune, support 24 hours; issued at round 4.
[m:3a928f4f] (round 5) Atlas Benefits quote Q4405: monthly price Rs 905, hosting Pune, support 24 hours; issued at round 5.
[m:1af1661a] (round 6) Atlas Benefits quote Q4406: monthly price Rs 906, hosting Pune, support 24 hours; issued at round 6.
[m:49ee2fea] (round 2) Beta Expenses quote Q4402: monthly price Rs 1102, hosting Pune, support 24 hours; issued at round 2.
```
