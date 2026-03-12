#!/usr/bin/env bash
set -euo pipefail

# Run from repository root: workload-construction-2
PKG_DIR="semi-template-extraction"
RAW_DIR="$PKG_DIR/data/raw"
PREPROCESSED_DIR="$PKG_DIR/data/preprocessed"
VALIDATED_DIR="$PKG_DIR/data/validated"

# raw is user input only
if [ ! -d "$RAW_DIR/EHRSQL" ]; then
  echo "Missing input: $RAW_DIR/EHRSQL" >&2
  exit 1
fi
if [ ! -d "$RAW_DIR/ScienceBenchmark" ]; then
  echo "Missing input: $RAW_DIR/ScienceBenchmark" >&2
  exit 1
fi
if [ ! -f "$RAW_DIR/BIRD/dev.json" ]; then
  echo "Missing input: $RAW_DIR/BIRD/dev.json" >&2
  exit 1
fi

mkdir -p "$PREPROCESSED_DIR" "$VALIDATED_DIR"

# preprocess outputs
python "$PKG_DIR/src/datasets/preprocess_ehrsql.py" \
  --src-path "$RAW_DIR/EHRSQL" \
  --dst-path "$PREPROCESSED_DIR"

python "$PKG_DIR/src/datasets/preprocess_sciencebenchmark.py" \
  --src-path "$RAW_DIR/ScienceBenchmark" \
  --dst-path "$PREPROCESSED_DIR"

python "$PKG_DIR/src/datasets/preprocess_bird.py" \
  --src-path "$RAW_DIR/BIRD/dev.json" \
  --dst-path "$PREPROCESSED_DIR" \
  --split dev

# validate/fix outputs
python "$PKG_DIR/src/datasets/validate_and_fix_templates.py" \
  --input-dir "$PREPROCESSED_DIR" \
  --output-dir "$VALIDATED_DIR"

python "$PKG_DIR/src/datasets/validate_and_fix_templates_bird.py" \
  --input-dir "$PREPROCESSED_DIR" \
  --output-dir "$VALIDATED_DIR"
