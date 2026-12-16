#!/usr/bin/env python3
"""Write E:/filmcraft_JPN/tfa_out/run.json for tfa_series_run.py (speaker -> reference clip from voices/voice_refs.json)."""
import collections, io, json, os, sys
OUT = "E:/filmcraft_JPN/tfa_out"
refs = json.load(io.open(f"{OUT}/voices/voice_refs.json", encoding="utf-8"))
chars = json.load(io.open(f"{OUT}/script/characters.json", encoding="utf-8"))["characters"]
pick, notes, abbr = {}, {}, {}
for cid, c in chars.items():
    v = c.get("voices") or {}
    if v:
        abbr[cid] = max((n, a) for a, n in v.items())[1]
    ok = [(n, ab) for ab, n in v.items() if ab in refs]
    if cid == "kojiro": ok = [(10**9, "koj")]
    if cid == "marina": ok = [(10**9, "mar")]
    if not ok:
        continue
    ab = max(ok)[1]
    r = refs[ab]
    abbr[cid] = ab
    pick[cid] = {"refAudio": r["refAudio"].replace("\\", "/"), "refText": r["refText"]}
    if len(ok) > 1 and cid not in ("kojiro", "marina"):
        notes[cid] = f"{ab} of {sorted(v.items(), key=lambda x: -x[1])[:4]}"
cfg = {
 "_note": "tfa_series_run.py config (EVE The Fatal Attraction). Written by tools/eve_tfa/tfa_make_run.py. Layout A: 960x720 picture, 160px bars; the face window of the line's voice is a cut-out portrait (subCg) standing on the picture's bottom edge at the left; no subtitles burnt in.",
 "episodes": 61, "input_dir": f"{OUT}/series/script", "input_pattern": "tfa.ep{ep:02d}.fcscript.json",
 "work_root": "G:/Gtemp/tfa_work", "tmp_dir": "R:/tfa/run", "out_dir": f"{OUT}/mp4", "export_scratch": "R:/tfa/export",
 "cli": "G:/Gtemp/eve_ng/cli/filmcraft-cli.exe",
 "cli_repo": "E:/Zfilmcraft_JPN/.claude/worktrees/agent-a5b80674cdae617de",
 "tts_script": "E:/Zfilmcraft_JPN/.claude/worktrees/agent-a5b80674cdae617de/tools/qwen3-tts/filmcraft_tts.py",
 "batch": 8, "max_rounds": 2, "check_fix_rounds": "changed",
 "overlap": {"enabled": True, "synth_vram_gb": 10.5}, "lanes": {"prep": 2, "cpu": 3}, "burn_captions": False,
 "names": None, "overrides": None, "sprites": f"{OUT}/assets",
 "stages": {"sounds": {"enabled": False, "reason": "no sound-word stage for TFA"}},
 "readings": {"source": "tfa", "dir": None, "dict": f"{OUT}/readings/readings_tfa.json", "decisions": None, "fixed": None,
              "min_confidence": None, "names_and_counters": False},
 "voices": {"candidates": f"{OUT}/voices/ref_candidates.json", "wav_dirs": [f"{OUT}/voices"], "pick": pick, "emotion": False,
            "prefix": {}, "styles": {}, "expressions": None},
 "voice_pick_notes": notes,
 "silent": {"captions": True, "pause_after": None},
 "edges": {"dots_tail": False, "tilde": "ー"},
 "check": {"drop": [], "min_chars": 2, "asr_aliases": {"栗栖野": ["くりすの", "くるすの"], "氷室": ["ひむろ"], "桐野": ["きりの"]}},
 "screen": {"speaker_abbr": abbr, "assets": f"{OUT}/assets/index.json", "face_style": "cutout", "face_scale": 2.5},
 "build_options": {"width": 1280, "height": 720, "fps": 24, "kenBurns": False, "spriteAlign": "bottom", "backgroundFit": "fit", "subCgScale": 100},
 "fx": {"enabled": False},
 "whisper": "G:/Gtemp/tfa_work/models/kotoba-whisper-v2.0-faster", "ctc": "G:/Gtemp/tfa_work/models/japanese-hubert-base-phoneme-ctc-v4", "asr_device": "cuda", "device": "cuda:0",
}
io.open(f"{OUT}/run.json", "w", encoding="utf-8").write(json.dumps(cfg, ensure_ascii=False, indent=1))
print("picks", len(pick), notes)
