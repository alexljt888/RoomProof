# Bounded application AI evaluation

## Question and current status

How well does the current RoomProof analyzer propose visible property conditions,
and how useful are those proposals against human inspection judgments?

**No Phase 6A real inference or measured accuracy results yet.** Historical smoke
checks establish integration only. The frozen `baseline_v1` is a different target;
its results cannot establish application accuracy.

The local starting dataset has 20 development images: visible_mark=yes for all
20; reportable_damage=yes for 14 and no for 6. There are no held-out labels or
clean visible-mark negatives yet. Consequently clean-surface false positives and
held-out generalization cannot currently be estimated.

## Labels and split policy

Reuse `ml/evaluation/schema.py`, the [annotation guide](../ml/evaluation/annotation_guide.md),
and local `ml/data/manifest.jsonl` / `ml/data/labels.jsonl`.
Images, labels, manifests, hashes and run outputs remain Git-ignored.

Aim for 30–50 total human-labeled real images, prioritizing diversity over count.
Keep the existing 20 in development. Collect roughly 10–30 previously unseen,
independent scenes for held_out, including clearly clean surfaces, insignificant
marks, obvious reportable conditions, ambiguity and confounders (shadows, texture,
seams). Cover wall/floor/door/trim/countertop where available. Do not force a class
balance or invent labels. Record uncertainty honestly. Same-scene variants/crops
must stay together; exact duplicate content and cross-split scene groups are
rejected. Independence still requires human review of near-duplicates. The five
older local sanity-test images are not automatically unseen held-out evidence.

Freeze labels and split assignments before inference. Do not tune prompts against
held-out results or silently move examples between splits. This small convenience
sample is exploratory evidence, not a population-level accuracy guarantee.
Synthetic images in automated tests validate plumbing only, never AI accuracy.

`visible_mark` describes an observable condition. `reportable_damage` is a human
judgment about inspection significance. A real tiny speck can be visible but not
reportable. The AI cannot establish age, pre-existence, responsibility or legal
liability. Human review remains mandatory; evaluation does not approve findings.

## Target and reproducibility

`application_observations_v1` directly invokes `OpenAIPhotoAnalyzer` (openai-photo/1),
using its unchanged prompt/schema `roomproof-observations-v1` and preparation
`rgb-png-v1`. It supports five surfaces and eight categories, including `chip`.
The bridge uses synthetic domain metadata and an in-memory image source; no
private filename/label is sent as model input. Image content itself would be sent
only during an explicitly authorized inference run.

Use the existing application model `gpt-6-luna` for the proposed run, subject to
explicit approval and account availability. No model tournament or baseline run
is planned. Configuration: detail=high, 20 MiB prepared-image bound, 90-second
timeout, max_retries=0, store=false, no max_output_tokens override. Availability
and pricing are not established by offline tests; no reliable dollar estimate is
claimed. One image permits at most one provider request. Stop at the first failed
record; no automatic retries, resume or fallback model.

Each new local run under `ml/results/application_observations_v1_<run_id>/` saves:

- `config.json`: exact prompt/schema and hashes, target/config hash, model,
  preparation/configuration, package versions, implementation hashes, timestamp,
  Git commit, split/opaque IDs, dataset/labels hashes.
- `predictions.jsonl`: typed normalized predictions, safe error codes, timestamps
  and adapter provenance (including returned model and image identities).
- `metrics.json`: generated later offline. Contains local IDs for failure audit.

No raw HTTP response, exception diagnostic, credentials, image bytes or image
paths are saved in these artifacts. Prediction descriptions may still reveal
private information; **all run artifacts remain private**. Dataset hashes bind
results to the exact local manifest/labels; keep those original files for replay.
Run hashes are integrity checks, not cryptographic attestations.

## Commands

From repository root, use the existing ML environment installed with
`python -m pip install -r ml/requirements.txt`. No backend server/database needed.

Validate local data without inference:

```sh
python -m ml.evaluation.schema --manifest ml/data/manifest.jsonl --labels ml/data/labels.jsonl --check-images
python scripts/test_offline.py ml
```

**Do not run the following until real inference is explicitly authorized.**
The key must already be in the process environment; the harness does not load
`.env`. Confirm the exact image count and approved model before each split run.

```sh
python -m ml.evaluation.application run --manifest ml/data/manifest.jsonl --labels ml/data/labels.jsonl --split development --model gpt-6-luna --authorize-real-inference
```

A separately authorized held-out run uses `--split held_out`. The empty held-out
split is currently rejected. At present the ready development run has at most
20 calls; a completed 30–50-image dataset would require at most 30–50 calls across
both splits, excluding any separately authorized retries. Approval is not granted
by this documentation or by the existence of the command-line flag.

Offline scoring (replace the placeholder with an existing local run directory):

```sh
python -m ml.evaluation.application score --manifest ml/data/manifest.jsonl --labels ml/data/labels.jsonl --run ml/results/application_observations_v1_RUN_ID
```

## Metrics and interpretation

Reuse the existing evaluator independently for visible_mark and reportable_damage.
For the latter, interpret positive proposals as **usefulness/alignment with human
judgment**, never an AI reportability decision. Both targets show TP/FP/TN/FN,
precision, recall, F1, false-positive rate, coverage, abstention and error counts.
Every rate includes numerator/denominator; undefined values are N/A. Precision,
recall and category metrics use decisive cases only: always present coverage and
errors beside them. Human-uncertain labels are counted separately.

Category TP/FP/FN, precision, recall and support measure clear per-image presence,
not localization or finding-level matching. Support excludes abstentions/errors;
possible findings do not count as positive category predictions. Reportable
category ambiguity is excluded where human labels cannot resolve it.

Typed-output validity is successful typed results / attempted calls; invalid
responses, API failures, image errors and missing records remain separately
visible. Provenance mismatch rejects scoring rather than quietly dropping data.
Returned-model availability is counted; a missing provider model is not invented.
Missing records from a stopped run count as errors. Labels do not support numeric
location/evidence-text accuracy: inspect those manually and state the limitation.

## Bounded failure audit and publishing

After authorized inference, inspect a few local FP/FN/uncertain/category-error
examples. Record whether errors involve insignificant marks, texture/confounders,
subtle conditions, ambiguity or category confusion. These are audit categories,
not claims of observed current-model failures. The historical tiny-speck false
positive is a motivation from baseline sanity testing, not a current-model result.

Publish only reviewed aggregate counts/denominators and paraphrased, non-identifying
failure descriptions. Do not copy raw predictions, private IDs/hashes, paths,
addresses, screenshots or apartment images into documentation. Keep development
and held-out results separate. Do not invent results to fill this section.

Next manual step: collect/label independent real held-out scenes, especially clean
negatives; validate the manifest and review scene grouping, then approve a bounded
model/run budget explicitly. Documentation polish and final fresh-clone setup
validation belong to later checkpoints.
