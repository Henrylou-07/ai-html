# LangChain Agent direct decision comparison

Model: `qwen3.8-max`. Baseline and after use the same six user requests; raw records remain in `baseline.json` and `after.json`. The scoped module case was rerun because the first after record captured a selector-location failure. Its outcome and variability are in `scoped_layout_retest.json`.

| Metric | Before | After, adjusted | Change |
|---|---:|---:|---:|
| Model calls across six cases | 17 | 8 | 52.9% fewer |
| Reported tokens | 100,314 | 70,105 | 30.1% fewer |
| Sum of case end-to-end seconds | 182.38 | 137.08 | 24.8% lower |

## Findings

- Ordinary questions and ambiguous requests each use one direct Agent call; ordinary questions do not propose an edit, and ambiguity receives a clarification.
- Simple style changes still use the confirmed program style path. Table-column operations remain programmatic; the live sample was already three columns and correctly returned a no-op. A unit test covers an actual two-to-three-column change.
- Full relayout applied successfully with one Agent proposal plus one HTML-generation call.
- Named local composite task parameters now target only the named module. A successful live attempt preserved surrounding sections. Two later attempts generated 390px horizontal overflow; the mandatory validator rejected them and preserved the original HTML. This is a generation/render stability issue, not a scope expansion, and remains a follow-up risk.
- Pending confirmation/checkpoint restart regression passed. A legacy operation snapshot with absent optional fields now has explicit safe-default coverage.

## Verification

- Focused final tests: 7 passed.
- Full backend suite: 284 passed, 1 failed. The failure is `test_servo_controller_matrix_sample_has_no_pump_copy`: its expected servo-controller fixture does not match the current pump page in `src/sample.html`; no unrelated fixture was changed.
- Frontend production build passed.
- No online Ueeshop insertion/save behavior was exercised.
