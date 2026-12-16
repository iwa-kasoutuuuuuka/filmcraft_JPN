#!/usr/bin/env bash
# One character, start to finish with the settings that worked best for YUJ (variant D):
# build -> prepare -> cluster styles (k=6) -> LoRA train (style gain 3, learned style vectors, 4 epochs).
#   bash tools/qwen3_ft/run_character.sh MON mon      # CODE and the speaker name
# Data and outputs go to G:/Gtemp/qwen_ft/<CODE>2 (outside the repository). Personal study only.
set -u
CODE="$1"; NAME="$2"
PY=tools/qwen3-tts/.venv/Scripts/python.exe
OUT="${BASE:-G:/Gtemp/qwen_ft}/${CODE}${SUFFIX:-2}"
mkdir -p "$OUT"
# META / WAVS select another dataset (default: Lost One). Burst Error: META=D:/Gtemp/qwen_ft/burst/dataset/meta.jsonl
# WAVS=D:/Gtemp/qwen_ft/burst/dataset/wavs (made by burst_meta.py, then lo_train_data.py asr).
$PY tools/qwen3_ft/build_dataset.py --meta "${META:-G:/Gtemp/lostone_train/dataset/meta.jsonl}" \
    --wavs "${WAVS:-G:/Gtemp/lostone_train/dataset/wavs}" --code "$CODE" --out "$OUT" --require-asr ${BUILD_ARGS:-} || exit 1
$PY -I tools/qwen3_ft/finetune.py prepare --data "$OUT/raw.jsonl" --out "$OUT/train.jsonl" || exit 1
$PY tools/qwen3_ft/cluster_styles.py --raw "$OUT/raw.jsonl" --train "$OUT/train.jsonl" --k ${K:-7} --min-group ${MG:-25} || exit 1
$PY -I tools/qwen3_ft/finetune.py train --data "$OUT/train.jsonl" --out "$OUT/run_D" --name "$NAME" --epochs 4 \
    --ref-mode style --style-gain 3 --learn-styles --style-lr 1e-3 || exit 1
echo "done $CODE"
