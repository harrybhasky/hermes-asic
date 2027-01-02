#!/usr/bin/env bash
# Full mutation campaign, from scratch (docs/mutation.md). About 35 min of simulation on 64 cores, then the
# formal checks of the survivors (about 15 min at -j 50, plus a longer second pass on the undecided ones).
#   tools/mutate/campaign.sh [JOBS] [FORMAL_JOBS]
set -euo pipefail
cd "$(dirname "$0")/../.."
J=${1:-64}; FJ=${2:-50}
# test/ as merged onto the final RTL (e3b121f + exp/census + exp/mutation), before the tests this run added
BASE_TESTS=ede9241
python tools/mutate/gen_mutants.py                                   # mutation/mutants.json (deterministic)
python tools/mutate/run_mutants.py --run baseline -j "$J" --tests-rev "$BASE_TESTS"
SURV=$(python -c "import json;print(','.join(str(json.loads(l)['id']) for l in open('mutation/runs/baseline.jsonl') if json.loads(l)['status']=='survived'))")
python tools/mutate/run_mutants.py --run final -j "$J" --ids "$SURV"  # same mutants, current suite
python tools/mutate/equiv.py --run baseline -j "$FJ"                 # formal equivalence of the baseline survivors
# second pass, longer budgets, on the undecided (bounded) ones; a later line in the .equiv.jsonl wins
BND=$(python -c "import json;print(','.join(str(json.loads(l)['id']) for l in open('mutation/runs/baseline.equiv.jsonl') if json.loads(l)['verdict']=='bounded'))")
[ -n "$BND" ] && python tools/mutate/equiv.py --run baseline --ids "$BND" --rerun -j "$FJ" --prove-timeout 1800 --bmc-timeout 600
python tools/mutate/report.py --before baseline --after final        # mutation/results.json + tables
