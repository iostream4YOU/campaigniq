#!/bin/sh
# Start the local Ollama server for this solution: loopback only, cloud models off, one model, one request at a time.
# Flash attention and a q8_0 KV cache shrink the context's memory so a 4B model stays on the M2 GPU within 8 GB.
OLLAMA_BIN="${OLLAMA_BIN:-$(command -v ollama || echo /Applications/Ollama.app/Contents/Resources/ollama)}"
export OLLAMA_HOST=127.0.0.1:11434
export OLLAMA_NO_CLOUD=1
export OLLAMA_MAX_LOADED_MODELS=1
export OLLAMA_NUM_PARALLEL=1
export OLLAMA_KEEP_ALIVE="${OLLAMA_KEEP_ALIVE:-10m}"
export OLLAMA_FLASH_ATTENTION=1
export OLLAMA_KV_CACHE_TYPE=q8_0
exec "$OLLAMA_BIN" serve
