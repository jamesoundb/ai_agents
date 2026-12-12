# gemma-worker

Local **Google Gemma 4** offload worker for `ai_agents` (stdlib-only Python 3, zero pip dependencies).

Offloads routine, low-risk text generation and `ai-task` choreography to a local Ollama (or
OpenAI-compatible `llama-server`) endpoint so frontier models (Claude, Gemini) do not spend cloud
tokens on slugs, worklog notes, task digests, commit messages, MR/PR descriptions, or summarizing
deterministic script output.

## Local Setup (Linux user-space, no root required)

1. Install Ollama (user-space tarball or `curl -fsSL https://ollama.com/install.sh | sh`):
   ```bash
   mkdir -p ~/ai_workflow/gemma/ollama ~/.local/bin
   curl -fSL https://github.com/ollama/ollama/releases/latest/download/ollama-linux-amd64.tar.zst \
     -o /tmp/ollama.tar.zst
   tar --zstd -xf /tmp/ollama.tar.zst -C ~/ai_workflow/gemma/ollama
   rm -f /tmp/ollama.tar.zst
   ln -sf ~/ai_workflow/gemma/ollama/bin/ollama ~/.local/bin/ollama
   ```
2. Run Ollama as a local-only systemd user service (`~/.config/systemd/user/ollama.service`):
   ```ini
   [Unit]
   Description=Ollama local LLM service (user-space)
   After=network-online.target

   [Service]
   ExecStart=%h/.local/bin/ollama serve
   Restart=always
   RestartSec=3
   Environment="OLLAMA_HOST=127.0.0.1:11434"
   Environment="OLLAMA_KEEP_ALIVE=5m"
   Environment="OLLAMA_FLASH_ATTENTION=1"
   Environment="OLLAMA_KV_CACHE_TYPE=q8_0"

   [Install]
   WantedBy=default.target
   ```
   Enable and start:
   ```bash
   systemctl --user daemon-reload
   systemctl --user enable --now ollama.service
   ```
   > **Intel iGPU note:** On Intel Iris Xe / Arc integrated GPUs, Ollama drops the iGPU unless
   > `OLLAMA_VULKAN=1` and `OLLAMA_IGPU_ENABLE=1` are set. Benchmark CPU (AVX-512) vs Vulkan iGPU
   > with `scripts/run.sh bench` and keep whichever delivers higher generation tok/s on your RAM.
3. Pull Gemma 4:
   ```bash
   ollama pull gemma4:e2b   # ~3.5 GB, fastest for lightweight worker ops (recommended default)
   # Optional higher-capacity variant for 16+ GB RAM machines:
   ollama pull gemma4:e4b
   ```
4. Verify:
   ```bash
   skills/gemma-worker/scripts/run.sh status
   skills/gemma-worker/scripts/run.sh bench
   ```

## Configuration

| Environment variable | Default | Purpose |
|---|---|---|
| `GEMMA_API_URL` | `http://127.0.0.1:11434` | Ollama base URL, or an OpenAI-compatible URL ending in `/v1` (e.g. `http://127.0.0.1:8080/v1` for `llama-server`) |
| `GEMMA_MODEL` | `gemma4:e2b` | Model tag to invoke |
| `GEMMA_TIMEOUT` | `120` | HTTP request timeout in seconds |
| `GEMMA_THINK` | `0` | Set to `1` to enable Gemma 4 thinking mode (slower, rarely needed for lightweight ops) |
| `AI_WORKSPACE` | auto-discovered | Same workspace override as `ai-task` |

## Safety & Design Guarantees

- **Word-for-word instructions:** `task-start` writes the user's exact request to
  `.ai/instructions/<slug>.md` without summarizing it; Gemma only derives `slug` and `title`.
- **Never commits or pushes:** `commit-msg` prints the drafted message only.
- **Safe MR/PR preview by default:** `mr-draft` / `pr-draft` prints the drafted title and body;
  `glab mr create` / `gh pr create` runs only when `--submit` is explicitly passed.
- **Graceful fallback:** if the local server is stopped, `status` exits `1` and callers fall back
  to `.ai/bin/ai-task` directly.

## Tests

```bash
python3 -m unittest discover -s skills/gemma-worker/tests -v
```
