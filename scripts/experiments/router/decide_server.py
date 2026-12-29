"""NanoJev or TinyJev on the processor, behind a pipe: one JSON request a line in, one answer out.

It needs its own environment (torch, transformers, tinyjev), so the other scripts start it as a
program. NanoJev's own loader asks for an NVIDIA card. `nano` below builds the same model from its
own class on the processor, in fp32.

    python decide_server.py tiny MODEL_DIR | nano CODE_DIR MODEL_DIR
"""

# ruff: noqa: PLC0415  each model imports its own libraries
import json
import os
import sys
import time
from pathlib import Path
from typing import Any

os.environ["HF_HUB_OFFLINE"] = "1"


def tiny(folder: str) -> Any:
    import tinyjev

    agent = tinyjev.load(folder, backend="torch", device="cpu")
    return lambda request: agent.predict(request)["states"][0]["answers"]


def nano(code: str, folder: str) -> Any:
    sys.path.insert(0, code)
    import predict_toy_decisions as p  # type: ignore[import-not-found]
    import torch
    from safetensors.torch import load_file
    from transformers import AutoConfig, AutoModel, AutoTokenizer

    root = Path(folder)
    run = p.read_json(root / "config.json")
    body = AutoConfig.from_pretrained(str(root / "backbone_config"), local_files_only=True)
    body.use_cache = False
    model = p.load_decision_model_class()(
        AutoModel.from_config(body, attn_implementation="sdpa").float(), run["set_head"]
    )
    model.load_state_dict(load_file(str(root / "best.safetensors")), strict=True)
    engine = p.DecisionPredictor.__new__(p.DecisionPredictor)
    vars(engine).update(
        model=model.eval(),
        tokenizer=AutoTokenizer.from_pretrained(str(root / "tokenizer"), local_files_only=True),
        root=root,
        run_config=run,
        limit=run["max_length"],
        device=torch.device("cpu"),
        precision="fp32",
        disable_native_triton=False,
        inference_calls=0,
        _torch=torch,
    )

    def ask(request: dict[str, Any]) -> Any:
        questions = {
            k: {**q, "type": "boolean" if q["type"] == "noul" else q["type"]}
            for k, q in request["questions"].items()
        }
        state = {"id": "a", "state": request["state"], "questions": questions}
        return engine.predict({"states": [state]})["states"][0]["answers"]

    return ask


def main() -> None:
    kind, *folders = sys.argv[1:]
    ask = {"tiny": tiny, "nano": nano}[kind](*folders)
    out = sys.stdout
    sys.stdout = sys.stderr  # nothing a library prints may mix with the answers
    print("ready", file=out, flush=True)
    for line in sys.stdin:
        started = time.perf_counter()
        try:
            found = {"answers": ask(json.loads(line))}
        except Exception as exc:
            found = {"error": f"{type(exc).__name__}: {exc}"}
        found["ms"] = (time.perf_counter() - started) * 1000
        print(json.dumps(found), file=out, flush=True)


if __name__ == "__main__":
    main()
