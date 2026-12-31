#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Train Laya's decision layers on flight results. The encoder stays frozen (no GPU), so what changes is
small enough to keep in the repository for later runs.

usage: learn_laya.py examples.jsonl output_model_dir heads.safetensors"""
import shutil, sys, time, warnings
from pathlib import Path

BASE = "convaiinnovations/laya-multilingual"


def base_dir():
    from laya.train import resolve_checkpoint_dir
    return Path(resolve_checkpoint_dir(BASE))


def merge(heads, out):
    """A model directory made of the base model and stored decision layers."""
    from safetensors.torch import load_file, save_file
    base, out = base_dir(), Path(out)
    shutil.copytree(base, out, dirs_exist_ok=True)
    weights = load_file(str(base / "model.safetensors"))
    for name, tensor in load_file(str(heads)).items():
        if name in weights and weights[name].shape == tensor.shape:
            weights[name] = tensor
    save_file(weights, str(out / "model.safetensors"))
    return out


def main(examples, out, heads):
    from laya.train import TrainConfig, finetune
    from safetensors.torch import load_file, save_file
    began = time.time()
    start = str(base_dir())
    if Path(heads).exists():                       # continue from what is already learned
        start = str(merge(heads, Path(out + "-start")))
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        summary = finetune(examples, start, out, config=TrainConfig(
            epochs=2, micro_batch=4, grad_accum=2, head_lr=1e-4, freeze_encoder=True, calib_max=16), device="cpu")
    print(summary)
    if any("collapsed" in str(w.message) for w in caught):    # it would answer at random: keep the model in use
        print(f"not taken: predictions collapsed to the class prior; training took {time.time() - began:.0f} s")
        shutil.rmtree(out + "-start", ignore_errors=True)
        sys.exit(3)
    weights = load_file(str(Path(out) / "model.safetensors"))
    trained = {k: v.contiguous() for k, v in weights.items() if not k.startswith("encoder.")}
    size = sum(v.numel() * v.element_size() for v in trained.values())
    if size < 90e6:                                # the repository refuses files over 100 MB
        save_file(trained, heads)
    print(f"decision layers: {size / 1e6:.1f} MB, training took {time.time() - began:.0f} s")
    shutil.rmtree(out + "-start", ignore_errors=True)


if __name__ == "__main__":
    main(*sys.argv[1:4])
