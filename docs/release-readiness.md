# Release checklist

## Before publishing

- Confirm who owns the project and all contributed code, then add the approved project license.
  Do not inherit another project's license or imply affiliation with Higgsfield or MiniMax.
- Verify current and historical Git content across all branches and tags, including archives and
  binary files. Review scan matches without reposting candidate secrets. Rotate any validated
  secrets, then remove them from the release history. A cloud backup is not a release artifact.
- Use only fictional prompts, footage and assets in public fixtures. Private creative briefs and
  references to real campaigns in local QA do not belong in a public export. Review the private
  QA harnesses before publishing this history; a clean reviewed snapshot is preferable.
- Inventory the exact pinned model, LoRA and ComfyUI-node revisions. Review their redistribution,
  deployment and commercial-use terms; pulling a weight at install time does not relicense it.
  Base checkpoints and the upscaler use MiniMax H3 community terms, not this project's code license.
  Review every community fine-tune and the optional Director face-analysis assets separately;
  exclude anything that cannot be cleared.
- Verify fresh-host setup, render and upscale on a dedicated supported GPU. CPU mock success
  does not certify model performance, quality, or production security.
- Keep the no-GPU demo disconnected from any live backend. For GPU hosting, keep services on
  loopback; use SSH or a private authenticated TLS ingress and document the single-user boundary.

## Upstream terms and pins

- [MiniMax H3 repository](https://github.com/MiniMax-AI/MiniMax-H3)
- [Comfy-Org MiniMax H3 model card](https://huggingface.co/Comfy-Org/MiniMax-H3)
- [Regenerate-2K-IC model card](https://huggingface.co/Efficient-Large-Model/Open-H3-Regenerate-2K-IC)
- [OpenH3-IR repository](https://github.com/ruashots/ComfyUI-OpenH3-IR)
- [Weights lockfile](../models.lock) and [ComfyUI nodes lockfile](../comfyui/nodes.lock)
