"""AWQ W4A16 quantization of Huihui-Qwen3.8-27B-abliterated for vLLM (compressed-tensors format)."""

import argparse
import random
import shutil
from pathlib import Path

import torch
from datasets import Dataset, load_dataset
from transformers import AutoProcessor, AutoTokenizer, Qwen3_5ForConditionalGeneration

from llmcompressor import oneshot
from llmcompressor.modifiers.quantization import QuantizationModifier
from llmcompressor.modifiers.transform.awq import AWQModifier

HERE = Path(__file__).parent

BRIEF_SEEDS = [
    "Write a structured MiniMax H3 video brief for a 10 second 9:16 product reel of a matte black water bottle. "
    "Bind <Picture 1> as the hero packshot, describe [Shot 1] a macro push-in on the logo, and at 00:03.500 cut to "
    "[Shot 2] a 360 orbit on a concrete plinth with soft rim light. Include overall_soundscape and non_diegetic_music.",
    "Compile a Context-IR brief: 8.000 s, 16:9, two shots. <Picture 1> identity fully_preserved, <Video 1> camera "
    "reference partially_preserved. A barista pours latte art in a sunlit cafe; at 00:04.000 the camera cuts to a "
    "close-up of the cup. Dialogue (S1): \"First one's on the house.\" Ambience: espresso machine hiss, soft chatter.",
    "Describe a 15 second cinematic 21:9 car commercial in numbered shots with exact cut timestamps, lens, lighting, "
    "camera movement, on-screen text in English double quotes, and a sound design section. No negative phrasing.",
    "Rewrite this request into a precise H3 prompt: 'skincare serum dropping into water, slow motion, luxury feel'. "
    "Specify subject, materials, motion, camera, lighting, color palette, pacing, foley and music fields.",
]


def build_calibration(tokenizer, n_samples: int, max_len: int, seed: int) -> Dataset:
    random.seed(seed)
    texts = []

    chat = load_dataset("HuggingFaceH4/ultrachat_200k", split="train_sft").shuffle(seed=seed)
    for row in chat.select(range(n_samples - n_samples // 8)):
        texts.append(
            tokenizer.apply_chat_template(row["messages"], tokenize=False, enable_thinking=False)
        )

    guide = (HERE / "calibration_context.md").read_text(errors="ignore")
    chunks = [guide[i : i + 6000] for i in range(0, len(guide), 6000)]
    while len(texts) < n_samples:
        user = random.choice(BRIEF_SEEDS)
        context = random.choice(chunks)
        msgs = [
            {"role": "system", "content": "You are an expert video director writing MiniMax H3 briefs.\n\n" + context},
            {"role": "user", "content": user},
        ]
        texts.append(tokenizer.apply_chat_template(msgs, tokenize=False, add_generation_prompt=True, enable_thinking=False))

    random.shuffle(texts)
    enc = tokenizer(texts, max_length=max_len, truncation=True, padding=False, add_special_tokens=False)
    return Dataset.from_dict({"input_ids": enc["input_ids"], "attention_mask": enc["attention_mask"]})


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--src", default=str(HERE / "src"))
    ap.add_argument("--out", default=str(HERE / "Huihui-Qwen3.8-27B-abliterated-AWQ"))
    ap.add_argument("--samples", type=int, default=256)
    ap.add_argument("--max-len", type=int, default=4096)
    ap.add_argument("--seed", type=int, default=42)
    args = ap.parse_args()

    tokenizer = AutoTokenizer.from_pretrained(args.src)
    model = Qwen3_5ForConditionalGeneration.from_pretrained(args.src, dtype=torch.bfloat16, device_map=None)
    model.eval()

    ds = build_calibration(tokenizer, args.samples, args.max_len, args.seed)

    ignore = [
        "lm_head",
        "re:.*visual.*",
        "re:.*mtp.*",
        "re:.*linear_attn\\.in_proj_a$",
        "re:.*linear_attn\\.in_proj_b$",
    ]
    recipe = [
        AWQModifier(duo_scaling="both"),
        QuantizationModifier(targets=["Linear"], scheme="W4A16", ignore=ignore),
    ]

    oneshot(
        model=model,
        dataset=ds,
        recipe=recipe,
        max_seq_length=args.max_len,
        num_calibration_samples=args.samples,
        sequential_targets=["Qwen3_5DecoderLayer"],
        pipeline="sequential",
    )

    out = Path(args.out)
    model.save_pretrained(out, save_compressed=True)
    AutoProcessor.from_pretrained(args.src).save_pretrained(out)
    tokenizer.save_pretrained(out)
    for f in ["chat_template.jinja", "preprocessor_config.json", "video_preprocessor_config.json", "generation_config.json"]:
        if (Path(args.src) / f).exists():
            shutil.copy(Path(args.src) / f, out / f)
    print(f"saved to {out}")


if __name__ == "__main__":
    main()
