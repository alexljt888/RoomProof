"""Bounded current-adapter evaluation. Import/scoring never constructs a client."""
import argparse
from dataclasses import asdict
from datetime import datetime, timezone
import hashlib
import json
import logging
from importlib.metadata import version
import os
from pathlib import Path
import subprocess
from typing import Literal
from uuid import uuid4

from pydantic import Field

from backend.app.domain import AnalysisProvenance, FailureCode, Inspection, Photo, PropertyDetails, Room
from backend.app.images import ImageError, InMemoryImageSource, PREPARATION_VERSION
from backend.app.inference import AnalyzerContractError, AnalyzerFailure
from backend.app.openai_analyzer import (ANALYZER_ID, ANALYZER_VERSION, AnalyzerConfig,
    OpenAIPhotoAnalyzer, PROMPT, PROMPT_SHA256, PROMPT_VERSION, ProviderResult,
    SCHEMA_SHA256, SCHEMA_VERSION)
from ml.evaluation.evaluate import evaluate, ratio
from ml.evaluation.schema import (DATA_CONTRACT_VERSION, EvaluationResult, Prediction,
    StrictModel, file_hash, load_dataset, read_jsonl)

TARGET = 'application_observations_v1'
ROOT = Path(__file__).resolve().parents[2]
BOUND = 20971520


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(',', ':'),
                                     ensure_ascii=False).encode()).hexdigest()


class Record(StrictModel):
    image_id: str = Field(pattern=r'^img_?[0-9]+$')
    target: Literal['application_observations_v1'] = TARGET
    run_id: str
    timestamp: str
    prediction: Prediction
    provenance: dict


def configuration(manifest, labels, split, model):
    AnalyzerConfig(model=model, max_prepared_image_bytes=BOUND)
    images, truth = load_dataset(manifest, labels, check_images=True)
    selected = {key: value for key, value in images.items() if value.split == split}
    if split not in ('development', 'held_out') or not selected:
        raise ValueError('Select a nonempty development or held_out split')
    try:
        commit = subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=ROOT,
                                        stderr=subprocess.DEVNULL, text=True).strip()
    except (OSError, subprocess.CalledProcessError):
        commit = None
    config = dict(target=TARGET, data_contract_version=DATA_CONTRACT_VERSION,
                  run_id=uuid4().hex, timestamp=datetime.now(timezone.utc).isoformat(),
                  git_commit=commit, split=split, image_ids=list(selected),
                  dataset_hash=file_hash(manifest), labels_hash=file_hash(labels),
                  analyzer_id=ANALYZER_ID, analyzer_version=ANALYZER_VERSION,
                  model=model, prompt=PROMPT, prompt_hash=PROMPT_SHA256,
                  prompt_version=PROMPT_VERSION, output_schema=ProviderResult.model_json_schema(),
                  schema_hash=SCHEMA_SHA256, schema_version=SCHEMA_VERSION,
                  preparation_version=PREPARATION_VERSION, detail='high',
                  max_prepared_image_bytes=BOUND, timeout_seconds=90.0, max_retries=0,
                  store=False,
                  package_versions={name: version(name) for name in ('openai', 'pydantic', 'Pillow')},
                  implementation_hashes={name: file_hash(ROOT / 'backend/app' / name)
                      for name in ('openai_analyzer.py', 'images.py', 'inference.py', 'domain.py')})
    config['config_hash'] = digest(config)
    return config, selected, truth


def analyze_bytes(image_id, content, client, config):
    """Use the real adapter/preparation path, with synthetic domain metadata only."""
    photo = Photo(Room(Inspection(PropertyDetails('Evaluation'), 'Evaluation'), 'Evaluation'),
                  'evaluation.png', 'image/png')
    source = InMemoryImageSource()
    analyzer = OpenAIPhotoAnalyzer(source, client, AnalyzerConfig(
        model=config['model'], timeout_seconds=config['timeout_seconds'],
        max_prepared_image_bytes=config['max_prepared_image_bytes']))
    provenance = analyzer.configured_provenance
    try:
        source.bind(photo.id, content)
        execution = analyzer.analyze(photo)
        provenance = execution.provenance
        output = execution.output
        result = EvaluationResult(
            assessment={'findings_present': 'damage_present',
                        'no_visible_findings': 'no_visible_damage',
                        'uncertain': 'uncertain'}[output.outcome.value],
            findings=[dict(category=f.category.value, surface=f.surface.value,
                           location=f.location, evidence=f.description, certainty=f.certainty.value)
                      for f in output.findings], limitations=list(output.limitations))
        prediction = Prediction(image_id=image_id, status='ok', result=result)
    except AnalyzerContractError as error:
        provenance = error.provenance or provenance
        prediction = Prediction(image_id=image_id, status='invalid_response', error_type='invalid_response')
    except AnalyzerFailure as error:
        provenance = error.provenance or provenance
        status = 'image_error' if error.code == FailureCode.UNREADABLE_IMAGE else 'api_error'
        prediction = Prediction(image_id=image_id, status=status, error_type=error.code.value)
    except ImageError:
        prediction = Prediction(image_id=image_id, status='image_error', error_type='unreadable_image')
    return Record(image_id=image_id, run_id=config['run_id'],
                  timestamp=datetime.now(timezone.utc).isoformat(),
                  prediction=prediction, provenance=asdict(provenance))


def score(manifest, labels, run_dir):
    """Score saved records only. Reject mixed runs and mismatched provenance."""
    config = json.loads((run_dir / 'config.json').read_text())
    if config.get('target') != TARGET or config.get('data_contract_version') != DATA_CONTRACT_VERSION:
        raise ValueError('Incompatible evaluation target/data contract')
    if config.get('config_hash') != digest({k: v for k, v in config.items() if k != 'config_hash'}):
        raise ValueError('Run configuration changed')
    if (hashlib.sha256(config['prompt'].encode()).hexdigest() != config['prompt_hash']
            or digest(config['output_schema']) != config['schema_hash']):
        raise ValueError('Prompt/schema hash mismatch')
    images, truth = load_dataset(manifest, labels)
    if config['dataset_hash'] != file_hash(manifest) or config['labels_hash'] != file_hash(labels):
        raise ValueError('Dataset/labels changed since inference')
    selected = {key: value for key, value in truth.items() if images[key].split == config['split']}
    if not selected or set(selected) != set(config['image_ids']):
        raise ValueError('Split membership changed')
    records = read_jsonl(run_dir / 'predictions.jsonl', Record)
    predictions = {}
    for key, record in records.items():
        if record.run_id != config['run_id'] or record.prediction.image_id != key or key not in selected:
            raise ValueError('Prediction belongs to another run/image/split')
        provenance = AnalysisProvenance(**record.provenance).validated()
        expected = dict(analyzer_id=config['analyzer_id'], analyzer_version=config['analyzer_version'],
                        requested_model=config['model'], prompt_version=config['prompt_version'],
                        prompt_sha256=config['prompt_hash'], schema_version=config['schema_version'],
                        schema_sha256=config['schema_hash'], preparation_version=config['preparation_version'])
        provenance.extends(AnalysisProvenance(**expected))
        if record.prediction.status == 'ok' and (
                provenance.original_sha256 != images[key].sha256 or not provenance.prepared_sha256):
            raise ValueError('Successful result missing/mismatched image provenance')
        predictions[key] = record.prediction
    report = evaluate(selected, predictions)
    report.update(target=TARGET, run_id=config['run_id'], split=config['split'],
                  config_hash=config['config_hash'],
                  scope='Current application adapter: five surfaces, eight categories; no localization scoring.')
    attempted = sum(p.status != 'image_error' for p in predictions.values())
    report['structured_output_validity'] = ratio(sum(p.status == 'ok' for p in predictions.values()), attempted)
    report['provenance_validity'] = ratio(len(records), len(records))
    report['provider_model_available'] = ratio(sum(bool(r.provenance.get('provider_model'))
        for r in records.values() if r.prediction.status == 'ok'),
        sum(p.status == 'ok' for p in predictions.values()))
    report['definitions'] = {
        'binary': 'Decisive cases only; read alongside coverage, abstention, errors and human-uncertain counts.',
        'reportable_damage': 'Proposal usefulness/alignment with human labels, NOT an AI reportability decision.',
        'category': 'Clear per-image category presence on decisive cases; support excludes abstentions/errors.',
        'validity': 'Typed successful outputs / attempted calls; provenance rejects invalid records before scoring.',
        'location': 'Labels do not support quantitative location/evidence-text scoring; manual audit only.',
    }
    return report


def run(manifest, labels, split, model, authorize=False, output_dir=None):
    if not authorize:
        raise ValueError('Real inference requires explicit authorization flag')
    config, selected, _ = configuration(manifest, labels, split, model)
    key = os.environ.get('OPENAI_API_KEY', '').strip()
    if not key:
        raise ValueError('OPENAI_API_KEY must be present in the process environment')
    from openai import OpenAI
    for name in ('openai', 'httpx', 'httpcore'):
        logging.getLogger(name).setLevel(logging.CRITICAL)
    output = (Path(output_dir).expanduser() if output_dir is not None else
              ROOT / 'ml' / 'results' / (TARGET + '_' + config['run_id']))
    # Require a new directory, including for external runs; never mix/overwrite runs.
    output.mkdir(parents=True)
    (output / 'config.json').write_text(json.dumps(config, indent=2) + '\n')
    with OpenAI(api_key=key, base_url='https://api.openai.com/v1',
                timeout=90.0, max_retries=0) as client, (output / 'predictions.jsonl').open('x') as stream:
        for entry in selected.values():
            content = (manifest.parent / entry.path).read_bytes()
            if hashlib.sha256(content).hexdigest() != entry.sha256:
                raise ValueError('Image changed after preflight')
            record = analyze_bytes(entry.image_id, content, client, config)
            stream.write(record.model_dump_json() + '\n')
            stream.flush()
            # Partial runs stay scoreable; missing records count as errors. No retry/resume.
            if record.prediction.status != 'ok':
                break
    return output


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=['run', 'score'])
    parser.add_argument('--manifest', type=Path, required=True)
    parser.add_argument('--labels', type=Path, required=True)
    parser.add_argument('--split', choices=['development', 'held_out'])
    parser.add_argument('--model')
    parser.add_argument('--authorize-real-inference', action='store_true')
    parser.add_argument('--run', type=Path)
    parser.add_argument('--output-dir', type=Path,
                        help='New run directory (may be external); defaults to a unique ml/results/ directory')
    args = parser.parse_args()
    if args.action == 'run':
        if not args.split or not args.model:
            parser.error('run requires --split and --model')
        run(args.manifest, args.labels, args.split, args.model, args.authorize_real_inference,
            output_dir=args.output_dir)
        print('Saved config.json and predictions.jsonl in the local run directory.')
    else:
        if args.output_dir is not None:
            parser.error('score uses --run, not --output-dir')
        if not args.run:
            parser.error('score requires --run')
        args.run = args.run.expanduser()
        if not args.run.is_dir() or not all(
                (args.run / name).is_file() for name in ('config.json', 'predictions.jsonl')):
            parser.error('score requires an existing run directory with config.json and predictions.jsonl')
        report = score(args.manifest, args.labels, args.run)
        (args.run / 'metrics.json').write_text(json.dumps(report, indent=2) + '\n')
        print('Saved local metrics.json; review privacy before publishing aggregates.')


if __name__ == '__main__':
    main()
