#!/bin/bash
#SBATCH --job-name=docflow-qwen14b
#SBATCH --output=logs/%x-%j.out
#SBATCH --time=04:00:00
#SBATCH --mem=64G
#SBATCH --cpus-per-task=8
#SBATCH --gres=gpu:1
export PATH=${VLLM_ENV:?set VLLM_ENV}/bin:$PATH HF_HOME=${HF_HOME:?set HF_HOME} HF_HUB_OFFLINE=1
python -c "import torch; assert torch.cuda.is_available()" 2>/dev/null || export LD_LIBRARY_PATH=${CUDA_COMPAT:-/usr/local/cuda/compat}:$LD_LIBRARY_PATH
echo "node=$(hostname) gpu=$(nvidia-smi --query-gpu=name --format=csv,noheader)"
L=${LOG_DIR:-$PWD/logs}/docflow-qwen14b-$SLURM_JOB_ID; mkdir -p $L
PORT=8011

# 1) serve the open-weights model (fp16: RTX 8000 has no bf16)
vllm serve Qwen/Qwen2.5-14B-Instruct --dtype half --max-model-len 16384 --gpu-memory-utilization 0.90 \
  --port $PORT --host 127.0.0.1 --served-model-name qwen2.5-14b-instruct --seed 7 \
  --enable-auto-tool-choice --tool-call-parser hermes > $L/vllm.log 2>&1 &
VPID=$!
trap 'kill $VPID 2>/dev/null' EXIT
for i in $(seq 1 180); do curl -sf 127.0.0.1:$PORT/v1/models >/dev/null && break; sleep 5; done
if ! curl -sf 127.0.0.1:$PORT/v1/models >/dev/null; then echo "vLLM did not become ready"; grep -iE "error|exception" $L/vllm.log | tail -20; exit 1; fi
echo "vLLM ready after ~$((i*5))s"

# 2) evaluation harness against it (same code path as Azure, OpenAI-compatible provider)
cd ${DOCFLOW_DIR:?set DOCFLOW_DIR}
export DOCFLOW_LLM_PROVIDER=openai_compatible OPENAI_BASE_URL=http://127.0.0.1:$PORT/v1 OPENAI_API_KEY=local OPENAI_MODEL=qwen2.5-14b-instruct
for spec in "qwen14b-sk|--guard|sk" "qwen14b-sk-noguard|--no-guard|sk" "qwen14b-langgraph|--guard|langgraph"; do
  IFS='|' read -r NAME GUARD AGENT <<< "$spec"
  echo "=== $NAME"
  .venv/bin/docflow eval --name $NAME --backend openai --concurrency 8 $GUARD --agent $AGENT \
    --notes "Qwen2.5-14B-Instruct fp16 on vLLM, RTX 8000 (1 GPU)" > $L/eval-$NAME.log 2>&1
  grep -E '"(task_accuracy|tool_selection_accuracy|groundedness|first_attempt_groundedness|field_accuracy|critical_false_approvals|manual_processing_reduction|errors)"' $L/eval-$NAME.log
done
echo "logs: $L"
