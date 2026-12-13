# Stage 5 · Verified rollout handoff

Use the case-bound API and the actual release registry. The normal development CLI calls the same service after the model's native interpretation turn. Keep all scenario reruns and future test quotes outside the base allocation ledger.

```python
from agent.optimizer import BudgetOptimizer
from agent.rollout import execute_rollout, rollout_date

bound = evidence.bind(context, authorized_rollout_on=rollout_date(context))
execution = execute_rollout(bound, BudgetOptimizer())
experiment = execution.experiment_input()
```

`execution.result` contains the optimizer status, committed scope and ad variants, exact remaining USD, binding constraints and slack, grounded conditional projections, and citations. `execution.sources()` returns the rollout references. `execution.trace()` records input and result digests, explicit verification, and separate runtime timings. `ExperimentInput` supplies the case packet and verified rollout when verification succeeds, including for a verified zero-spend result. If it returns `None`, the rollout awaits authorization or verification. An optional completed comparison can be attached using the typed `CompletedExperimentInput` after verifying exact arm membership and cutoff-visible records.

Use the signed quote ingredients and budget residual to assess both arms and fees. Apply the actual enrollment, delivery and reporting windows when the request specifies them. The base budget always reconciles to the existing rollout commits plus the residual. The future test result needs an explicit switch rule tied to the case's primary result and secondary limit.

Stage 4 resolves narrowly recognized catalog-only wording and exact still/crop approvals from existing hash-verified intrinsic observations. Other allowed creative determinations can be supplied by Stage 5 after inspecting the exact served original window or asset, matching scope and date, and citing the signed rule. Preserve the asset path, hash, source, and timestamp or crop coordinates. Stage 4 does not implement full visual analysis, attribution of a creative element, alternative creative design, or experimental feasibility.

Use `BudgetOptimizer.counterfactual` for explicitly hypothetical adjustments. Its outcome retains the hypothetical marker and stays outside the verified rollout passed to experiment planning. See the [Stage 4 acceptance record](acceptance.md), [mathematical specification](phase_4_1.md), and [existing service types](../../code/agent/services.py).
