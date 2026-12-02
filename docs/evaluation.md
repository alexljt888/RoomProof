# Bounded application AI evaluation

## Question and current status

How well does the current RoomProof analyzer propose visible property conditions,
and how useful are those proposals against human inspection judgments?

One frozen held-out application evaluation is complete: **20 real images**, human
labels frozen before inference, one attempt per image, no retries or prompt tuning.
The requested and returned model was `gpt-6-luna` for all 20 predictions. Historical
smoke checks establish integration only. The frozen `baseline_v1` remains a separate
target; its results are not used for these application accuracy claims.

The 20 earlier development images remain separate (20 visible-mark positives;
14 reportable and 6 non-reportable). Held-out labels contain 17 visible-mark
positives and 3 negatives; 11 reportable and 9 non-reportable; no human-uncertain
examples. Scene independence is human-reported for 20 physical scenes. No exact
image duplicates or exact hash overlaps with development were found.

## Held-out results and limits

**Bounded evidence, not broad accuracy proof:** only 20 images, only 3 clean
negatives, no human-uncertain examples, sparse category support, and human-reported
scene independence. Category metrics are per-image presence, not localization.
The reported precision/recall/F1/FPR exclude abstentions; read them with coverage.

All **20/20** predictions passed structured-output and provenance checks, with
zero API/image/validation errors. There were **18/20 decisive outputs (90%
coverage)** and **2/20 uncertain outputs (10% abstention)**.

| Measure | Visible-mark detection | Proposal usefulness |
|---|---:|---:|
| TP / FP / TN / FN | 17 / 1 / 0 / 0 | 11 / 7 / 0 / 0 |
| Precision | 17/18 = 94.4% | 11/18 = 61.1% |
| Recall | 17/17 = 100% | 11/11 = 100% |
| F1 | 34/35 = 97.1% | 22/29 = 75.9% |
| Decisive-negative FPR | 1/1 = 100% | 7/7 = 100% |

Of the **three clean negatives, one was a false positive and two were
abstentions**. None received a clean negative decision. Thus the 100% visible-mark
FPR has a denominator of just one decisive clean example; it is not a stable
estimate of general clean-surface performance. The usefulness FPR likewise
excludes those two abstentions from the nine human non-reportable images.

Proposal usefulness compares positive proposals against human reportability
judgments; it is **not an autonomous AI reportability decision**. In this small
benchmark the model identified visible abnormalities strongly at image level
(all 17 positive images), but was much less selective about useful inspection
proposals. All six visible-but-non-reportable examples also received positive
proposals. This supports RoomProof's mandatory human-review design. Image-level
recall does not mean every individual defect or category was identified correctly.

Representative failures were a clean-negative false positive, clean-negative
abstentions, over-proposal on insignificant marks, and category confusion involving
scuff, scratch, chip, chipped_paint, hole, stain and dirt. Raw descriptions, image
IDs and private evidence remain local. These are observations from one frozen run,
not reasons to relabel its ground truth or tune against the held-out set.

## Labels and split policy

Reuse `ml/evaluation/schema.py` and the labeling rules in the
[annotation guide](../ml/evaluation/annotation_guide.md). That guide's baseline
runner commands are historical; use the application commands below for this target.
Real images, manifests, labels and raw outputs must not be committed. The completed
held-out dataset and run live outside the repository; ignored `ml/data/` and
`ml/results/` remain available for existing local development workflows.

For a future independently authorized evaluation:

1. Create a private directory outside the checkout, with an `images/` subdirectory.
   Use real, human-labeled JPEG/PNG images, never synthetic primary accuracy evidence.
   Include clean surfaces, reportable conditions, insignificant marks and confounders
   without forcing labels to fit a desired balance. Preserve original source bytes.
2. Create `manifest.jsonl`: one record per image with opaque `image_id`, relative
   `path` beneath the manifest directory, actual file `sha256`, `split: "held_out"`,
   and human-confirmed opaque `scene_group`. Related views/crops share a group and
   must not overlap development scenes. Check hashes against development separately
   when using separate manifests; exact hashes cannot detect near-duplicates.
3. Label without viewing predictions. Write `labels.jsonl` using `image_id`,
   `visible_mark`, `reportable_damage`, and `observations`. Each observation has
   `category`, `surface`, `reportable`, and optional `note`; image-level `note` and
   `quality_issues` are optional. Use yes/no/uncertain honestly. Validate consistency
   with the existing schema; do not invent labels for ambiguous categories.
4. Validate complete ID coverage, scene grouping, files, hashes and label values.
   Also check actual JPEG/PNG decoding and `prepare_image` output against the
   20 MiB prepared bound. The completed dataset used orientation-correct,
   proportionally downsampled 3072 × 4096 JPEG evaluation copies of real photos;
   originals were preserved. The application preparation path then ran unchanged.
5. Compute and privately retain manifest/labels SHA-256 hashes **before inference**.
   Freeze the files, approve the exact model/count, and use a new run directory.
   After scoring, freeze config/prediction/metric hashes as well. Archive the exact
   code revision and any working-tree patch: this run used the uncommitted external
   output-location patch, while production implementation hashes matched saved provenance.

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

The completed run used `gpt-6-luna`. Configuration: detail=high, 20 MiB
prepared-image bound, 90-second timeout, max_retries=0, store=false, no
max_output_tokens override. There was no model tournament. Future availability
and cost are not guaranteed by these results. Each image permits at most one
request; the harness stops at the first failed record without automatic retries,
resume or fallback model.

An explicit `--output-dir` selects a new private run directory, including outside
the repository. An existing directory is rejected to prevent mixing/overwriting.
Without this option, the compatible default remains
`ml/results/application_observations_v1_<run_id>/`. Artifacts are:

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

Set these placeholders to your private dataset and a **new** run directory;
no private dataset is required in Git:

```sh
roomproof_dataset="/path/to/private/heldout"
roomproof_run="$roomproof_dataset/results/application_run_01"
python -m ml.evaluation.schema --manifest "$roomproof_dataset/manifest.jsonl" --labels "$roomproof_dataset/labels.jsonl" --check-images
shasum -a 256 "$roomproof_dataset/manifest.jsonl" "$roomproof_dataset/labels.jsonl"
python scripts/test_offline.py ml
```

**Inference requires separate explicit authorization. Do not rerun the completed
held-out experiment.** `OPENAI_API_KEY` must already be securely set in the process
environment; the harness does not load `.env`. Never commit or print the key.
Confirm the selected split's image count before running; the flag is not a quota.
The completed run selected exactly 20 images.

```sh
python -m ml.evaluation.application run \
  --manifest "$roomproof_dataset/manifest.jsonl" \
  --labels "$roomproof_dataset/labels.jsonl" \
  --split held_out --model gpt-6-luna \
  --output-dir "$roomproof_run" --authorize-real-inference
```

Score an existing run offline, using its exact frozen manifest/labels. This does
not invoke the analyzer or provider. It writes `metrics.json` in that run directory;
archive any frozen metrics before deliberately regenerating them.

```sh
python -m ml.evaluation.application score \
  --manifest "$roomproof_dataset/manifest.jsonl" \
  --labels "$roomproof_dataset/labels.jsonl" --run "$roomproof_run"
shasum -a 256 "$roomproof_run/config.json" "$roomproof_run/predictions.jsonl" "$roomproof_run/metrics.json"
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

Publish only reviewed aggregate counts/denominators and paraphrased, non-identifying
failure descriptions. Do not copy raw predictions, private IDs/hashes, paths,
addresses, screenshots or apartment images into documentation. Keep development
and held-out results separate. The historical tiny-speck baseline sanity finding
is distinct from this current-application evaluation.

The evaluation supports a bounded portfolio explanation of detection, over-proposal
and mandatory human review. It does not establish pre-existing damage, liability,
legal reportability or performance across all apartments. No further inference or
held-out-driven prompt/model tuning is part of closing this checkpoint.
