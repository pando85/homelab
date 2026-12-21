#!/usr/bin/env python3
"""Kivi v7: "oye Kivi" clips from zero-shot voice-cloning TTS on public Spain-Spanish reference speakers (v7 plan, P1-P2).

Synthetic and public-corpus audio only (K-407): the references are the v7 bank (`v7_refs.py`, VoxPopuli es), never
household voices. Nothing is played; clips are judged by numbers (ASR text, alignment, duration, level, model score).

Sets and texts (plan section 3; Spain-Spanish phrasing):
  pos      "oye Kivi" variants rendered in a short carrier ("oye Kivi, una cosa.") and cut at the aligned phrase end
  ctx_pos  "[prefix] oye Kivi, <command>" in one utterance; phrase_start, phrase_end and cmd_start from forced alignment
  near     a v4 confuser ("oye kili", "hoy vi", "Kivi" alone, ...) in the same kind of carrier, cut at its end
  ctx_neg  a confuser or a "Kivi" sentence before a command, or a plain command

Each engine runs in its own venv: `gen` (in $KH/.venv) starts `<engine python> v7_gen.py render` as a subprocess,
which writes the raw renders, then post-processes them here: 16 kHz, faster-whisper ASR, MMS_FA alignment, cut, the
P2 filters in order (asr, duration, align, level), peak normalisation and the manifest (v4_gen / v6_gen_ctx columns
plus engine, reference and style columns). Drops go to <set>.drops.csv.

    v7_gen.py commands                        # $KH/v7/texts/commands_es.txt from the public HA intents (es)
    v7_gen.py plan --set bake --speakers 50 --per pos:2,ctx_pos:2,near:2
    v7_gen.py gen --engine cb-eses --set bake # -> $KH/v7/gen/<engine>/bake/*.wav, bake.manifest.csv, bake.drops.csv
    v7_gen.py score --engine cb-eses --set bake   # mean v6.5 score of the kept pos clips (server-exact features)
    v7_gen.py report --set bake               # bake-off table over the engines

Voice kinds (P1b, owner decision 2026-12-15): corpus (VoxPopuli references), invented (Qwen3-TTS VoiceDesign from a
seeded English description of a Spain speaker, one designed reference each, then cloned like a corpus reference) and
blended (slerp of two same-gender corpus speakers' Qwen3 x-vectors, x-vector-only mode; Qwen3 only, the recipe is
stored, never the vector). refs/voices.csv lists every kind; speakers.csv stays the corpus bank.

    v7_gen.py voices --invented 400 --blended-train 360 --blended-heldout 40   # voices.csv, blends.csv
    v7_gen.py design --split all                       # refs/invented/<id>/0.wav + refs/voice_refs.csv
    v7_gen.py plan --set bakeinv --shares invented:1 --speakers 100 --texts-from bake
    v7_gen.py plan --set p2 --shares corpus:0.4,invented:0.3,blended:0.3 --speakers 500 --per ...
    v7_gen.py diversity --sets qwen3/bake,qwen3/bakeinv   # ECAPA embeddings in memory, numbers only
"""
import argparse
import collections
import csv
import hashlib
import json
import math
import os
import random
import re
import subprocess
import sys
import time
import unicodedata
from pathlib import Path

import numpy as np

RATE = 16000
HERE = Path(__file__).resolve().parent
KH = Path(os.environ.get("KIVI_HOME", Path.home() / "kivi-models" / "data"))
V7 = KH / "v7"
REFS = V7 / "refs"
TEXTS = V7 / "texts"
GEN = V7 / "gen"
INTENTS = TEXTS / "src" / "x" / "intents-main"
COMMANDS = TEXTS / "commands_es.txt"
SCORE_MODEL = KH / "releases" / "v6-p5-oye-kivi-2026-12-15" / "model" / "oye_kivi_ctx5_uncalibrated.onnx"
STREAM_ONNX = (KH / "emb_s_melrow.onnx", KH / "src/openWakeWord/openwakeword/resources/models/embedding_model.onnx")

ENGINES = {  # Spain only (owner decision 2026-12-15): no es-mx-latam fine-tune
    "cb-base": {"kind": "chatterbox", "python": KH / ".venv-chatterbox/bin/python", "ckpt": V7 / "engines/ckpt/base",
                "t3": "t3_mtl23ls_v3.safetensors", "s3gen": "s3gen_v3.pt",
                "code": V7 / "engines/Chatterbox-Multilingual-TTS-es-es/chatterbox/src"},
    "cb-eses": {"kind": "chatterbox", "python": KH / ".venv-chatterbox/bin/python", "ckpt": V7 / "engines/ckpt/es-es",
                "t3": "t3_es_es.safetensors", "s3gen": "s3gen_v3.pt",
                "code": V7 / "engines/Chatterbox-Multilingual-TTS-es-es/chatterbox/src"},
    "qwen3": {"kind": "qwen3", "python": KH / ".venv-qwen3tts/bin/python", "model": "Qwen/Qwen3-TTS-12Hz-1.7B-Base",
              "batch": 8},
    # x-vector-only cloning of every voice (no reference codes): the control for blended voices, which can only
    # be rendered this way
    "qwen3-xv": {"kind": "qwen3", "python": KH / ".venv-qwen3tts/bin/python",
                 "model": "Qwen/Qwen3-TTS-12Hz-1.7B-Base", "batch": 8, "xvec_only": True},
    # VoiceDesign: speech from the item's text description (invented voices); used to design their references
    "qwen3-design": {"kind": "qwen3", "python": KH / ".venv-qwen3tts/bin/python",
                     "model": "Qwen/Qwen3-TTS-12Hz-1.7B-VoiceDesign", "batch": 8, "mode": "design"},
}
VOICE_KINDS = ("corpus", "invented", "blended")

MANIFEST_COLS = [
    "file", "set", "voice", "model", "speaker_id", "lang", "kind", "subtype", "variant", "prefix", "prefix_words",
    "has_prefix", "has_command", "command", "text", "joiner", "phonemes", "phrase_start", "phrase_end", "cmd_start",
    "total_samples", "head_samples", "gap_s", "length_scale", "noise_scale", "noise_w_scale", "warp", "peak_db",
    "cmd_rel_db", "zero_share", "idx",
    # v7
    "engine", "ref_speaker", "corpus", "ref_file", "style_exaggeration", "style_cfg", "style_temperature",
    "style_top_p", "render_text", "target", "asr_text", "asr_full", "asr_ok", "align_score", "duration_s", "gen_s",
    "voice_kind", "voice_recipe"]
DROP_COLS = ["idx", "voice", "kind", "target", "reason", "asr_text", "align_score", "duration_s", "peak_dbfs"]

# ---------------------------------------------------------------- texts

POS_VARIANTS = {"oye Kivi": 5, "oye, Kivi": 2, "¡oye Kivi!": 1, "eh, oye Kivi": 1}  # no "oiga Kivi" (owner 2026-12-21)
CARRIER_TAILS = ["una cosa.", "escucha.", "¿estás ahí?", "un momento.", "por favor.", "dime una cosa.", "atiende."]
KIVI_SPELLINGS = ("kivi", "quivi", "kibi")  # normalised (kiví -> kivi)
WAKE_WORDS = ("oye", "oiga")
PREFIX_SHARE = 0.5
STYLE = {"chatterbox": {"exaggeration": (0.35, 0.75), "cfg": (0.3, 0.6), "temperature": (0.65, 0.95)},
         "qwen3": {"temperature": (0.7, 1.0), "top_p": (0.85, 1.0)}}


def load_text_config():
    import yaml
    v4 = yaml.safe_load(open(HERE / "v4_oye_kivi.yaml", encoding="utf-8"))
    v6 = yaml.safe_load(open(HERE / "v6_ctx.yaml", encoding="utf-8"))
    near = {("Kivi" if k == "KIVI" else k): float(w) for k, w in v4["near_phrases"].items()}
    return {"near": near, "prefixes": {k: float(w) for k, w in v6["prefixes"].items()},
            "confusers": {k: float(w) for k, w in v6["confusers"].items()}}


def weighted(rng, d):
    keys = sorted(d)
    return rng.choices(keys, weights=[d[k] for k in keys], k=1)[0]


def norm(s):
    """Lower case a-z words (accents stripped, ñ -> n), single spaces: for ASR checks and MMS_FA."""
    s = unicodedata.normalize("NFKD", s.lower())
    s = "".join(ch for ch in s if not unicodedata.combining(ch))
    s = re.sub(r"[^a-z' ]+", " ", s).replace("'", " ")
    return re.sub(r"\s+", " ", s).strip()


def has_kivi(words):
    return any(w in KIVI_SPELLINGS for w in words)


def kiwi_misread(text):
    return any(w.startswith(("kiw", "quiw", "kuiw")) for w in norm(text).split())


def asr_check(kind, target, asr):
    """P2 filter 1 on the clip's ASR text. -> (ok, reason)."""
    w = norm(asr).split()
    if kind in ("pos", "ctx_pos"):
        if kiwi_misread(asr):
            return False, "asr_kiwi"
        if "oye" not in w:  # positives must be heard as "oye"; "oiga" is not the wake word (owner 2026-12-21)
            return False, "asr_no_oye"
        if not has_kivi(w):
            return False, "asr_no_kivi"
        return True, ""
    tw = norm(target).split()
    if has_kivi(tw):  # "Kivi" alone, "y Kivi", "ve Kivi": the word is wanted, but not after oye / oiga
        for i, x in enumerate(w):
            if x in KIVI_SPELLINGS and i > 0 and w[i - 1] in WAKE_WORDS:
                return False, "asr_oye_kivi"
        if not has_kivi(w):
            return False, "asr_no_confuser"
        return True, ""
    if has_kivi(w):
        return False, "asr_kivi"
    if " ".join(tw) in " ".join(w) or _close(tw, w):
        return True, ""
    return False, "asr_no_confuser"


def _close(tw, w, ratio=0.8):
    """The confuser's words appear as a run in the ASR words with a character similarity of at least `ratio`."""
    import difflib
    n = len(tw)
    t = " ".join(tw)
    for i in range(max(1, len(w) - n + 1)):
        if difflib.SequenceMatcher(None, t, " ".join(w[i:i + n])).ratio() >= ratio:
            return True
    return False


def load_commands(path=None):
    path = Path(path or COMMANDS)
    return [ln.strip() for ln in open(path, encoding="utf-8") if ln.strip() and not ln.startswith("#")]


def plan_item(cfg, commands, speakers, set_name, kind, i, seed, engine_kind=None):
    """Deterministic per (seed, set, kind, i). speakers: [{'speaker_id', 'corpus', 'refs': [(file, text)]}]."""
    rng = random.Random(f"v7-{seed}-{set_name}-{kind}-{i}")
    spk = speakers[i % len(speakers)] if kind.endswith("@spk") else rng.choice(speakers)
    kind = kind.split("@")[0]
    # a blended voice has no reference audio (its vector is computed in the engine); corpus voices draw as before
    ref_file, ref_text = rng.choice(spk["refs"]) if spk.get("refs") else ("", "")
    it = {"idx": i, "set": set_name, "kind": kind, "speaker_id": spk["speaker_id"], "corpus": spk["corpus"],
          "ref_file": ref_file, "ref_text": ref_text, "lang": "es", "prefix": "", "command": "", "subtype": "",
          "variant": "", "seed": int(hashlib.sha256(f"{seed}-{set_name}-{kind}-{i}".encode()).hexdigest()[:8], 16),
          "voice_kind": spk.get("voice_kind", "corpus"), "description": spk.get("description", ""),
          "blend": spk.get("blend")}
    if kind == "pos":
        v = weighted(rng, POS_VARIANTS)
        it.update(variant=v, target=v, text=f"{v.rstrip('!')}, {rng.choice(CARRIER_TAILS)}" if not v.endswith("!")
                  else f"{v} {rng.choice(CARRIER_TAILS).capitalize()}", subtype="carrier")
    elif kind == "near":
        c = weighted(rng, cfg["near"])
        it.update(variant=c, target=c, text=f"{c}, {rng.choice(CARRIER_TAILS)}", subtype="carrier")
    elif kind == "ctx_pos":
        pre = weighted(rng, cfg["prefixes"]) if rng.random() < PREFIX_SHARE else ""
        v = "oye Kivi"  # "oiga Kivi" removed (owner 2026-12-21)
        cmd = rng.choice(commands)
        head = f"{pre}, {v}" if pre else v
        it.update(variant=v, prefix=pre, command=cmd, target=v, text=f"{head[0].upper()}{head[1:]}, {cmd}.",
                  subtype="prefixed" if pre else "plain")
    elif kind == "ctx_neg":
        cmd = rng.choice(commands)
        r = rng.random()
        if r < 0.6:
            c = weighted(rng, cfg["confusers"])
            it.update(subtype="confuser", target=c, variant=c, command=cmd, text=f"{c}, {cmd}.")
        else:
            pre = weighted(rng, cfg["prefixes"]) if r < 0.8 else ""
            it.update(subtype="plain", prefix=pre, target="", command=cmd,
                      text=f"{pre}, {cmd}." if pre else f"{cmd[0].upper()}{cmd[1:]}.")
    else:
        raise ValueError(kind)
    it["prefix_words"] = len(it["prefix"].split())
    it["has_prefix"] = int(bool(it["prefix"]))
    it["has_command"] = int(bool(it["command"]))
    it["style"] = {k: {p: round(rng.uniform(*r), 3) for p, r in v.items()} for k, v in STYLE.items()}
    it["warp"] = 1.0
    return it


def load_speakers(split="train", refs_dir=None):
    refs_dir = Path(refs_dir or REFS)
    texts = collections.defaultdict(list)
    for r in csv.DictReader(open(refs_dir / "refs.csv", encoding="utf-8")):
        texts[r["speaker_id"]].append((r["file"], r["text"]))
    out = []
    for s in csv.DictReader(open(refs_dir / "speakers.csv", encoding="utf-8")):
        if split in (None, s["split"]) and texts[s["speaker_id"]]:
            out.append({"speaker_id": s["speaker_id"], "corpus": s["corpus"], "gender": s["gender"],
                        "refs": texts[s["speaker_id"]]})
    return out


def spread_speakers(speakers, n, seed=7):
    """n speakers spread over the (corpus, gender) strata in turn, each stratum in seeded-hash order."""
    strata = collections.defaultdict(list)
    for s in speakers:
        strata[(s["corpus"], s["gender"])].append(s)
    for k in strata:
        strata[k].sort(key=lambda s: hashlib.sha256(f"v7-bake-{seed}-{s['speaker_id']}".encode()).hexdigest())
    out, keys = [], sorted(strata)
    while len(out) < n and any(strata.values()):
        for k in keys:
            if strata[k] and len(out) < n:
                out.append(strata[k].pop(0))
    return out


# ---------------------------------------------------------------- invented and blended voices (P1b)
#
# Invented: a seeded text description of a Spain-Spanish speaker, rendered by Qwen3-TTS VoiceDesign into one 4-12 s
# reference sentence (`design`), then cloned like a corpus reference. The descriptions are in English: the model's
# own instruct examples are Chinese and English only (HF card / GitHub README, checked 2026-12-15).
# Blended: the slerp of two same-gender corpus speakers' Qwen3 x-vectors (mean over each speaker's references),
# rendered in x-vector-only mode. Only the recipe (pair, weight) is stored; the vectors stay in memory (plan §2).

AGE_BANDS = {"18-25": (18, 25), "26-40": (26, 40), "41-60": (41, 60), "61-80": (61, 80)}
REGIONS = {
    "Madrid": "from Madrid, with a Madrid accent",
    "Andalucía": "from Andalusia, with an Andalusian accent (soft, aspirated s)",
    "Castilla": "from Castile, with a neutral Castilian accent",
    "Cataluña": "from Catalonia, speaking Spanish with a light Catalan accent",
    "Galicia": "from Galicia, speaking Spanish with a soft Galician lilt",
    "País Vasco": "from the Basque Country, speaking Spanish with a Basque accent",
    "Valencia": "from Valencia, speaking Spanish with a Valencian accent",
    "Murcia": "from Murcia, with a Murcian accent",
    "Canarias": "from the Canary Islands, with a Canarian accent (seseo, soft s)",
    "Aragón": "from Aragon, with an Aragonese accent",
    "Extremadura": "from Extremadura, with an Extremaduran accent",
}
TIMBRES = {"deep": "a deep, low voice", "bright": "a bright, clear voice", "hoarse": "a hoarse, slightly raspy voice",
           "nasal": "a somewhat nasal voice", "soft": "a soft, gentle voice"}
PACES = {"slow": "speaks slowly", "normal": "speaks at a normal pace", "fast": "speaks quickly"}
ENERGIES = {"tired": "sounds a little tired", "calm": "sounds calm and relaxed", "cheerful": "sounds cheerful",
            "impatient": "sounds slightly impatient"}
# casual home sentences (Spain), about 6-10 s, no wake word, no confuser, no personal names
DESIGN_SENTENCES = [
    "Pues mira, esta mañana he ido al mercado y al final no había tomates, así que he comprado pimientos para la cena.",
    "Venga, que se nos hace tarde; coge las llaves del coche y mira si he dejado la ventana del baño abierta.",
    "El sábado vienen mis primos a comer, así que tendremos que limpiar el salón y sacar las sillas de la terraza.",
    "No sé dónde he puesto el cargador del móvil, juraría que lo dejé encima de la mesa de la cocina anoche.",
    "Si quieres, esta tarde damos un paseo hasta el parque y a la vuelta compramos el pan en la panadería.",
    "Me ha llamado tu madre para preguntar si al final vamos el domingo, le he dicho que sí pero que llegaremos tarde.",
    "Hace un frío que pela, ¿has encendido la calefacción o sigue apagada desde esta mañana?",
    "La lavadora ya ha terminado, ¿me ayudas a tender la ropa antes de que se ponga a llover otra vez?",
    "He visto que han cambiado el horario del autobús, ahora pasa cada veinte minutos y los domingos todavía menos.",
    "Ayer estuve viendo una serie hasta las tantas y hoy no hay quien me levante del sofá, de verdad.",
    "Tenemos que acordarnos de llamar al fontanero, el grifo de la cocina sigue goteando y cada vez va a peor.",
    "Para cenar podemos hacer una tortilla de patatas y una ensalada, que hay huevos de sobra en la nevera.",
    "¿Te acuerdas de dónde guardamos las mantas del invierno? Creo que estaban en el armario del pasillo.",
    "Mañana tengo médico a primera hora, así que si puedes llevar tú a los niños al colegio me harías un favor.",
    "Qué bien huele, ¿has hecho bizcocho? Déjame un trozo para merendar, que hoy casi no he comido nada.",
    "El vecino de arriba ha vuelto a hacer obras, llevan toda la mañana con el taladro y no hay quien se concentre.",
    "Al final no fuimos a la playa porque empezó a nublarse, pero comimos en un chiringuito muy majo del paseo.",
    "Baja un momento la basura cuando salgas, y de paso mira si ha llegado algún paquete al buzón.",
    "He quedado con los compañeros del trabajo para tomar algo esta tarde, ¿te vienes o prefieres quedarte en casa?",
    "Este fin de semana toca ordenar el trastero, que ya no cabe ni una caja más y hay cosas que ni sé qué son.",
]
VOICE_COLS = ["voice_id", "kind", "gender", "split", "description", "recipe", "engine", "age_band", "age", "region",
              "timbre", "pace", "energy", "source"]
BLEND_COLS = ["id", "speaker_a", "speaker_b", "w", "engine", "gender", "split"]
VOICE_REF_COLS = ["voice_id", "file", "text", "sr", "duration_s", "asr_match", "candidate"]


def heldout_by_hash(voice_id, seed=7, pct=10):
    return int(hashlib.sha256(f"v7-voice-split-{seed}-{voice_id}".encode()).hexdigest()[:8], 16) % 100 < pct


def invent_voice(i, seed=7):
    """The i-th invented voice: gender alternates (exact 50/50), the other factors are seeded per voice."""
    rng = random.Random(f"v7-invent-{seed}-{i}")
    gender = ("female", "male")[i % 2]
    band = rng.choice(sorted(AGE_BANDS))
    age = rng.randint(*AGE_BANDS[band])
    region = rng.choice(sorted(REGIONS))
    timbre, pace, energy = rng.choice(sorted(TIMBRES)), rng.choice(sorted(PACES)), rng.choice(sorted(ENERGIES))
    who, pr = ("woman", "She") if gender == "female" else ("man", "He")
    art = "An" if age in (18, 80) or 80 <= age < 90 else "A"
    desc = (f"{art} {age}-year-old {who} {REGIONS[region]}. A native speaker of Spanish from Spain (European Spanish, "
            f"not Latin American). {pr} has {TIMBRES[timbre]}, {PACES[pace]} and {ENERGIES[energy]}. Casual, "
            f"everyday tone, as if talking to someone at home; not a narrator or an announcer.")
    vid = f"inv_{i:04d}"
    return {"voice_id": vid, "kind": "invented", "gender": gender,
            "split": "heldout" if heldout_by_hash(vid, seed) else "train", "description": desc, "recipe": "",
            "engine": "qwen3-design", "age_band": band, "age": age, "region": region, "timbre": timbre, "pace": pace,
            "energy": energy, "source": f"v7_gen.py voices seed {seed}"}


def draw_blends(speakers, n, split, seed=7, start=0, engine="qwen3"):
    """n blend recipes over same-gender pairs of the given split's corpus speakers, about half per gender (capped by
    the pairs available), each pair at most once, w ~ U(0.3, 0.7)."""
    rng = random.Random(f"v7-blend-{seed}-{split}")
    by = collections.defaultdict(list)
    for s in speakers:
        if s["split"] == split:
            by[s["gender"]].append(s["speaker_id"])
    pairs = {}
    for gnd, ids in by.items():
        ids = sorted(ids)
        allp = [(a, b) for k, a in enumerate(ids) for b in ids[k + 1:]]
        rng.shuffle(allp)
        pairs[gnd] = allp
    want = {g: n // 2 for g in sorted(pairs)}
    for g in sorted(pairs)[:n - sum(want.values())]:
        want[g] += 1
    short = {g: max(0, want[g] - len(pairs[g])) for g in want}  # a short gender gives its remainder to the other
    for g in want:
        want[g] = min(want[g], len(pairs[g]))
    for g, k in short.items():
        for h in want:
            if h != g and k:
                add = min(k, len(pairs[h]) - want[h])
                want[h] += add
                k -= add
    out = []
    for g in sorted(want):
        for a, b in pairs[g][:want[g]]:
            if rng.random() < 0.5:
                a, b = b, a
            out.append({"gender": g, "speaker_a": a, "speaker_b": b, "w": round(rng.uniform(0.3, 0.7), 3)})
    rng.shuffle(out)
    for k, r in enumerate(out):
        r.update(id=f"bld_{start + k:04d}", engine=engine, split=split)
    return out


def slerp(a, b, w):
    """Spherical interpolation of the directions of a and b (w=0 -> a, w=1 -> b); the norm is interpolated linearly."""
    a, b = np.asarray(a, np.float64), np.asarray(b, np.float64)
    na, nb = np.linalg.norm(a), np.linalg.norm(b)
    ua, ub = a / na, b / nb
    om = math.acos(float(np.clip(np.dot(ua, ub), -1.0, 1.0)))
    if om < 1e-6:
        u = ua
    else:
        u = (math.sin((1 - w) * om) * ua + math.sin(w * om) * ub) / math.sin(om)
    return (u * ((1 - w) * na + w * nb)).astype(np.float32)


def cmd_voices(a):
    """refs/voices.csv (every voice kind) and refs/blends.csv (blend recipes); speakers.csv is read, never written."""
    spk = list(csv.DictReader(open(REFS / "speakers.csv", encoding="utf-8")))
    rows = [{"voice_id": s["speaker_id"], "kind": "corpus", "gender": s["gender"], "split": s["split"],
             "description": "", "recipe": "", "engine": "", "source": s["corpus"]} for s in spk]
    inv = [invent_voice(i, a.seed) for i in range(a.invented)]
    blends = draw_blends(spk, a.blended_train, "train", a.seed, 0)
    blends += draw_blends(spk, a.blended_heldout, "heldout", a.seed, len(blends))
    rows += inv
    rows += [{"voice_id": b["id"], "kind": "blended", "gender": b["gender"], "split": b["split"], "description": "",
              "recipe": f"slerp({b['speaker_a']}, {b['speaker_b']}, w={b['w']})", "engine": b["engine"],
              "source": "x-vector blend of two corpus speakers"} for b in blends]
    _write_csv(REFS / "voices.csv", VOICE_COLS, rows)
    _write_csv(REFS / "blends.csv", BLEND_COLS, blends)
    c = collections.Counter((r["kind"], r["split"], r["gender"]) for r in rows)
    print(f"{REFS / 'voices.csv'}: {len(rows)} voices; " + ", ".join(f"{k[0]}/{k[1]}/{k[2]} {v}"
                                                                   for k, v in sorted(c.items())))


def load_voices(split="train", kinds=VOICE_KINDS, refs_dir=None):
    """Voices of the given kinds for plan_item: corpus (speakers.csv + refs.csv), invented (voices.csv, only those
    with a designed reference in voice_refs.csv) and blended (blends.csv, no reference audio)."""
    refs_dir = Path(refs_dir or REFS)
    out = []
    if "corpus" in kinds:
        out += [{**s, "voice_kind": "corpus"} for s in load_speakers(split, refs_dir)]
    if "invented" in kinds:
        vr = collections.defaultdict(list)
        p = refs_dir / "voice_refs.csv"
        if p.exists():
            for r in csv.DictReader(open(p, encoding="utf-8")):
                vr[r["voice_id"]].append((r["file"], r["text"]))
        for v in csv.DictReader(open(refs_dir / "voices.csv", encoding="utf-8")):
            if v["kind"] == "invented" and split in (None, v["split"]) and vr[v["voice_id"]]:
                out.append({"speaker_id": v["voice_id"], "corpus": "invented", "gender": v["gender"],
                            "voice_kind": "invented", "description": v["description"], "refs": vr[v["voice_id"]]})
    if "blended" in kinds:
        for b in csv.DictReader(open(refs_dir / "blends.csv", encoding="utf-8")):
            if split in (None, b["split"]):
                out.append({"speaker_id": b["id"], "corpus": "blended", "gender": b["gender"], "voice_kind": "blended",
                            "refs": [], "blend": {"a": b["speaker_a"], "b": b["speaker_b"], "w": float(b["w"])}})
    return out


def voice_recipe(it):
    if it.get("blend"):
        b = it["blend"]
        return f"slerp({b['a']}, {b['b']}, w={b['w']})"
    return it.get("description", "")


def cmd_design(a):
    """Invented voices -> one designed reference each: VoiceDesign renders the voice's sentence, faster-whisper
    checks it (text match >= --min-match, 4-12 s, not clipped); up to --tries candidates (new seed each), the first
    that passes is kept as refs/invented/<id>/0.wav and a row in refs/voice_refs.csv."""
    import soundfile as sf
    import torch  # noqa: F401  loads the CUDA libraries (cublas) that faster-whisper's ctranslate2 needs
    from faster_whisper import WhisperModel
    sys.path.insert(0, str(HERE))
    from v7_refs import text_match
    voices = [v for v in csv.DictReader(open(REFS / "voices.csv", encoding="utf-8"))
              if v["kind"] == "invented" and a.split in ("all", v["split"])]
    vr_path = REFS / "voice_refs.csv"
    have = {r["voice_id"] for r in csv.DictReader(open(vr_path, encoding="utf-8"))} if vr_path.exists() else set()
    if a.n:
        voices = spread_speakers([{**v, "speaker_id": v["voice_id"], "corpus": "invented"} for v in voices], a.n,
                                 a.seed)
    todo = [v for v in voices if v["voice_id"] not in have]
    eng = ENGINES["qwen3-design"]
    out = _private_dir(GEN / "qwen3-design")
    asr = None
    stats = []
    new_rows = []
    for k in range(a.tries):
        if not todo:
            break
        items = []
        for j, v in enumerate(todo):
            rng = random.Random(f"v7-design-{a.seed}-{v['voice_id']}")
            text = rng.choice(DESIGN_SENTENCES)
            items.append({"idx": j, "kind": "design", "speaker_id": v["voice_id"], "text": text,
                          "description": v["description"], "voice_kind": "invented",
                          "seed": int(hashlib.sha256(f"design-{v['voice_id']}-{k}".encode()).hexdigest()[:8], 16),
                          "style": {"qwen3": {"temperature": 0.9, "top_p": 1.0}}})  # the checkpoint's defaults
        plan = out / f"design.try{k}.plan.jsonl"
        raw = out / f"design.try{k}.raw"
        with open(plan, "w", encoding="utf-8") as f:
            for it in items:
                f.write(json.dumps(it, ensure_ascii=False) + "\n")
        cmd = [str(eng["python"]), str(Path(__file__).resolve()), "render", "--engine", "qwen3-design", "--plan",
               str(plan), "--raw", str(raw), "--max-new-tokens", "300"]  # 25 s; refs > 12 s are dropped
        done = {json.loads(ln)["idx"] for ln in open(raw / "render.jsonl", encoding="utf-8")} \
            if (raw / "render.jsonl").exists() else set()
        if len(done) < len(items) or not (raw / "render_stats.json").exists():  # a finished round is not re-run
            print("render:", " ".join(cmd), flush=True)
            subprocess.run(cmd, check=True, cwd="/")
        stats.append(json.loads((raw / "render_stats.json").read_text()))
        if asr is None:
            asr = WhisperModel(a.whisper, device="cuda", compute_type="float16")
        recs = {json.loads(ln)["idx"]: json.loads(ln) for ln in open(raw / "render.jsonl", encoding="utf-8")}
        failed, reasons = [], collections.Counter()
        for it, v in zip(items, todo):
            rec = recs.get(it["idx"], {})
            why = ""
            if not rec.get("ok"):
                why = "render_failed"
            else:
                x, sr = sf.read(raw / f"{it['idx']}.wav", dtype="float32")
                dur = len(x) / sr
                pk = float(np.max(np.abs(x))) if len(x) else 0.0
                x16 = resample_to_16k(x / max(pk, 1e-9) * 0.9, sr)
                segs, _ = asr.transcribe(x16, language="es", beam_size=5, condition_on_previous_text=False)
                m = text_match(" ".join(s.text for s in segs), it["text"])
                if not 4.0 <= dur <= 12.0:
                    why = "duration"
                elif m < a.min_match:
                    why = "asr_mismatch"
                elif pk < 10 ** (-30 / 20):
                    why = "level_quiet"
            if why:
                reasons[why] += 1
                failed.append(v)
                continue
            d = _private_dir(REFS / "invented" / v["voice_id"])
            y = x / pk * 10 ** (-3 / 20)
            sf.write(d / "0.wav", (y * 32767).astype(np.int16), sr, subtype="PCM_16")
            new_rows.append({"voice_id": v["voice_id"], "file": f"invented/{v['voice_id']}/0.wav", "text": it["text"],
                             "sr": sr, "duration_s": round(dur, 2), "asr_match": round(m, 3), "candidate": k})
        for f in raw.glob("*.wav"):  # candidates are temporary; only the kept reference stays
            f.unlink()
        print(f"design try {k}: {len(todo)} voices, kept {len(todo) - len(failed)}, failed {dict(reasons)}",
              flush=True)
        todo = failed
    rows = (list(csv.DictReader(open(vr_path, encoding="utf-8"))) if vr_path.exists() else []) + new_rows
    _write_csv(vr_path, VOICE_REF_COLS, rows)
    summ = {"voices": len(voices), "designed_now": len(new_rows), "no_ref_after_tries": len(todo),
            "renders": [{k: s[k] for k in ("items", "rendered", "wall_s", "clips_per_hour", "gpu_max_alloc_gb",
                                           "gpu_max_reserved_gb")} for s in stats]}
    (out / f"design.{a.split}.stats.json").write_text(json.dumps(summ, indent=1))
    print(json.dumps(summ))


def parse_shares(s):
    """'corpus:0.5,invented:0.3,blended:0.2' -> {kind: share} (normalised to sum 1)."""
    d = {k: float(v) for k, v in (x.split(":") for x in s.split(","))}
    bad = set(d) - set(VOICE_KINDS)
    if bad or not d or sum(d.values()) <= 0:
        raise ValueError(f"bad shares {s!r}")
    tot = sum(d.values())
    return {k: v / tot for k, v in d.items()}


def share_counts(shares, n):
    """Largest-remainder split of n voices over the kinds (sums to n exactly)."""
    raw = {k: shares[k] * n for k in shares}
    out = {k: int(math.floor(v)) for k, v in raw.items()}
    for k in sorted(raw, key=lambda k: (-(raw[k] - out[k]), k))[:n - sum(out.values())]:
        out[k] += 1
    return out


def select_voices(shares, n, split="train", seed=7, refs_dir=None):
    """n voices drawn over the kinds with the given shares, each kind spread over its (corpus, gender) strata."""
    out = []
    for kind, k in share_counts(shares, n).items():
        pool = load_voices(split, (kind,), refs_dir)
        if k > len(pool):
            raise ValueError(f"{kind}: {k} voices wanted, {len(pool)} available ({split})")
        out += spread_speakers(pool, k, seed)
    return out


TEXT_FIELDS = ("prefix", "command", "subtype", "variant", "target", "text", "prefix_words", "has_prefix",
               "has_command", "style")


def copy_texts(items, src_items):
    """Give each item the text (and style) of the source plan's item of the same kind, in order, cycling: the new
    voices say exactly the texts of an earlier bake."""
    by = collections.defaultdict(list)
    for s in src_items:
        by[s["kind"]].append(s)
    seen = collections.Counter()
    for it in items:
        src = by[it["kind"]]
        if not src:
            raise ValueError(f"no {it['kind']} items in the source plan")
        s = src[seen[it["kind"]] % len(src)]
        seen[it["kind"]] += 1
        it.update({f: s[f] for f in TEXT_FIELDS if f in s})
        it["text_src_idx"] = s["idx"]
    return items


def cmd_plan(a):
    cfg = load_text_config()
    commands = load_commands()
    if getattr(a, "shares", ""):
        if not a.speakers:
            raise SystemExit("--shares needs --speakers (total voices)")
        speakers = select_voices(parse_shares(a.shares), a.speakers, a.split, a.seed)
    else:
        speakers = load_speakers(a.split)
        if a.speakers:
            speakers = spread_speakers(speakers, a.speakers, a.seed)
    per = {k: int(v) for k, v in (x.split(":") for x in a.per.split(","))}
    items, i = [], 0
    for kind, n in per.items():
        for j in range(n * len(speakers)):  # per speaker: n of each kind, the same speaker order for every kind
            it = plan_item(cfg, commands, speakers, a.set, kind + "@spk", j, a.seed)
            it["idx"] = i
            items.append(it)
            i += 1
    if getattr(a, "texts_from", ""):
        copy_texts(items, [json.loads(ln) for ln in open(GEN / f"{a.texts_from}.plan.jsonl", encoding="utf-8")])
    out = _private_dir(GEN)
    p = out / f"{a.set}.plan.jsonl"
    with open(p, "w", encoding="utf-8") as f:
        for it in items:
            f.write(json.dumps(it, ensure_ascii=False) + "\n")
    os.chmod(p, 0o600)
    print(f"{p}: {len(items)} items, {len(speakers)} speakers, "
          f"{dict(collections.Counter(it['kind'] for it in items))}, voice kinds "
          f"{dict(collections.Counter(s.get('voice_kind', 'corpus') for s in speakers))}, genders "
          f"{dict(collections.Counter(s['gender'] for s in speakers))}")


# ---------------------------------------------------------------- commands from the public HA intents (es)

SPAIN_BAD = re.compile(r"\b(prend\w*|focos?|ampolletas?|departamentos?|acá|piezas?|recámaras?|cámaras?|abanicos?|"
                       r"aposentos?|computadoras?|celular\w*|regálame|ahorita|carro)\b")
ACCENT_FINAL_OK = {"está", "más", "aquí", "allí", "ahí", "sofá", "café", "qué", "sí", "también", "será", "podrá",
                   "dé", "después", "inglés", "francés", "estás", "demás", "atrás", "jamás", "mamá", "papá",
                   "habrá", "tendrá", "irá", "quizá", "ya está", "salón", "jardín", "balcón", "habitación", "acción",
                   "canción", "posición", "televisión", "calefacción", "ventilación", "iluminación", "dirección",
                   "estación", "opción", "función", "temporización", "programación", "configuración", "ubicación",
                   "información", "descripción", "reproducción", "aspiración", "climatización", "sesión", "rincón",
                   "cajón", "camión", "avión", "botón", "interruptor", "ratón", "limón", "jamón", "melón", "turrón",
                   "atún", "según", "algún", "ningún", "común", "detrás", "además", "compás"}


def spain_ok(text):
    """No Latin American words or voseo forms (owner decision 2026-12-15: Spain Spanish only)."""
    t = text.lower()
    if SPAIN_BAD.search(t):
        return False
    for w in re.findall(r"[a-záéíóúüñ]+", t):
        if w in ACCENT_FINAL_OK:
            continue
        if re.search(r"[áéí]$", w) or re.search(r"(ás|és|ís)$", w):  # apagá, encendé, subí, podés, animás
            return False
    return True


NUM_UNITS = ["cero", "uno", "dos", "tres", "cuatro", "cinco", "seis", "siete", "ocho", "nueve", "diez", "once", "doce",
             "trece", "catorce", "quince", "dieciséis", "diecisiete", "dieciocho", "diecinueve", "veinte",
             "veintiuno", "veintidós", "veintitrés", "veinticuatro", "veinticinco", "veintiséis", "veintisiete",
             "veintiocho", "veintinueve"]
NUM_TENS = {30: "treinta", 40: "cuarenta", 50: "cincuenta", 60: "sesenta", 70: "setenta", 80: "ochenta",
            90: "noventa"}
NUM_HUNDREDS = {100: "cien", 200: "doscientos", 300: "trescientos", 400: "cuatrocientos", 500: "quinientos",
                600: "seiscientos", 700: "setecientos", 800: "ochocientos", 900: "novecientos"}


def num_es(n):
    n = int(n)
    if n < 30:
        return NUM_UNITS[n]
    if n < 100:
        t, u = n - n % 10, n % 10
        return NUM_TENS[t] + (f" y {NUM_UNITS[u]}" if u else "")
    if n < 1000:
        h, r = n - n % 100, n % 100
        head = "ciento" if h == 100 and r else NUM_HUNDREDS[h]
        return head + (f" {num_es(r)}" if r else "")
    if n < 10000:
        m, r = n // 1000, n % 1000
        return ("mil" if m == 1 else f"{num_es(m)} mil") + (f" {num_es(r)}" if r else "")
    raise ValueError(n)


GROCERIES = ["leche", "pan", "huevos", "tomates", "café", "aceite", "papel higiénico", "detergente", "fruta", "yogures",
             "arroz", "pilas", "patatas", "cebollas", "queso", "manzanas", "pasta", "agua", "galletas", "sal"]
SLOT_DEFAULTS = {
    "area": ["cocina", "salón", "dormitorio", "baño", "comedor", "pasillo", "entrada", "despacho", "terraza", "garaje",
             "jardín", "habitación de invitados", "estudio", "recibidor", "balcón", "dormitorio principal"],
    "name": ["lámpara de pie", "luz del techo", "ventilador", "televisor", "tele", "radiador", "calefacción",
             "aire acondicionado", "persiana", "toldo", "cafetera", "enchufe", "altavoz", "purificador",
             "deshumidificador", "lavavajillas", "lavadora", "tira de led", "lámpara de la mesilla", "flexo",
             "calentador", "extractor", "lámpara grande", "luz de la mesa"],
    "floor": ["baja", "primera", "segunda", "de arriba", "de abajo"],
    "timer_name": ["pasta", "horno", "lavadora", "huevos", "arroz", "bizcocho", "pizza"],
    "zone": ["casa", "trabajo"],
    "search_query": ["música relajante", "jazz", "las noticias", "música clásica", "pop español", "flamenco",
                     "rock de los ochenta", "la radio", "música para cocinar", "un podcast de ciencia"],
    "message": ["la cena está lista", "salimos en cinco minutos", "a comer", "bajad a cenar", "nos vamos ya"],
    "shopping_list_item": GROCERIES, "item": GROCERIES,
    "todo_list_item": ["sacar la basura", "regar las plantas", "poner la lavadora", "llamar al fontanero",
                       "comprar pilas", "limpiar el horno"],
    "domain": ["luces", "ventiladores", "persianas", "interruptores", "enchufes"],
    "state": ["encendido", "apagado", "abierto", "cerrado"],
    "device_class": ["ventana", "puerta", "persiana"],
    "timer_command": ["apaga la luz", "enciende el ventilador", "baja la persiana"],
    "temperature": list(range(17, 27)), "brightness": list(range(10, 101, 10)), "percentage": list(range(10, 101, 10)),
    "position": list(range(0, 101, 10)), "volume": list(range(10, 101, 10)), "volume_level": list(range(1, 11)),
    "volume_step": list(range(5, 31, 5)), "volume_step_up": list(range(5, 31, 5)),
    "volume_step_down": list(range(5, 31, 5)), "fan_speed": list(range(10, 101, 10)),
    "timer_seconds": [10, 15, 20, 30, 45], "timer_minutes": [1, 2, 3, 5, 10, 12, 15, 20, 25, 30, 40, 45],
    "timer_hours": [1, 2, 3], "color_temperature": [2700, 3000, 4000, 5000, 6500],
}
NAME_BY_INTENT = {"List": ["compra", "tareas", "pendientes", "la semana"], "scene": ["cine", "cena", "lectura",
                  "buenas noches", "relax"], "script": ["buenos días", "salir de casa", "llegar a casa"],
                  "Lock": ["puerta principal", "cerradura de la entrada"]}


def parse_tpl(s):
    """hassil-style template -> tree: ('seq', [...]), ('alt', [...]), ('opt', node), ('perm', [...]),
    ('txt', str), ('list', name), ('rule', name)."""
    pos = [0]

    def group(close):
        parts, seps, cur, buf = [], [], [], []

        def flush():
            if buf:
                cur.append(("txt", "".join(buf)))
                buf.clear()
        while pos[0] < len(s):
            c = s[pos[0]]
            if close and c == close:
                pos[0] += 1
                break
            pos[0] += 1
            if c in "|;":
                flush()
                parts.append(("seq", cur))
                seps.append(c)
                cur = []
            elif c == "(":
                flush()
                cur.append(group(")"))
            elif c == "[":
                attached = bool(buf) and buf[-1].isalpha()  # "apunt[a|e|ar|á]": a word ending, not optional
                flush()
                g = group("]")
                cur.append(g if attached and g[0] == "alt" else ("opt", g))
            elif c in "{<":
                flush()
                end = s.index("}" if c == "{" else ">", pos[0])
                name = s[pos[0]:end]
                pos[0] = end + 1
                cur.append(("list", name.split(":")[0]) if c == "{" else ("rule", name))
            else:
                buf.append(c)
        flush()
        parts.append(("seq", cur))
        if ";" in seps:
            return ("perm", parts)
        return ("alt", parts) if len(parts) > 1 else parts[0]
    return group(None)


class Expander:
    def __init__(self, rules, lists, rng):
        self.rules, self.lists, self.rng = rules, lists, rng
        self.cache = {}
        self.names = SLOT_DEFAULTS["name"]

    def tree(self, s):
        if s not in self.cache:
            self.cache[s] = parse_tpl(s)
        return self.cache[s]

    def sample(self, node):
        t = node[0]
        if t == "txt":
            return node[1]
        if t == "seq":
            return "".join(self.sample(n) for n in node[1])
        if t == "alt":
            return self.sample(self.rng.choice(node[1]))
        if t == "opt":
            return self.sample(node[1]) if self.rng.random() < 0.4 else ""
        if t == "perm":
            parts = [self.sample(n).strip() for n in node[1]]
            self.rng.shuffle(parts)
            return " ".join(parts)
        if t == "rule":
            if node[1] not in self.rules:
                raise KeyError(f"rule {node[1]}")
            return self.sample(self.tree(self.rules[node[1]]))
        if t == "list":
            return self.slot(node[1])
        raise ValueError(t)

    def slot(self, name):
        if name == "name":
            return self.rng.choice(self.names)
        if name in SLOT_DEFAULTS:
            v = self.rng.choice(SLOT_DEFAULTS[name])
            return num_es(v) if isinstance(v, int) else v
        spec = self.lists.get(name)
        if spec is None:
            raise KeyError(f"list {name}")
        if "values" in spec:
            v = self.rng.choice(spec["values"])
            v = v.get("in", v.get("out")) if isinstance(v, dict) else v
            return self.sample(self.tree(str(v)))
        if "range" in spec:
            r = spec["range"]
            return num_es(self.rng.randrange(int(r["from"]), int(r["to"]) + 1, int(r.get("step", 1))))
        raise KeyError(f"list {name}")


def clean_command(s):
    s = re.sub(r"\s+", " ", s).strip(" ,.")
    s = re.sub(r"\s+([,.?!])", r"\1", s)
    return s


ARTICLES = {"el", "la", "los", "las", "un", "una", "unos", "unas", "del", "al"}
DETS = ARTICLES | {"mi", "mis", "tu", "tus", "su", "sus", "este", "esta", "estos", "estas"}
MASC_A = {"día", "agua", "sofá", "mapa", "clima", "tema", "programa", "sistema", "aire"}
NUM_WORDS = set(NUM_UNITS[2:]) | set(NUM_TENS.values()) | {"cien"}
UNITS = {"minuto", "hora", "segundo", "grado", "minutos", "horas", "segundos", "grados"}


def agreement_ok(s):
    """Cheap determiner-noun and number-noun agreement checks for the permissive HA templates."""
    w = s.split()
    for a, b in zip(w, w[1:]):
        if a in DETS and b in DETS:
            return False  # "mi el", "del el"
        if a in ("el", "del", "al", "un", "este", "la", "una", "esta", "mi", "tu", "su") and b.endswith("s") \
                and b not in ("más",):
            if b not in NUM_WORDS and not b.endswith(("és", "ás")):
                return False
        if a in ("los", "las", "unos", "unas", "mis", "tus", "sus", "estos", "estas") and not b.endswith("s") \
                and b not in NUM_WORDS:
            return False
        if a in ("la", "una", "esta", "las", "unas", "estas") and re.search(r"(o|os|or|ores)$", b):
            return False
        if a in ("el", "un", "los", "unos", "este", "estos", "del", "al") and re.search(r"(a|as)$", b) and b not in MASC_A:
            return False
        if a in NUM_WORDS and a not in ("uno",) and b in UNITS and not b.endswith("s"):
            return False  # "quince minuto"
        if a in ("un", "una", "uno") and b in UNITS and b.endswith("s"):
            return False  # "un horas"
    return True


def command_ok(s):
    if not s or re.search(r"[0-9%/{}<>\[\]()|;:]", s):
        return False
    if re.search(r"zce|zcer|zcé", s):
        return False
    n = len(s.split())
    return 2 <= n <= 14 and spain_ok(s) and agreement_ok(s)


def expand_intents(root, per_template=3, seed=7):
    """-> {intent: [commands]} sampled from every sentence template of sentences/es."""
    import yaml
    root = Path(root)
    rules = {}
    for f in sorted((root / "rules" / "es").glob("*.yaml")):
        rules.update((yaml.safe_load(open(f, encoding="utf-8")) or {}).get("expansion_rules", {}))
    lists = {}
    for f in sorted((root / "lists" / "es").glob("*.yaml")):
        lists.update((yaml.safe_load(open(f, encoding="utf-8")) or {}).get("lists", {}))
    out = collections.defaultdict(list)
    rng = random.Random(f"v7-commands-{seed}")
    for f in sorted((root / "sentences" / "es").glob("*/*.yaml")):
        doc = yaml.safe_load(open(f, encoding="utf-8")) or {}
        intent = f.parent.name
        ex = Expander({**rules, **doc.get("expansion_rules", {})}, {**lists, **doc.get("lists", {})}, rng)
        for key, names in NAME_BY_INTENT.items():
            if key in intent or key in f.stem:
                ex.names = names
        for block in doc.get("data", []):
            for tpl in block.get("sentences", []):
                for _ in range(per_template):
                    try:
                        s = clean_command(ex.sample(ex.tree(tpl)))
                    except (KeyError, ValueError):
                        break
                    if command_ok(s):
                        out[intent].append(s)
    return out


def balance_commands(by_intent, n_max, seed=7):
    """Round-robin over the intents (each list deduplicated, in seeded order) up to n_max commands."""
    rng = random.Random(f"v7-balance-{seed}")
    pools = {}
    for k in sorted(by_intent):
        u = sorted(set(by_intent[k]))
        rng.shuffle(u)
        pools[k] = u
    out, seen = [], set()
    while len(out) < n_max and any(pools.values()):
        for k in sorted(pools):
            while pools[k]:
                s = pools[k].pop()
                if s not in seen:
                    seen.add(s)
                    out.append(s)
                    break
            if len(out) >= n_max:
                break
    return out


def cmd_commands(a):
    by = expand_intents(a.intents, a.per_template, a.seed)
    cmds = balance_commands(by, a.n, a.seed)
    _private_dir(Path(a.out).parent)
    with open(a.out, "w", encoding="utf-8") as f:
        f.write("# Spain-Spanish home commands sampled from home-assistant/intents sentences/es (Apache-2.0), "
                "generic slot values, no household names. v7_gen.py commands\n")
        for s in cmds:
            f.write(s + "\n")
    os.chmod(a.out, 0o600)
    print(f"{a.out}: {len(cmds)} commands from {len(by)} intents; "
          f"{sum(len(v) for v in by.values())} samples before dedup")


# ---------------------------------------------------------------- render worker (runs in the engine venv)

def _private_dir(p):
    p = Path(p)
    p.mkdir(parents=True, exist_ok=True)
    os.chmod(p, 0o700)
    return p


def cmd_render(a):
    """Engine side: raw float32 WAVs at the engine rate, one per plan item, plus <raw>/render.jsonl."""
    import soundfile as sf
    import torch
    eng = ENGINES[a.engine]
    items = [json.loads(ln) for ln in open(a.plan, encoding="utf-8")]
    if a.limit:
        items = items[:a.limit]
    raw = _private_dir(a.raw)
    done = set()
    log_path = raw / "render.jsonl"
    if log_path.exists():
        done = {json.loads(ln)["idx"] for ln in open(log_path, encoding="utf-8")}
    todo = [it for it in items if it["idx"] not in done]
    log = open(log_path, "a", encoding="utf-8")
    torch.backends.cuda.matmul.allow_tf32 = True
    t_load = time.time()
    if eng["kind"] == "chatterbox":
        sys.path.insert(0, str(eng["code"]))
        from chatterbox.tts import ChatterboxTTS
        model = ChatterboxTTS.from_local(eng["ckpt"], "cuda", t3_filename=eng["t3"], s3gen_filename=eng["s3gen"])
        sr = model.sr
    else:
        from huggingface_hub import snapshot_download
        from qwen_tts import Qwen3TTSModel
        local = snapshot_download(eng["model"], local_files_only=True)  # a local path: no hub calls offline
        model = Qwen3TTSModel.from_pretrained(local, device_map="cuda:0", dtype=torch.bfloat16,
                                              attn_implementation="sdpa")
        sr = None
    load_s = time.time() - t_load
    torch.cuda.reset_peak_memory_stats()
    t0 = time.time()
    n_ok = 0
    if eng["kind"] == "chatterbox":
        for it in todo:
            st = it["style"]["chatterbox"]
            torch.manual_seed(it["seed"])
            g0 = time.time()
            try:
                if it.get("blend") or not it.get("ref_file"):
                    raise ValueError("chatterbox needs reference audio: blended voices are qwen3 only")
                # conditionals are rebuilt per item: caching them per ref held ~190 MB of GPU memory per ref
                # (CUDA OOM after ~60 refs on the 16 GB card), and refs rarely repeat inside a set
                wav = model.generate(it["text"], audio_prompt_path=str(REFS / it["ref_file"]), language_id="es",
                                     exaggeration=st["exaggeration"], cfg_weight=st["cfg"],
                                     temperature=st["temperature"])
                model.conds = None
                x = wav.squeeze(0).cpu().numpy().astype(np.float32)
                sf.write(raw / f"{it['idx']}.wav", x, sr, subtype="FLOAT")
                rec = {"idx": it["idx"], "ok": 1, "sr": sr, "n": len(x), "gen_s": round(time.time() - g0, 3),
                       "style": st}
                n_ok += 1
            except Exception as e:  # noqa: BLE001  a failed render is a drop, not a crash
                rec = {"idx": it["idx"], "ok": 0, "error": repr(e)[:300], "gen_s": round(time.time() - g0, 3)}
            wav = None
            torch.cuda.empty_cache()
            rec["mem_gb"] = round(torch.cuda.memory_allocated() / 2**30, 2)
            log.write(json.dumps(rec) + "\n")
            log.flush()
    else:
        prompts = {}
        spk_vecs = {}  # corpus speaker -> mean x-vector, in memory only (never written)
        bs = eng["batch"]

        def xvec(path):
            import librosa
            w, _ = librosa.load(str(REFS / path), sr=model.model.speaker_encoder_sample_rate)
            return model.model.extract_speaker_embedding(audio=w, sr=model.model.speaker_encoder_sample_rate)

        def speaker_vec(sid):
            if sid not in spk_vecs:
                files = [r["file"] for r in csv.DictReader(open(REFS / "refs.csv", encoding="utf-8"))
                         if r["speaker_id"] == sid]
                if not files:
                    raise ValueError(f"no refs for {sid}")
                spk_vecs[sid] = torch.stack([xvec(f).float() for f in files]).mean(0).cpu().numpy()
            return spk_vecs[sid]

        def prompt_for(it):
            from qwen_tts.inference.qwen3_tts_model import VoiceClonePromptItem
            if it.get("blend"):
                b = it["blend"]
                key = ("blend", b["a"], b["b"], b["w"])
                if key not in prompts:
                    v = torch.from_numpy(slerp(speaker_vec(b["a"]), speaker_vec(b["b"]), b["w"]))
                    prompts[key] = VoiceClonePromptItem(ref_code=None, ref_spk_embedding=v.to(model.model.dtype),
                                                        x_vector_only_mode=True, icl_mode=False, ref_text=None)
                return prompts[key]
            ref = str(REFS / it["ref_file"])
            key = (ref, bool(eng.get("xvec_only")))
            if key not in prompts:
                prompts[key] = model.create_voice_clone_prompt(
                    ref_audio=ref, ref_text=None if eng.get("xvec_only") else it["ref_text"],
                    x_vector_only_mode=bool(eng.get("xvec_only")))[0]
            return prompts[key]

        for k in range(0, len(todo), bs):
            batch = todo[k:k + bs]
            st = batch[0]["style"]["qwen3"]  # one sampling setting per batch (the engine samples per call)
            torch.manual_seed(batch[0]["seed"])
            g0 = time.time()
            try:
                if eng.get("mode") == "design":
                    wavs, sr = model.generate_voice_design(
                        text=[it["text"] for it in batch], instruct=[it["description"] for it in batch],
                        language="Spanish", temperature=st["temperature"], top_p=st["top_p"],
                        max_new_tokens=a.max_new_tokens)
                else:
                    wavs, sr = model.generate_voice_clone(text=[it["text"] for it in batch], language="Spanish",
                                                          voice_clone_prompt=[prompt_for(it) for it in batch],
                                                          temperature=st["temperature"], top_p=st["top_p"],
                                                          max_new_tokens=a.max_new_tokens)
                dt = (time.time() - g0) / len(batch)
                for it, x in zip(batch, wavs):
                    x = np.asarray(x, np.float32).reshape(-1)
                    sf.write(raw / f"{it['idx']}.wav", x, sr, subtype="FLOAT")
                    log.write(json.dumps({"idx": it["idx"], "ok": 1, "sr": sr, "n": len(x), "gen_s": round(dt, 3),
                                          "style": st}) + "\n")
                    n_ok += 1
            except Exception as e:  # noqa: BLE001
                for it in batch:
                    log.write(json.dumps({"idx": it["idx"], "ok": 0, "error": repr(e)[:300],
                                          "gen_s": round((time.time() - g0) / len(batch), 3)}) + "\n")
            log.flush()
    wall = time.time() - t0
    stats = {"engine": a.engine, "items": len(todo), "rendered": n_ok, "wall_s": round(wall, 1),
             "load_s": round(load_s, 1), "clips_per_hour": round(n_ok / wall * 3600, 1) if wall > 0 else None,
             "gpu_max_alloc_gb": round(torch.cuda.max_memory_allocated() / 2 ** 30, 2),
             "gpu_max_reserved_gb": round(torch.cuda.max_memory_reserved() / 2 ** 30, 2)}
    (raw / "render_stats.json").write_text(json.dumps(stats, indent=1))
    print(json.dumps(stats), flush=True)


# ---------------------------------------------------------------- post-processing (runs in $KH/.venv)

def resample_to_16k(x, sr):
    from math import gcd
    from scipy.signal import resample_poly
    if sr == RATE:
        return x.astype(np.float32)
    g = gcd(int(sr), RATE)
    return resample_poly(x, RATE // g, int(sr) // g).astype(np.float32)


def word_spans(words, spans, ratio):
    """MMS_FA token spans per word -> [(start_s, end_s, score)]."""
    out = []
    for sp in spans:
        a, b = sp[0].start * ratio, sp[-1].end * ratio
        sc = float(np.mean([t.score for t in sp]))
        out.append((a, b, sc))
    return out


def asr_ref(r):
    return r["asr_full"] if r["kind"] in ("pos", "near") else r["asr_text"]


def text_similarity(a, b):
    import difflib
    a, b = norm(a), norm(b)
    return difflib.SequenceMatcher(None, a, b).ratio() if a and b else 0.0


def lenient_kiwi_ok(r):
    """Diagnostic: the pre-registered check with "kiwi" counted as a kivi spelling (Whisper's lexical prior writes
    the real word "kiwi" for /kibi/ too)."""
    t = re.sub(r"\b(kiwi|quiwi)\b", "kivi", norm(asr_ref(r)))
    return asr_check(r["kind"], r["target"], t)[0] if r["kind"] != "ctx_neg" else bool(r["asr_ok"])


def cut_point(phrase_end, next_start, margin=0.12):
    """Cut after the phrase: `margin` after its aligned end (MMS_FA ends tend to be early; the level of the last
    vowel falls within 30-100 ms of it), but never past the midpoint to the next word."""
    if next_start is None:
        return phrase_end + margin
    return min(phrase_end + margin, phrase_end + max(0.0, next_start - phrase_end) / 2)


def target_word_range(render_words, target_words):
    """Index range of the target words inside the rendered words (first match). -> (i0, i1) or None."""
    n = len(target_words)
    for i in range(len(render_words) - n + 1):
        if render_words[i:i + n] == target_words:
            return i, i + n
    return None


def duration_filter(rows, lo=1, hi=99, min_n=20):
    """P2 filter 2: per target text, durations outside the lo-hi percentiles (only when a text has >= min_n clips).
    rows: [{'target', 'duration_s'}] -> set of row indexes to drop."""
    by = collections.defaultdict(list)
    for i, r in enumerate(rows):
        by[(r["kind"], r["target"])].append(i)
    bad = set()
    for _, idx in by.items():
        if len(idx) < min_n:
            continue
        d = np.array([rows[i]["duration_s"] for i in idx])
        a, b = np.percentile(d, lo), np.percentile(d, hi)
        bad |= {i for i, x in zip(idx, d) if x < a or x > b}
    return bad


def level_check(x, clip_level=0.999, min_peak_db=-30.0):
    peak = float(np.max(np.abs(x))) if len(x) else 0.0
    if int(np.sum(np.abs(x) >= clip_level)) > 2:
        return False, "level_clipped", peak
    if 20 * math.log10(peak + 1e-9) < min_peak_db:
        return False, "level_quiet", peak
    return True, "", peak


def cmd_gen(a):
    eng = ENGINES[a.engine]
    plan = GEN / f"{a.set}.plan.jsonl"
    out = _private_dir(GEN / a.engine)
    raw = out / f"{a.set}.raw"
    if not a.skip_render:
        cmd = [str(eng["python"]), str(Path(__file__).resolve()), "render", "--engine", a.engine, "--plan", str(plan),
               "--raw", str(raw)] + (["--limit", str(a.limit)] if a.limit else [])
        print("render:", " ".join(cmd), flush=True)
        subprocess.run(cmd, check=True, cwd="/")
    post(a, plan, out, raw)


def post(a, plan, out, raw):
    import soundfile as sf
    import torch
    import torchaudio
    from faster_whisper import WhisperModel
    items = {it["idx"]: it for it in (json.loads(ln) for ln in open(plan, encoding="utf-8"))}
    recs = {}
    for ln in open(raw / "render.jsonl", encoding="utf-8"):
        r = json.loads(ln)
        recs[r["idx"]] = r
    asr = WhisperModel(a.whisper, device="cuda", compute_type="float16")
    bundle = torchaudio.pipelines.MMS_FA
    fa = bundle.get_model(with_star=False).to("cuda").eval()
    tok, aligner = bundle.get_tokenizer(), bundle.get_aligner()
    wdir = _private_dir(out / a.set)

    def transcribe(x):
        pad = np.zeros(int(0.3 * RATE), np.float32)
        segs, _ = asr.transcribe(np.concatenate([pad, x, pad]), language="es", beam_size=5,
                                 condition_on_previous_text=False, vad_filter=False)
        return " ".join(s.text.strip() for s in segs).strip()

    rows, drops, kept = [], [], []
    for idx in sorted(recs):
        it, rec = items[idx], recs[idx]
        base = {"idx": idx, "voice": it["speaker_id"], "kind": it["kind"], "target": it.get("target", "")}
        if not rec.get("ok"):
            drops.append({**base, "reason": "render_failed"})
            continue
        x, sr = sf.read(raw / f"{idx}.wav", dtype="float32")
        x = resample_to_16k(x, sr)
        pk = float(np.max(np.abs(x))) if len(x) else 0.0
        if pk > 0.98:  # float renders can overshoot 1.0 without real clipping: rescale, keep only true flat-tops
            x = x * (0.98 / pk)
        render_words = norm(it["text"]).split()
        try:
            with torch.inference_mode():
                em, _ = fa(torch.from_numpy(x)[None].to("cuda"))
                spans = aligner(em[0], tok(render_words))
            ws = word_spans(render_words, spans, x.shape[0] / em.shape[1] / RATE)
        except Exception:  # noqa: BLE001  (e.g. a render too short for its text)
            drops.append({**base, "reason": "align_failed"})
            continue
        tw = norm(it.get("target", "")).split()
        rng_t = target_word_range(render_words, tw) if tw else None
        info = {"phrase_start": "", "phrase_end": "", "cmd_start": ""}
        align_score = float(np.mean([w[2] for w in ws])) if ws else 0.0
        asr_full = ""
        if it["kind"] in ("pos", "near"):
            i0, i1 = rng_t
            align_score = float(np.mean([w[2] for w in ws[i0:i1]]))
            nxt = ws[i1][0] if i1 < len(ws) else None
            t0 = max(0.0, ws[i0][0] - 0.1)
            t1 = cut_point(ws[i1 - 1][1], nxt)
            asr_full = transcribe(x)
            y = x[int(t0 * RATE):int(t1 * RATE)].copy()
            f = min(len(y), int(0.01 * RATE))
            if f:
                y[-f:] *= np.linspace(1, 0, f, dtype=np.float32)
            info.update(phrase_start=int((ws[i0][0] - t0) * RATE), phrase_end=int((ws[i1 - 1][1] - t0) * RATE))
        else:
            t0 = max(0.0, ws[0][0] - 0.1)
            t1 = min(len(x) / RATE, ws[-1][1] + 0.15)
            y = x[int(t0 * RATE):int(t1 * RATE)]
            if rng_t:
                i0, i1 = rng_t
                info.update(phrase_start=int((ws[i0][0] - t0) * RATE), phrase_end=int((ws[i1 - 1][1] - t0) * RATE))
            if it["command"]:
                ci = len(render_words) - len(norm(it["command"]).split())
                info["cmd_start"] = int((ws[ci][0] - t0) * RATE)
        text = transcribe(y)
        dur = len(y) / RATE
        row = {**it, **info, "asr_text": text, "asr_full": asr_full, "align_score": round(align_score, 3),
               "duration_s": round(dur, 3), "gen_s": rec.get("gen_s", ""), "y": y}
        rows.append(row)
    # filters in order: asr, duration, align, level
    keep = []
    for r in rows:
        ok, why = (True, "")
        if r["kind"] == "ctx_neg" and not r.get("target"):  # plain command: no kivi spelling
            ok, why = (not has_kivi(norm(r["asr_text"]).split()), "asr_kivi")
        else:  # pos / near: the whole render's ASR (the short cut clip's ASR is a diagnostic only)
            ok, why = asr_check(r["kind"] if r["kind"] != "ctx_neg" else "near", r.get("target", ""), asr_ref(r))
        r["asr_ok"] = int(ok)
        r["asr_match"] = round(text_similarity(asr_ref(r), r["text"]), 3)
        if ok and r["asr_match"] < a.min_match:  # extra or missing words (e.g. reference text leaking in)
            ok, why = False, "asr_mismatch"
        r["asr_strict_ok"] = int(ok)
        if not ok:
            drops.append({k: r.get(k, "") for k in DROP_COLS} | {"voice": r["speaker_id"], "reason": why})
        else:
            keep.append(r)
    bad = duration_filter(keep)
    keep2 = []
    for i, r in enumerate(keep):
        if i in bad:
            drops.append({k: r.get(k, "") for k in DROP_COLS} | {"voice": r["speaker_id"], "reason": "duration"})
        elif r["align_score"] < a.align_floor:
            drops.append({k: r.get(k, "") for k in DROP_COLS} | {"voice": r["speaker_id"], "reason": "align"})
        else:
            ok, why, peak = level_check(r["y"])
            if not ok:
                drops.append({k: r.get(k, "") for k in DROP_COLS} | {"voice": r["speaker_id"], "reason": why,
                                                                       "peak_dbfs": round(20 * math.log10(peak + 1e-9), 1)})
            else:
                keep2.append(r)
    rng = random.Random(f"v7-level-{a.set}-{a.engine}")
    man = []
    for r in keep2:
        peak_db = round(rng.uniform(-12, -1), 2)
        y = r["y"] / (np.max(np.abs(r["y"])) or 1.0) * 10 ** (peak_db / 20)
        name = f"{a.engine}_{r['kind']}_{r['idx']:06d}.wav"
        sf.write(wdir / name, (y * 32767).astype(np.int16), RATE, subtype="PCM_16")
        st = r["style"]["chatterbox" if ENGINES[a.engine]["kind"] == "chatterbox" else "qwen3"]
        man.append({**{k: r.get(k, "") for k in MANIFEST_COLS},
                    "file": name, "set": a.set, "voice": r["speaker_id"], "model": a.engine, "engine": a.engine,
                    "ref_speaker": r["speaker_id"], "text": r.get("target") or r["text"], "render_text": r["text"],
                    "joiner": "", "phonemes": "", "head_samples": r["phrase_end"], "total_samples": len(y),
                    "peak_db": peak_db, "zero_share": round(float(np.mean(y == 0)), 4), "warp": 1.0,
                    "voice_kind": r.get("voice_kind", "corpus"), "voice_recipe": voice_recipe(r),
                    "style_exaggeration": st.get("exaggeration", ""), "style_cfg": st.get("cfg", ""),
                    "style_temperature": st.get("temperature", ""), "style_top_p": st.get("top_p", "")})
    _write_csv(out / f"{a.set}.manifest.csv", MANIFEST_COLS, man)
    _write_csv(out / f"{a.set}.drops.csv", DROP_COLS, drops)
    allrows = [{k: v for k, v in r.items() if k != "y"} for r in rows]
    with open(out / f"{a.set}.post.jsonl", "w", encoding="utf-8") as f:
        for r in allrows:
            f.write(json.dumps({k: r[k] for k in ("idx", "kind", "target", "asr_text", "asr_full", "asr_ok",
                                                  "asr_strict_ok", "asr_match", "text",
                                                  "align_score", "duration_s", "speaker_id")}, ensure_ascii=False)
                    + "\n")
    os.chmod(out / f"{a.set}.post.jsonl", 0o600)
    print(f"{a.engine}/{a.set}: rendered {len(rows)}, kept {len(man)}, drops "
          f"{dict(collections.Counter(d['reason'] for d in drops))}")


def _write_csv(path, cols, rows):
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=cols, extrasaction="ignore")
        w.writeheader()
        w.writerows(rows)
    os.chmod(path, 0o600)


# ---------------------------------------------------------------- v6.5 score and report

def cmd_score(a):
    import onnx
    import onnxruntime as ort
    sys.path.insert(0, str(HERE))
    import fast_eval
    out = GEN / a.engine
    rows = [r for r in csv.DictReader(open(out / f"{a.set}.manifest.csv", encoding="utf-8")) if r["kind"] == "pos"]
    if not rows:
        print(f"{a.engine}/{a.set}: no kept pos clips to score")
        return
    sub = out / f"{a.set}.pos.manifest.csv"
    _write_csv(sub, list(rows[0].keys()), rows)
    npz = out / f"{a.set}.pos.v65emb.npz"
    ns = argparse.Namespace(stream_onnx=",".join(str(p) for p in STREAM_ONNX), tflite_models=None, bg_dir=None,
                            seed=1, snr_db=10.0, clips=str(out / a.set), manifest=str(sub), out=str(npz), inputs=[])
    fast_eval.cmd_embed(ns)
    z = np.load(npz)
    m = onnx.load(str(SCORE_MODEL))
    m.graph.input[0].type.tensor_type.shape.dim[0].dim_param = "N"
    m.graph.output[0].type.tensor_type.shape.dim[0].dim_param = "N"
    sess = ort.InferenceSession(m.SerializeToString(), providers=["CPUExecutionProvider"])
    mx = np.array([p.max() if len(p) else 0.0 for p in fast_eval.score_model(sess, z["data"], fast_eval.windows(z))])
    res = {"engine": a.engine, "set": a.set, "n_pos": len(mx), "v65_mean": round(float(mx.mean()), 4),
           "v65_median": round(float(np.median(mx)), 4), "v65_ge_0.5": round(float(np.mean(mx >= 0.5)), 3)}
    (out / f"{a.set}.v65.json").write_text(json.dumps(res, indent=1))
    print(json.dumps(res))


def summarise(engine, set_name, gen=None):
    gen = Path(gen or GEN)
    out = gen / engine
    stats = json.loads((out / f"{set_name}.raw" / "render_stats.json").read_text())
    post_rows = [json.loads(ln) for ln in open(out / f"{set_name}.post.jsonl", encoding="utf-8")]
    renders = [json.loads(ln) for ln in open(out / f"{set_name}.raw" / "render.jsonl", encoding="utf-8")]
    man = list(csv.DictReader(open(out / f"{set_name}.manifest.csv", encoding="utf-8")))
    res = {"engine": engine, "rendered": stats["rendered"], "items": len(renders),
           "clips_per_hour": stats["clips_per_hour"], "gpu_alloc_gb": stats["gpu_max_alloc_gb"],
           "kept": len(man)}
    for kind in ("pos", "ctx_pos", "near"):
        rs = [r for r in post_rows if r["kind"] == kind]
        res[f"asr_{kind}"] = round(np.mean([r["asr_ok"] for r in rs]), 3) if rs else None
        res[f"n_{kind}"] = len(rs)
    pos_like = [r for r in post_rows if r["kind"] in ("pos", "ctx_pos")]
    res["kiwi"] = sum(kiwi_misread(asr_ref(r)) for r in pos_like)
    res["kiwi_share_pos_like"] = round(res["kiwi"] / max(1, len(pos_like)), 3)
    res["asr_strict"] = round(np.mean([r["asr_strict_ok"] for r in post_rows]), 3) if post_rows else None
    res["asr_lenient_kiwi"] = round(np.mean([lenient_kiwi_ok(r) for r in post_rows]), 3) if post_rows else None
    cut = [r for r in post_rows if r["kind"] == "pos"]
    res["asr_pos_cut_clip"] = round(np.mean([asr_check("pos", r["target"], r["asr_text"])[0] for r in cut]), 3) \
        if cut else None
    res["asr_all"] = round(np.mean([r["asr_ok"] for r in post_rows]), 3) if post_rows else None
    # failed renders and failed alignments count as ASR failures in the pass rate over planned items
    res["asr_all_planned"] = round(sum(r["asr_ok"] for r in post_rows) / max(1, len(renders)), 3)
    for kind in ("pos", "ctx_pos", "near"):
        d = [r["duration_s"] for r in post_rows if r["kind"] == kind]
        if d:
            res[f"dur_{kind}"] = [round(float(np.percentile(d, q)), 2) for q in (1, 50, 99)]
    kept_ph = res["clips_per_hour"] * len(man) / max(1, stats["rendered"]) if stats["clips_per_hour"] else None
    res["kept_per_hour"] = round(kept_ph, 1) if kept_ph else None
    v = out / f"{set_name}.v65.json"
    if v.exists():
        vj = json.loads(v.read_text())
        res.update({k: x for k, x in vj.items() if k.startswith("v65")})
        res["v65_n"] = vj.get("n_pos")  # kept pos clips scored (not the per-kind n_pos above)
    res["keep"] = bool(res["asr_all_planned"] >= 0.70 and (res["clips_per_hour"] or 0) >= 1500)
    return res


# ---------------------------------------------------------------- voice diversity (speaker-verification embeddings)

def _unit(e):
    e = np.asarray(e, np.float64)
    return e / np.linalg.norm(e, axis=-1, keepdims=True)


def mean_pairwise_cos_dist(emb):
    """Mean cosine distance over all unordered pairs of rows."""
    u = _unit(emb)
    n = len(u)
    if n < 2:
        return None
    s = u @ u.T
    return float(1.0 - (s.sum() - np.trace(s)) / (n * (n - 1)))


def centroids(emb, labels):
    by = collections.defaultdict(list)
    for e, lab in zip(_unit(emb), labels):
        by[lab].append(e)
    return {k: _unit(np.mean(v, 0)) for k, v in by.items()}


def cos_dist(a, b):
    return float(1.0 - np.dot(_unit(a), _unit(b)))


def nearest(vec, cents, exclude=()):
    best = min(((cos_dist(vec, c), k) for k, c in cents.items() if k not in exclude), default=(None, None))
    return best[1], best[0]


def loo_same_speaker(emb_by_spk):
    """Distance of each recording to the centroid of its speaker's other recordings (speakers with >= 2)."""
    out = []
    for es in emb_by_spk.values():
        es = _unit(np.asarray(es))
        for k in range(len(es)):
            if len(es) > 1:
                out.append(cos_dist(es[k], np.mean(np.delete(es, k, 0), 0)))
    return out


def _pct(x, qs=(10, 50, 90)):
    return [round(float(np.percentile(x, q)), 3) for q in qs] if len(x) else None


def cmd_diversity(a):
    """Speaker-verification embeddings (speechbrain ECAPA, VoxCeleb) of the whole renders of each set's kept clips,
    in memory only; prints and writes numbers only."""
    import soundfile as sf
    import torch
    from huggingface_hub import snapshot_download
    from speechbrain.pretrained import EncoderClassifier
    src = snapshot_download("speechbrain/spkrec-ecapa-voxceleb", local_files_only=True)
    # overrides: the yaml's pretrained_path is the hub id, which would call hf_hub_download (speechbrain 0.5.16
    # passes use_auth_token, removed from huggingface_hub); point it at the local snapshot instead
    sv = EncoderClassifier.from_hparams(source=src, savedir=str(_private_dir(GEN / "_ecapa")),
                                        overrides={"pretrained_path": src}, run_opts={"device": "cuda"})

    def embed(x):
        with torch.inference_mode():
            return sv.encode_batch(torch.from_numpy(x)[None].to("cuda")).reshape(-1).cpu().numpy()

    def load16(p):
        x, sr = sf.read(p, dtype="float32")
        return resample_to_16k(x.reshape(-1) if x.ndim == 1 else x.mean(1), sr)

    spk = {s["speaker_id"]: s for s in csv.DictReader(open(REFS / "speakers.csv", encoding="utf-8"))}
    by_spk = collections.defaultdict(list)
    for r in csv.DictReader(open(REFS / "refs.csv", encoding="utf-8")):
        if spk.get(r["speaker_id"], {}).get("split") == "train":
            by_spk[r["speaker_id"]].append(embed(load16(REFS / r["file"])))
    train_c = {k: _unit(np.mean(_unit(np.asarray(v)), 0)) for k, v in by_spk.items()}
    ref_all = np.concatenate([np.asarray(v) for v in by_spk.values()])
    t_real = float(np.median(loo_same_speaker(by_spk)))
    nn_real = [nearest(c, train_c, exclude=(k,))[1] for k, c in train_c.items()]
    blends = {b["id"]: b for b in csv.DictReader(open(REFS / "blends.csv", encoding="utf-8"))} \
        if (REFS / "blends.csv").exists() else {}
    res = {"embedding": "speechbrain/spkrec-ecapa-voxceleb (192-d), whole render of each kept clip, 16 kHz",
           "real_train_refs": {"speakers": len(train_c), "refs": len(ref_all),
                               "mean_pairwise_refs": round(mean_pairwise_cos_dist(ref_all), 3),
                               "mean_pairwise_speakers": round(mean_pairwise_cos_dist(np.array(list(
                                   train_c.values()))), 3),
                               "same_speaker_loo_p10_50_90": _pct(loo_same_speaker(by_spk)),
                               "nearest_other_speaker_p10_50_90": _pct(nn_real)},
           "t_real_same_speaker": round(t_real, 3), "sets": {}}
    per_set = {}
    for es in a.sets.split(","):
        eng, set_name = es.split("/")
        d = GEN / eng
        man = list(csv.DictReader(open(d / f"{set_name}.manifest.csv", encoding="utf-8")))
        E = np.array([embed(load16(d / f"{set_name}.raw" / f"{int(r['idx'])}.wav")) for r in man])
        per_set[es] = (man, E)
    # clone-to-source distance of corpus clones: what a copy of a train speaker looks like through this engine
    t_clone = None
    if a.clone_ref in per_set:
        man, E = per_set[a.clone_ref]
        vc = centroids(E, [r["voice"] for r in man])
        t_clone = float(np.median([cos_dist(c, train_c[v]) for v, c in vc.items() if v in train_c]))
    res["t_clone_to_source"] = round(t_clone, 3) if t_clone is not None else None
    for es, (man, E) in per_set.items():
        voices = [r["voice"] for r in man]
        vc = centroids(E, voices)
        uE = _unit(E)
        within = [cos_dist(e, vc[v]) for e, v in zip(uE, voices) if voices.count(v) > 1]
        nn = {v: nearest(c, train_c) for v, c in vc.items()}
        dists = np.array([x[1] for x in nn.values()])
        r = {"clips": len(man), "voices": len(vc), "mean_pairwise_clips": round(mean_pairwise_cos_dist(E), 3),
             "mean_pairwise_voices": round(mean_pairwise_cos_dist(np.array(list(vc.values()))), 3)
             if len(vc) > 1 else None,
             "within_voice_p50": round(float(np.median(within)), 3) if within else None,
             "nearest_train_p10_50_90": _pct(dists),
             "near_copy_share_t_real": round(float(np.mean(dists < t_real)), 3)}
        if t_clone is not None:
            r["near_copy_share_t_clone"] = round(float(np.mean(dists < t_clone)), 3)
        own = [v for v in vc if v in train_c]
        if own:
            r["nearest_is_own_source"] = round(float(np.mean([nn[v][0] == v for v in own])), 3)
            r["dist_to_own_source_p50"] = round(float(np.median([cos_dist(vc[v], train_c[v]) for v in own])), 3)
        bl = [v for v in vc if v in blends]
        if bl:
            r["nearest_is_a_parent"] = round(float(np.mean([nn[v][0] in (blends[v]["speaker_a"],
                                                                         blends[v]["speaker_b"]) for v in bl])), 3)
        res["sets"][es] = r
    (GEN / a.out).write_text(json.dumps(res, indent=1))
    print(json.dumps(res, indent=1))


def cmd_report(a):
    for e in a.engines.split(","):
        try:
            print(json.dumps(summarise(e, a.set), ensure_ascii=False))
        except FileNotFoundError as ex:
            print(e, "missing", ex)


def main():
    ap = argparse.ArgumentParser()
    sp = ap.add_subparsers(dest="cmd", required=True)
    p = sp.add_parser("commands")
    p.add_argument("--intents", default=str(INTENTS))
    p.add_argument("--out", default=str(COMMANDS))
    p.add_argument("--n", type=int, default=900)
    p.add_argument("--per-template", type=int, default=8)
    p.add_argument("--seed", type=int, default=7)
    p = sp.add_parser("plan")
    p.add_argument("--set", required=True)
    p.add_argument("--speakers", type=int, default=0, help="spread this many speakers over corpus x gender")
    p.add_argument("--split", default="train")
    p.add_argument("--per", default="pos:2,ctx_pos:2,near:2", help="clips per speaker per kind")
    p.add_argument("--seed", type=int, default=7)
    p.add_argument("--shares", default="", help="draw --speakers voices over kinds, e.g. corpus:0.5,invented:0.3,"
                                                "blended:0.2 (refs/voices.csv, voice_refs.csv, blends.csv)")
    p.add_argument("--texts-from", default="", help="copy texts and styles per kind from this set's plan")
    p = sp.add_parser("voices")
    p.add_argument("--invented", type=int, default=400)
    p.add_argument("--blended-train", type=int, default=360)
    p.add_argument("--blended-heldout", type=int, default=40)
    p.add_argument("--seed", type=int, default=7)
    p = sp.add_parser("design")
    p.add_argument("--split", default="train", choices=["train", "heldout", "all"])
    p.add_argument("--n", type=int, default=0, help="design this many voices (spread by gender); 0 = all")
    p.add_argument("--tries", type=int, default=3)
    p.add_argument("--min-match", type=float, default=0.85)
    p.add_argument("--seed", type=int, default=7)
    p.add_argument("--whisper", default="mobiuslabsgmbh/faster-whisper-large-v3-turbo")
    p = sp.add_parser("render")
    p.add_argument("--engine", required=True, choices=sorted(ENGINES))
    p.add_argument("--plan", required=True)
    p.add_argument("--raw", required=True)
    p.add_argument("--limit", type=int, default=0)
    p.add_argument("--max-new-tokens", type=int, default=600)
    p = sp.add_parser("gen")
    p.add_argument("--engine", required=True, choices=sorted(ENGINES))
    p.add_argument("--set", required=True)
    p.add_argument("--limit", type=int, default=0)
    p.add_argument("--skip-render", action="store_true")
    p.add_argument("--whisper", default="mobiuslabsgmbh/faster-whisper-large-v3-turbo")
    p.add_argument("--align-floor", type=float, default=0.3, help="mean MMS_FA token probability of the target")
    p.add_argument("--min-match", type=float, default=0.6, help="ASR vs rendered text similarity floor")
    p = sp.add_parser("score")
    p.add_argument("--engine", required=True, choices=sorted(ENGINES))
    p.add_argument("--set", required=True)
    p = sp.add_parser("diversity")
    p.add_argument("--sets", required=True, help="engine/set,... (kept clips of each)")
    p.add_argument("--clone-ref", default="qwen3/bake", help="corpus-voice set giving the clone-to-source distance")
    p.add_argument("--out", default="p1b.diversity.json")
    p = sp.add_parser("report")
    p.add_argument("--set", required=True)
    p.add_argument("--engines", default=",".join(ENGINES))
    a = ap.parse_args()
    {"commands": cmd_commands, "plan": cmd_plan, "render": cmd_render, "gen": cmd_gen, "score": cmd_score,
     "report": cmd_report, "voices": cmd_voices, "design": cmd_design, "diversity": cmd_diversity}[a.cmd](a)


if __name__ == "__main__":
    sys.exit(main())
