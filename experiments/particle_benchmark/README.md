# Benchmark v3 and gate ablation

[中文](README.zh-CN.md) · [Experiments](../README.md)

Benchmark v3 (`mg5-pythia8-24-v3`) contains 24 cases (20 core and 4 extended). Each case uses 5,000–16,000 candidate events and a reference sample of 20,000–64,000 events. The generator stack uses MadGraph 2.9.27, Pythia 8.317 and MG5aMC_PY8_interface 1.3 with two 6.5 TeV proton beams. A physics pass requires passing independent hard-process, shower and fiducial checks.

`v3_ablation_low_on` and `v3_ablation_low_off` used the same frozen code (`044288c/b1308c3`), `deepseek-flash`, `thinking=low` and matched hard-process and shower seeds for each case. Both arms retained a structured `parameter_form` as the first layer of safeguards, and deterministic native card generation through `prepare_confirmed` with a fixed Pythia 8 interface as the second. These shared safeguards help explain the 22/24 passes with gates off. The ablation measures the marginal contribution of the third layer, comprising five automatic checkers and their feedback and repairs. `v3_r3_low` (`ef8719a`, `gates=on`) provides a pre-refactor comparison on the same benchmark.

## Pass rates and usage

| Run | Completed | Physics pass | Core | Extended | Silent physics failures | Check records | API calls | Total tokens |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| `gates=on` | 23/24 | **23/24** | 19/20 | 4/4 | 0 | 119 | 169 | 2,782,027 |
| `gates=off` | 23/24 | **22/24** | 18/20 | 4/4 | 1 | 0 | 145 | 1,810,493 |
| `v3_r3_low` | 24/24 | **23/24** | 19/20 | 4/4 | 1 | 123 | 291 | 5,064,264 |

The union of the two paired arms covers **24/24** distinct physics passes. A silent physics failure is a delivery that the workflow reported as complete but that failed independent physics grading.

Across all 24 cases, gates on used 2,782,027 tokens and gates off used 1,810,493. The gated `ew-os-wwjj` case alone consumed 1,479,785 tokens (1.48M) through timeout and retry. Among the **21 cases that passed in both arms**, gates on used **103 calls and 1,172,427 tokens**, versus **116 calls and 1,344,044 tokens** with gates off, a **12.8%** token reduction. Summed case durations were 4,181.22 s and 4,358.48 s, respectively. For `invisible-z-recoil`, token use fell from 332,186 with gates off to 54,325 with gates on. The savings apply to this shared-pass subset.

The pre-refactor baseline passed 23/24 using 5.06M tokens. On the 22 cases that also passed in the post-refactor gated arm, token use fell from 4,265,956 to 1,229,757. This comparison reflects the combined change after package refactoring and adoption of a single default native-card review.

## Three discordant cases

- `ew-4ljj` passed with gates on. With gates off, `qed_order=2` bypassed Gate 2 and the workflow fell back to model-written cards. It reported a completed delivery that failed independent hard-process channel/order grading.
- `wwz-born` passed with gates on. With gates off, the parameter form lacked `production.qed_order` and the task paused. The pre-refactor baseline put particle-level fiducial jet cuts into generation and failed hard grading on `cut_decays`.
- `ew-os-wwjj` passed with gates off. With gates on, the low-effort Planner inverted `drjj > 0.3` into `drjjmax = 0.3`. The syntax was valid, but integration timed out at 3,600 s and triggered a `prepare_cards` retry. The runner reached its poll cap before any sample was delivered. Correcting this kind of semantic cut inversion still requires human card review or a cross-stage return to `plan_resolve`.

## Public data

Round timestamps span the earliest case start in state through the latest state or trajectory timestamp. `wall_seconds` measures that observed span. Summed case durations include concurrent work. Prompt tokens include cache hits. Check records count the final `check_history` entries, parameter repairs count `parameter_repair_started` events, and stage repairs come from the final state `repairs` counter. Source hashes identify the original local files. Private answer cards, definitions, reference samples and raw trajectories stay local.

[Round CSV](results/v3_ablation_rounds.csv) · [Case CSV](results/v3_ablation_cases.csv) · [Trial CSV](results/v3_ablation_trials.csv) · [Summary JSON](results/v3_ablation_summary.json) · [Provenance](provenance.json)

![Physics passes and API token usage](figures/v3_ablation_overview.png)

![Case outcome matrix grouped by core and extended tiers](figures/v3_ablation_matrix.png)
