#!/usr/bin/env bash
# Full mutation campaign, from scratch (docs/mutation.md). About 1 h on 64 cores.
#   tools/mutate/campaign.sh [JOBS] [FORMAL_JOBS]
set -euo pipefail
cd "$(dirname "$0")/../.."
J=${1:-64}; FJ=${2:-24}
BASE_TESTS=e514536          # exp/freeze head: the RTL suite before the campaign added tests
python tools/mutate/gen_mutants.py                                   # mutation/mutants.json (deterministic)
python tools/mutate/run_mutants.py --run baseline -j "$J" --tests-rev "$BASE_TESTS"
SURV=$(python -c "import json;print(','.join(str(json.loads(l)['id']) for l in open('mutation/runs/baseline.jsonl') if json.loads(l)['status']=='survived'))")
python tools/mutate/run_mutants.py --run final -j "$J" --ids "$SURV"  # same mutants, current suite
python tools/mutate/equiv.py --run baseline -j "$FJ"                 # formal equivalence of the baseline survivors
python tools/mutate/report.py --before baseline --after final        # mutation/results.json + tables
