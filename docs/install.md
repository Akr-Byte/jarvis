# Installing Jarvis

Jarvis is distributed in two forms:

1. **PyPI package** — recommended for developer machines. Install with `pipx` or `pip` and run `jarvis` from any directory.
2. **Standalone executable** — recommended for machines where Python is not desired. Download a release binary and run it directly.

## Current release: 0.13.0

Jarvis runs the agent loop and tools locally and calls `jarvis-inference` directly for model requests. The inference URL includes `/v1`. Jarvis pins the published `jarvis-agent-core==0.20.0` release.

The `AgentClient` SDK supports remote AI Stack runs with Protocol v1 headers and W3C `traceparent` propagation, but the `jarvis` CLI currently exposes only local execution; the `cloud` command is rejected with an explicit message. `config-doctor` reports effective local/remote readiness without printing secrets.

Jarvis connects to the separately deployed `jarvis-inference` HTTP API; it does not install the gateway as a Python dependency. Verify the deployed gateway source commit or image digest and API compatibility. If you deploy a prebuilt GHCR image, use a published immutable tag or digest; a release is not required when building the gateway from source.

## PyPI installation

### pipx (recommended)

```bash
python3 -m pip install --user pipx
python3 -m pipx ensurepath
pipx install jarvis-agent-cli
jarvis --version
```

Upgrade:

```bash
pipx upgrade jarvis-agent-cli
```

Remove:

```bash
pipx uninstall jarvis-agent-cli
```

### pip

Use an existing virtual environment when possible:

```bash
python3 -m pip install jarvis-agent-cli
jarvis --version
```

Upgrade with `python3 -m pip install --upgrade jarvis-agent-cli`.

## Standalone releases

Each tagged release publishes binaries for:

- Linux amd64
- macOS arm64
- Windows amd64

The release also contains SHA256 checksums and build-provenance attestations.

Download the correct executable from the GitHub Releases page, then on Linux/macOS:

```bash
chmod +x ./jarvis-*
./jarvis-* --version
```

On Windows, run the `.exe` from PowerShell or Command Prompt.

## Configuration

For normal local repository work, configure the dedicated inference gateway:

```bash
export INFERENCE_BASE_URL=http://<inference-vm-ip>:8080/v1
export INFERENCE_API_KEY=<your-inference-secret>
export JARVIS_MODEL=qwen3-30b-a3b-q6
jarvis model-doctor
jarvis "review this repository and fix the highest-impact issue"
```

Bare tasks use the standalone local agent. The agent loop, repository tools, approvals and verification run on the client machine. Only model requests leave that machine for the inference gateway. Keep port 8080 restricted to trusted clients on your private network.

Jarvis has no AI Stack URL or API-key configuration. Set `INFERENCE_BASE_URL` and `INFERENCE_API_KEY` for direct model access.

Never commit API keys or production secrets to the repository.

## Development

Clone the repository only when modifying Jarvis itself:

```bash
git clone https://github.com/abdullahalrifat/jarvis.git
cd jarvis
python3 -m pip install -e .
```

## Release process

A version bump in `src/jarvis_cli/__init__.py` followed by a merge to `main` triggers the release workflow. The workflow builds:

- a Python wheel and source distribution;
- standalone executables;
- SBOMs and SHA256 checksums;
- build-provenance attestations;
- a GitHub Release.

PyPI publishing uses GitHub Actions Trusted Publishing through the repository's `pypi` environment and the corresponding PyPI trusted publisher configuration.