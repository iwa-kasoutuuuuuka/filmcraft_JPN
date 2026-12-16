#!/usr/bin/env python3
"""CPU-ONLY, RESUMABLE variant of finetune.py (same recipe; made for a machine whose GPU is busy). No CUDA is used.

Differences from finetune.py: device cpu (CUDA is hidden at import), --dtype bf16|fp32, --threads, a per-epoch seeded shuffle,
a rolling LoRA state (resume.pt; --resume continues after a stop), --save-full-epochs (a merged 4.3 GB checkpoint only for the
listed epochs) with the small LoRA state of every epoch kept, --max-steps for a timing run.

LoRA fine-tuning of Qwen3-TTS-12Hz-1.7B-Base for one character (personal study; nothing is published).

Written from the *behaviour* of QwenLM/Qwen3-TTS (Apache-2.0) `finetuning/` (input layout, losses, checkpoint
format), not copied from it. Differences from the upstream recipe, and why (docs/knowhow/tts-finetune.md):
  - LoRA on the talker and the code predictor (16 GB VRAM cannot hold AdamW for 1.7B), gradient checkpointing
  - the Japanese language id is in the codec prefix, so training matches `generate_custom_voice(language="Japanese")`
  - text embeddings go through `talker.text_projection`, as in `generate`
  - the talker loss is computed here from the logits (no second label shift)
  - the code predictor sees the hidden state that PREDICTED the frame, as in `generate`
  - the saved speaker vector is the centroid of many clips (per style group), not the first clip of the first batch
  - linear warm-up + cosine decay; learning rates above ~1e-5 hurt full fine-tuning on small sets (LoRA: 1e-4 default)

    PY=tools/qwen3-tts/.venv/Scripts/python.exe
    $PY tools/qwen3_ft/finetune.py prepare --data OUT/raw.jsonl --out OUT/train.jsonl [--device cuda:0|cpu]
    $PY tools/qwen3_ft/finetune.py train   --data OUT/train.jsonl --out OUT/run1 --name kyo [--ref-mode fixed|style|self]
    $PY tools/qwen3_ft/finetune.py synth   --model OUT/run1/checkpoint-epoch-2 --speaker kyo --text "..." --out a.wav

Checkpoints are complete model folders (merged weights, `tts_model_type: custom_voice`, speaker rows in the codec
embedding). `--ref-mode style` writes one speaker row per style group: <name>_<group>, ids 3000, 3001, ...
Input is treated as hostile: sizes are capped, unreadable rows are skipped and counted.
"""

from __future__ import annotations

import argparse
import glob
import json
import math
import os
import random
import shutil
import sys
import time

os.environ["CUDA_VISIBLE_DEVICES"] = ""          # never touch the GPU
os.environ.setdefault("HF_HUB_DISABLE_PROGRESS_BARS", "1")
os.environ.setdefault("TOKENIZERS_PARALLELISM", "false")

DEFAULT_MODEL = "Qwen/Qwen3-TTS-12Hz-1.7B-Base"
SPK_BASE = 3000
MAX_CODES = 260          # frames (~21 s at 12.5 Hz)
MAX_ROWS = 200000
MAX_REF_S = 10.0


def resolve_model(path: str) -> str:
    if os.path.isdir(path):
        return path
    hub = os.path.join(os.path.expanduser("~"), ".cache", "huggingface", "hub", "models--" + path.replace("/", "--"), "snapshots")
    snaps = sorted(glob.glob(os.path.join(hub, "*")))
    return snaps[-1] if snaps else path


def read_jsonl(path: str) -> list[dict]:
    rows = []
    with open(path, encoding="utf-8") as f:
        for n, line in enumerate(f):
            if n >= MAX_ROWS:
                break
            try:
                d = json.loads(line)
            except ValueError:
                continue
            if isinstance(d, dict):
                rows.append(d)
    return rows


# --------------------------------------------------------------------------------------------- prepare
def cmd_prepare(a) -> int:
    import soundfile as sf
    import torch
    from qwen_tts import Qwen3TTSTokenizer

    tok = Qwen3TTSTokenizer.from_pretrained(os.path.join(resolve_model(a.init), "speech_tokenizer"), device_map=a.device)
    rows, out, bad = read_jsonl(a.data), [], 0
    for n, r in enumerate(rows):
        try:
            wav, sr = sf.read(r["audio"], dtype="float32", always_2d=True)
            enc = tok.encode(wav.mean(axis=1), sr=int(sr))
            codes = enc.audio_codes[0].cpu().tolist()
        except Exception as e:  # unreadable clip: skip, count
            bad += 1
            print(f"skip {r.get('id')}: {e}", file=sys.stderr)
            continue
        if not codes or len(codes) > MAX_CODES or any(len(c) != 16 for c in codes):
            bad += 1
            continue
        r["audio_codes"] = codes
        out.append(r)
        if n % 50 == 0:
            print(json.dumps({"prepared": len(out), "of": len(rows)}), flush=True)
    with open(a.out, "w", encoding="utf-8") as f:
        for r in out:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")
    print(json.dumps({"done": True, "rows": len(out), "skipped": bad}))
    return 0


# ------------------------------------------------------------------------------------------------ LoRA
def make_lora_class():
    import torch
    from torch import nn
    import torch.nn.functional as F

    class LoRALinear(nn.Module):
        def __init__(self, base: nn.Linear, r: int, alpha: float, dropout: float):
            super().__init__()
            self.base = base
            self.r, self.scale = r, alpha / r
            self.A = nn.Parameter(torch.empty(r, base.in_features, dtype=torch.float32, device=base.weight.device))
            self.B = nn.Parameter(torch.zeros(base.out_features, r, dtype=torch.float32, device=base.weight.device))
            nn.init.kaiming_uniform_(self.A, a=math.sqrt(5))
            self.drop = nn.Dropout(dropout)

        def forward(self, x):
            y = self.base(x)
            z = F.linear(F.linear(self.drop(x).to(torch.float32), self.A), self.B) * self.scale
            return y + z.to(y.dtype)

        def delta(self):
            return (self.B @ self.A) * self.scale

    return LoRALinear


TARGETS = ("q_proj", "k_proj", "v_proj", "o_proj", "gate_proj", "up_proj", "down_proj")


def add_lora(model, r: int, alpha: float, dropout: float) -> dict:
    """Wrap the attention/MLP linears of the talker and the code predictor. Returns {state_dict key: LoRALinear}."""
    LoRALinear = make_lora_class()
    wrapped = {}
    for root_name, root in (("talker.model.layers", model.talker.model.layers),
                            ("talker.code_predictor.model.layers", model.talker.code_predictor.model.layers)):
        for name, mod in list(root.named_modules()):
            for child_name, child in list(mod.named_children()):
                if child_name in TARGETS and hasattr(child, "weight"):
                    lora = LoRALinear(child, r, alpha, dropout)
                    setattr(mod, child_name, lora)
                    path = f"{root_name}.{name}.{child_name}".replace("..", ".")
                    wrapped[path + ".weight"] = lora
    return wrapped


# ------------------------------------------------------------------------------------------ embeddings
def clip_mel(path: str):
    import numpy as np
    import soundfile as sf
    import torch
    from qwen_tts.core.models.modeling_qwen3_tts import mel_spectrogram

    x, sr = sf.read(path, dtype="float32", always_2d=True)
    if sr != 24000:
        raise ValueError(f"{path}: need 24 kHz, got {sr}")
    x = x.mean(axis=1)[: int(MAX_REF_S * 24000)]
    with torch.inference_mode():
        m = mel_spectrogram(torch.from_numpy(x).unsqueeze(0), n_fft=1024, num_mels=128, sampling_rate=24000,
                            hop_size=256, win_size=1024, fmin=0, fmax=12000).transpose(1, 2)
    return m


def embed_clip(model, path: str):
    import torch
    with torch.inference_mode():
        m = clip_mel(path).to(model.device).to(model.dtype)
        return model.speaker_encoder(m)[0].float().cpu()


def centroid(vs):
    import torch
    c = torch.stack(vs).mean(0)
    return c / c.norm() * torch.stack(vs).norm(dim=-1).mean()   # keep the typical length


# ---------------------------------------------------------------------------------------------- batches
def build_example(cfg, tok_ids, codes, prefix, spk_pos_in_prefix):
    """One sequence in the non-streaming layout (see docs/knowhow/tts-finetune.md). Returns tensors of length T."""
    import torch
    tc = cfg.talker_config
    tl = tok_ids.shape[1]                       # role(3) + body
    nb = tl - 3
    L = len(codes)
    head = list(prefix) + [0, tc.codec_pad_id]  # codec tokens at positions 3 .. 3+k-1 (0 = speaker placeholder)
    k = len(head)
    b = 3 + k                                   # first body position
    T = b + nb + 2 + L + 1
    text = torch.full((T,), cfg.tts_pad_token_id, dtype=torch.long)
    codec = torch.zeros((T,), dtype=torch.long)
    text[:3] = tok_ids[0, :3]
    text[3 + k - 1] = cfg.tts_bos_token_id
    codec[3:3 + k] = torch.tensor(head)
    text[b:b + nb] = tok_ids[0, 3:]
    text[b + nb] = cfg.tts_eos_token_id
    codec[b:b + nb + 1] = tc.codec_pad_id
    codec[b + nb + 1] = tc.codec_bos_id
    s = b + nb + 2
    arr = torch.tensor(codes, dtype=torch.long)
    codec[s:s + L] = arr[:, 0]
    codec[s + L] = tc.codec_eos_token_id
    labels = torch.full((T,), -100, dtype=torch.long)
    labels[s:s + L] = arr[:, 0]
    labels[s + L] = tc.codec_eos_token_id
    codes16 = torch.zeros((T, 16), dtype=torch.long)
    codes16[s:s + L] = arr
    cmask = torch.zeros((T,), dtype=torch.bool)
    cmask[s:s + L] = True
    cemb = torch.zeros((T,), dtype=torch.bool)
    cemb[3:] = True
    spk_pos = 3 + spk_pos_in_prefix
    cemb[spk_pos] = False
    return text, codec, labels, codes16, cmask, cemb, spk_pos


def collate(items):
    import torch
    from torch.nn.utils.rnn import pad_sequence
    text = pad_sequence([i[0] for i in items], batch_first=True)
    codec = pad_sequence([i[1] for i in items], batch_first=True)
    labels = pad_sequence([i[2] for i in items], batch_first=True, padding_value=-100)
    codes16 = pad_sequence([i[3] for i in items], batch_first=True)
    cmask = pad_sequence([i[4] for i in items], batch_first=True)
    cemb = pad_sequence([i[5] for i in items], batch_first=True)
    attn = pad_sequence([torch.ones(len(i[0]), dtype=torch.long) for i in items], batch_first=True)
    tmask = attn.bool()
    spk_pos = torch.tensor([i[6] for i in items])
    return text, codec, labels, codes16, cmask, cemb, tmask, attn, spk_pos


def lr_at(step: int, total: int, base: float, warm: float) -> float:
    w = max(1, int(total * warm))
    if step < w:
        return base * (step + 1) / w
    p = (step - w) / max(1, total - w)
    return base * (0.1 + 0.9 * 0.5 * (1 + math.cos(math.pi * min(1.0, p))))


# ---------------------------------------------------------------------------------------------- train
def cmd_train(a) -> int:
    import torch
    import torch.nn.functional as F
    from qwen_tts.inference.qwen3_tts_model import Qwen3TTSModel
    from safetensors.torch import save_file

    random.seed(a.seed)
    torch.manual_seed(a.seed)
    torch.set_num_threads(a.threads)
    import psutil
    dtype = torch.bfloat16 if a.dtype == "bf16" else torch.float32

    src = resolve_model(a.init)
    qt = Qwen3TTSModel.from_pretrained(src, dtype=dtype, device_map="cpu", attn_implementation=a.attn)
    model, proc = qt.model, qt.processor
    cfg = model.config
    tc = cfg.talker_config
    rows = [r for r in read_jsonl(a.data) if r.get("audio_codes") and r.get("text")]
    if not rows:
        print("no rows with audio_codes: run `prepare` first", file=sys.stderr)
        return 2
    if a.limit:
        rows = rows[: a.limit]

    # --- speaker / style vectors (frozen speaker encoder)
    for p in model.parameters():
        p.requires_grad_(False)
    model.eval()
    groups = sorted({r.get("group") or "neutral" for r in rows}) if a.ref_mode == "style" else ["neutral"]
    embs, by_group = {}, {g: [] for g in groups}
    rng = random.Random(a.seed)
    pool = rows[:]
    rng.shuffle(pool)
    for r in pool:
        g = (r.get("group") or "neutral") if a.ref_mode == "style" else "neutral"
        if len(by_group[g]) >= a.ref_clips and a.ref_mode != "self":
            continue
        try:
            e = embed_clip(model, r["audio"])
        except Exception as ex:
            print(f"ref skip {r.get('id')}: {ex}", file=sys.stderr)
            continue
        by_group[g].append(e)
        if a.ref_mode == "self":
            embs[r["id"]] = e
    spk_vec = {g: centroid(v) for g, v in by_group.items() if v}
    groups = [g for g in groups if g in spk_vec]
    if len(groups) > 1:
        names_ = list(groups)
        cs = [[float(torch.cosine_similarity(spk_vec[x], spk_vec[y], dim=-1)) for y in names_] for x in names_]
        print(json.dumps({"style_cosine_min": round(min(min(r) for r in cs), 3), "norm": round(float(spk_vec[names_[0]].norm()), 2)}), flush=True)
        if a.style_gain != 1.0:   # push the groups apart: v = mean + gain * (v - mean)
            m = torch.stack([spk_vec[g] for g in groups]).mean(0)
            spk_vec = {g: m + a.style_gain * (v - m) for g, v in spk_vec.items()}
    style_params = {}
    if a.learn_styles and a.ref_mode == "style":   # the vectors become parameters: the model may find prosodic directions
        style_params = {g: torch.nn.Parameter(spk_vec[g].clone().float().to("cpu")) for g in groups}
    if not groups:
        print("no usable reference clips", file=sys.stderr)
        return 2
    spk_names = {g: (f"{a.name}_{g}" if a.ref_mode == "style" else a.name) for g in groups}
    spk_ids = {spk_names[g]: SPK_BASE + i for i, g in enumerate(groups)}
    print(json.dumps({"speakers": spk_ids, "rows": len(rows)}, ensure_ascii=False), flush=True)

    # --- LoRA
    wrapped = add_lora(model, a.rank, a.alpha, a.dropout)
    params = [p for w in wrapped.values() for p in (w.A, w.B)]
    for p in params:
        p.requires_grad_(True)
    if a.grad_ckpt:
        for m in (model.talker.model, model.talker.code_predictor.model):
            try:
                m.gradient_checkpointing_enable(gradient_checkpointing_kwargs={"use_reentrant": False})
            except Exception as ex:
                print("gradient checkpointing not enabled:", ex, file=sys.stderr)
    model.train()
    print(json.dumps({"lora_modules": len(wrapped), "trainable_M": round(sum(p.numel() for p in params) / 1e6, 1)}), flush=True)

    # --- layout pieces
    if a.language.lower() == "auto":
        prefix = [tc.codec_nothink_id, tc.codec_think_bos_id, tc.codec_think_eos_id]
    else:
        lid = tc.codec_language_id.get(a.language.lower())
        if lid is None:
            print("unknown language", a.language, file=sys.stderr)
            return 2
        prefix = [tc.codec_think_id, tc.codec_think_bos_id, lid, tc.codec_think_eos_id]
    spk_in_prefix = len(prefix)

    def tokenize(text: str):
        s = f"<|im_start|>assistant\n{text}<|im_end|>\n<|im_start|>assistant\n"
        ids = proc(text=s, return_tensors="pt", padding=True)["input_ids"]
        ids = ids.unsqueeze(0) if ids.dim() == 1 else ids
        return ids[:, :-5]

    examples = []
    for r in rows:
        try:
            ids = tokenize(r["text"])
            ex = build_example(cfg, ids, r["audio_codes"], prefix, spk_in_prefix)
        except Exception as e:
            print(f"row skip {r.get('id')}: {e}", file=sys.stderr)
            continue
        g = (r.get("group") or "neutral") if a.ref_mode == "style" else "neutral"
        if a.ref_mode == "self":
            vec = embs.get(r["id"])
        elif g in style_params:
            vec = g                       # looked up per batch (a trainable parameter)
        else:
            vec = spk_vec.get(g)
        if vec is None:
            continue
        examples.append((ex, vec))
    steps_per_epoch = math.ceil(len(examples) / (a.batch_size * a.accum))
    total = steps_per_epoch * a.epochs
    groups_opt = [{"params": params, "lr": a.lr, "weight_decay": 0.01}]
    if style_params:
        groups_opt.append({"params": list(style_params.values()), "lr": a.style_lr, "weight_decay": 0.0, "style": True})
    opt = torch.optim.AdamW(groups_opt)
    dev = model.device
    os.makedirs(a.out, exist_ok=True)
    log = open(os.path.join(a.out, "train_log.jsonl"), "a", encoding="utf-8")
    step, t0 = 0, time.time()
    full_epochs = {int(x) for x in a.save_full_epochs.split(",") if x.strip().lstrip("-").isdigit()}
    lora_epochs = {int(x) for x in a.save_lora_epochs.split(",") if x.strip().lstrip("-").isdigit()}
    resume_path = os.path.join(a.out, "resume.pt")
    start_epoch, skip_micro, t_prev = 0, 0, 0.0

    def lora_state():
        return {k: (w.A.detach().cpu(), w.B.detach().cpu()) for k, w in wrapped.items()}

    def save_resume(epoch, mi_done, final=False):
        tmp = resume_path + ".tmp"
        torch.save({"epoch": epoch, "mi_done": mi_done, "step": step, "lora": lora_state(), "opt": opt.state_dict(),
                    "styles": {g: p.detach().cpu() for g, p in style_params.items()}, "elapsed": t_prev + time.time() - t0,
                    "args": vars(a)}, tmp)
        os.replace(tmp, resume_path)

    if a.resume and os.path.exists(resume_path):
        st = torch.load(resume_path, map_location="cpu", weights_only=False)
        for k, (A, B) in st["lora"].items():
            if k in wrapped:
                wrapped[k].A.data.copy_(A)
                wrapped[k].B.data.copy_(B)
        for g, v in st.get("styles", {}).items():
            if g in style_params:
                style_params[g].data.copy_(v)
        opt.load_state_dict(st["opt"])
        start_epoch, skip_micro, step, t_prev = st["epoch"], st["mi_done"], st["step"], st.get("elapsed", 0.0)
        print(json.dumps({"resumed": True, "epoch": start_epoch, "micro_done": skip_micro, "step": step}), flush=True)

    def save(epoch: int):
        if epoch in lora_epochs:
            torch.save({"lora": lora_state(), "styles": {g: p.detach().cpu() for g, p in style_params.items()}, "epoch": epoch,
                        "spk_ids": spk_ids}, os.path.join(a.out, f"lora-epoch-{epoch}.pt"))
        if epoch not in full_epochs:
            print(json.dumps({"saved_lora_only": epoch}), flush=True)
            return
        outd = os.path.join(a.out, f"checkpoint-epoch-{epoch}")
        os.makedirs(outd, exist_ok=True)
        for fn in os.listdir(src):
            if fn == "model.safetensors":
                continue
            s, d = os.path.join(src, fn), os.path.join(outd, fn)
            if os.path.isdir(s):
                shutil.copytree(s, d, dirs_exist_ok=True)
            else:
                shutil.copyfile(s, d)
        with open(os.path.join(src, "config.json"), encoding="utf-8") as f:
            c = json.load(f)
        c["tts_model_type"] = "custom_voice"
        tcc = c.get("talker_config", {})
        tcc["spk_id"] = dict(spk_ids)
        tcc["spk_is_dialect"] = {k: False for k in spk_ids}
        c["talker_config"] = tcc
        with open(os.path.join(outd, "config.json"), "w", encoding="utf-8") as f:
            json.dump(c, f, indent=2, ensure_ascii=False)
        sd = {}
        for k, v in model.state_dict().items():
            if k.startswith("speaker_encoder"):
                continue
            # LoRALinear keeps the frozen weight under ".base.weight"; strip it and add the merged delta
            if ".base." in k:
                continue
            sd[k] = v.detach().to("cpu").contiguous()
        for k, v in model.state_dict().items():
            if ".base.weight" in k:
                key = k.replace(".base.weight", ".weight")
                w = wrapped.get(key)
                if w is not None:
                    sd[key] = (v.float() + w.delta().detach().float().to(v.device)).to(v.dtype).cpu().contiguous()
        sd = {k: v for k, v in sd.items() if not k.endswith(".A") and not k.endswith(".B")}
        wt = sd["talker.model.codec_embedding.weight"]
        for g in groups:
            v = style_params[g].detach().cpu() if g in style_params else spk_vec[g]
            wt[spk_ids[spk_names[g]]] = v.to(wt.dtype)
        save_file(sd, os.path.join(outd, "model.safetensors"))
        print(json.dumps({"saved": outd}), flush=True)

    for epoch in range(start_epoch, a.epochs):
        order = list(range(len(examples)))
        random.Random(a.seed * 1000 + epoch).shuffle(order)
        micro = [order[i:i + a.batch_size] for i in range(0, len(order), a.batch_size)]
        acc_loss, acc_n = 0.0, 0
        for mi, idxs in enumerate(micro):
            if epoch == start_epoch and mi < skip_micro:
                continue
            items = [examples[i][0] for i in idxs]
            vecs = torch.stack([(style_params[examples[i][1]] if isinstance(examples[i][1], str) else examples[i][1].to(dev)).float()
                                for i in idxs]).to(model.dtype)
            text, codec, labels, codes16, cmask, cemb, tmask, attn, spk_pos = [x.to(dev) if hasattr(x, "to") else x for x in collate(items)]
            te = model.talker.text_projection(model.talker.model.text_embedding(text)) * tmask.unsqueeze(-1)
            ce = model.talker.model.codec_embedding(codec) * cemb.unsqueeze(-1)
            for j in range(len(idxs)):
                ce[j, spk_pos[j]] = vecs[j]
            emb = te + ce
            for i in range(1, 16):
                emb = emb + model.talker.code_predictor.get_input_embeddings()[i - 1](codes16[:, :, i]) * cmask.unsqueeze(-1)
            out = model.talker(inputs_embeds=emb[:, :-1], attention_mask=attn[:, :-1], use_cache=False, output_hidden_states=True)
            logits = out.logits.float()
            lab = labels[:, 1:]
            loss0 = F.cross_entropy(logits.reshape(-1, logits.shape[-1]), lab.reshape(-1), ignore_index=-100)
            hid = out.hidden_states[0][-1]                       # [B, T-1, H]: hidden at i predicts position i+1
            sel = cmask[:, 1:]                                   # positions whose NEXT token is a frame
            h = hid[sel]                                         # hidden that predicted each frame
            ids16 = codes16[cmask]
            sub_logits, _ = model.talker.forward_sub_talker_finetune(ids16, h)
            # own CE: the library's loss_function may shift the labels once more (logit i must meet code i+1)
            loss_sub = F.cross_entropy(sub_logits.float().reshape(-1, sub_logits.shape[-1]), ids16[:, 1:].reshape(-1))
            loss = loss0 + a.sub_weight * loss_sub
            (loss / a.accum).backward()
            acc_loss += float(loss.detach())
            acc_n += 1
            if (mi + 1) % a.accum == 0 or mi == len(micro) - 1:
                for gp in opt.param_groups:
                    gp["lr"] = lr_at(step, total, a.style_lr if gp.get("style") else a.lr, a.warmup)
                torch.nn.utils.clip_grad_norm_(params, 1.0)
                opt.step()
                opt.zero_grad(set_to_none=True)
                step += 1
                if step % a.log_every == 0 or step == total:
                    rec = {"epoch": epoch, "step": step, "of": total, "loss": round(acc_loss / max(1, acc_n), 4),
                           "loss0": round(float(loss0.detach()), 4), "sub": round(float(loss_sub.detach()), 4),
                           "lr": round(opt.param_groups[0]["lr"], 8), "s": round(time.time() - t0),
                           "rss_gb": round(psutil.Process().memory_info().rss / 2**30, 1)}
                    print(json.dumps(rec), flush=True)
                    log.write(json.dumps(rec) + "\n")
                    log.flush()
                    acc_loss, acc_n = 0.0, 0
                if step % a.save_every == 0:
                    save_resume(epoch, mi + 1)
                if a.max_steps and step >= a.max_steps:
                    print(json.dumps({"max_steps_reached": step, "s": round(time.time() - t0)}), flush=True)
                    return 0
        skip_micro = 0
        save(epoch)
        save_resume(epoch + 1, 0)
    return 0


# ----------------------------------------------------------------------------------------------- synth
def cmd_synth(a) -> int:
    import soundfile as sf
    import torch
    from qwen_tts import Qwen3TTSModel

    tts = Qwen3TTSModel.from_pretrained(a.model, device_map="cpu", dtype=torch.bfloat16, attn_implementation=a.attn)
    texts = [a.text] if a.text else [l.strip() for l in open(a.text_file, encoding="utf-8") if l.strip()]
    os.makedirs(os.path.dirname(os.path.abspath(a.out)) or ".", exist_ok=True)
    for i, t in enumerate(texts):
        wavs, sr = tts.generate_custom_voice(text=t, speaker=a.speaker, language=a.language, non_streaming_mode=True)
        dst = a.out if len(texts) == 1 else os.path.splitext(a.out)[0] + f"_{i:03d}.wav"
        sf.write(dst, wavs[0], sr)
        print(json.dumps({"out": dst, "seconds": round(len(wavs[0]) / sr, 2)}, ensure_ascii=False), flush=True)
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("prepare")
    p.add_argument("--data", required=True)
    p.add_argument("--out", required=True)
    p.add_argument("--init", default=DEFAULT_MODEL)
    p.add_argument("--device", default="cpu")
    p.set_defaults(fn=cmd_prepare)

    t = sub.add_parser("train")
    t.add_argument("--data", required=True)
    t.add_argument("--out", required=True)
    t.add_argument("--name", required=True, help="speaker name (style mode: <name>_<group>)")
    t.add_argument("--init", default=DEFAULT_MODEL)
    t.add_argument("--language", default="Japanese")
    t.add_argument("--ref-mode", choices=["fixed", "style", "self"], default="fixed")
    t.add_argument("--ref-clips", type=int, default=64, help="clips averaged for a speaker/style vector")
    t.add_argument("--style-gain", type=float, default=1.0, help="style mode: spread the group vectors from their mean by this factor")
    t.add_argument("--learn-styles", action="store_true", help="style mode: train the group vectors too")
    t.add_argument("--style-lr", type=float, default=1e-3)
    t.add_argument("--rank", type=int, default=16)
    t.add_argument("--alpha", type=float, default=32)
    t.add_argument("--dropout", type=float, default=0.05)
    t.add_argument("--lr", type=float, default=1e-4)
    t.add_argument("--warmup", type=float, default=0.05)
    t.add_argument("--epochs", type=int, default=3)
    t.add_argument("--batch-size", type=int, default=2)
    t.add_argument("--accum", type=int, default=4)
    t.add_argument("--sub-weight", type=float, default=0.3)
    t.add_argument("--attn", default="sdpa")
    t.add_argument("--no-grad-ckpt", dest="grad_ckpt", action="store_false")
    t.add_argument("--threads", type=int, default=16)
    t.add_argument("--dtype", choices=["bf16", "fp32"], default="bf16")
    t.add_argument("--resume", action="store_true", help="continue from OUT/resume.pt")
    t.add_argument("--save-full-epochs", default="3", help="comma list of epochs (0-based) that get a merged checkpoint; -1 = none")
    t.add_argument("--save-lora-epochs", default="1,2", help="epochs that also keep their small LoRA-only state (77 MB)")
    t.add_argument("--max-steps", type=int, default=0, help="stop after N optimizer steps (timing run)")
    t.add_argument("--save-every", type=int, default=10, help="write resume.pt every N optimizer steps")
    t.add_argument("--limit", type=int, default=0)
    t.add_argument("--log-every", type=int, default=5)
    t.add_argument("--seed", type=int, default=1)
    t.set_defaults(fn=cmd_train)

    s = sub.add_parser("synth")
    s.add_argument("--model", required=True)
    s.add_argument("--speaker", required=True)
    s.add_argument("--text")
    s.add_argument("--text-file")
    s.add_argument("--out", required=True)
    s.add_argument("--language", default="Japanese")
    s.add_argument("--attn", default="sdpa")
    s.set_defaults(fn=cmd_synth)

    a = ap.parse_args()
    if a.cmd == "synth" and not (a.text or a.text_file):
        ap.error("--text or --text-file")
    return a.fn(a)


if __name__ == "__main__":
    raise SystemExit(main())
