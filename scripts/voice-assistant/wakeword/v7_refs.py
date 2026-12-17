#!/usr/bin/env python3
"""Kivi v7: public Spanish reference speakers for zero-shot voice-cloning TTS (v7 plan, section 2 and P0).

Public corpora only (data register rows 34-36). Owner decision 2026-12-15: Spain Spanish only, so the bank uses
VoxPopuli es (accent es-ES at corpus level); OpenSLR 61/71-75 (Latin American) and MLS es (accent unknown) are not
used, though the fetchers for them remain. Never household
audio (K-407). Nothing is played; the tool prints counts only.

  fetch-openslr  ranged reads of the published OpenSLR zip files: only `--per-spk` candidate utterances per speaker
                 (the longest prompts up to `--max-chars`), WAV as published, plus candidates.csv
  fetch-parquet  ranged reads of the Hugging Face parquet files of VoxPopuli es or MLS es: metadata columns first
                 (cached in meta.json), then only the row groups that cover the most speakers (VoxPopuli row groups
                 hold 1000 rows) or each speaker's best row group (MLS, 100 rows); local MLS shards are read from
                 disk. Writes the chosen clips as WAV plus candidates.csv
  bank           GPU faster-whisper (large-v3-turbo) on every candidate: corpus-text match, SNR, 4-10 s cut at word
                 boundaries; keeps 2-3 references per speaker and writes refs/<speaker>/<k>.wav, refs.csv (text for
                 Qwen3 and the ASR text) and speakers.csv with a seeded, stratified 10 % held-out split

    v7_refs.py fetch-openslr --out /datasets/kivi-tts-refs/openslr
    v7_refs.py fetch-parquet --corpus voxpopuli --out /datasets/kivi-tts-refs/voxpopuli [--max-rg 24]
    v7_refs.py fetch-parquet --corpus mls --out /datasets/kivi-tts-refs/mls --local-dir $KH/data/mls_es
    v7_refs.py bank --corpora $KH/v7/corpora --out $KH/v7/refs
"""
import argparse
import collections
import csv
import hashlib
import io
import json
import os
import re
import sys
import unicodedata
import urllib.request
from pathlib import Path

import numpy as np

OPENSLR = {  # number: (country code, accent, genders)
    61: ("ar", "AR", ("female", "male")), 71: ("cl", "CL", ("female", "male")), 72: ("co", "CO", ("female", "male")),
    73: ("pe", "PE", ("female", "male")), 74: ("pr", "PR", ("female",)), 75: ("ve", "VE", ("female", "male"))}
OPENSLR_URL = "https://www.openslr.org/resources/{n}/{name}"
CAND_COLS = ["corpus", "speaker", "utt", "gender", "accent", "accent_source", "text", "path"]
# Owner decision 2026-12-15: Spain Spanish only. VoxPopuli es is the European Parliament's Spanish source speech;
# Spain is the only Spanish-speaking member state, so its speakers are taken as es-ES (corpus-level, not verified per
# speaker). MLS es has no accent field: not used for the bank. OpenSLR 61/71-75 are Latin American: not fetched.
CORPUS_ACCENT = {"voxpopuli": ("es-ES", "corpus: European Parliament Spanish, MEPs of Spain")}
SPEAKER_COLS = ["speaker_id", "corpus", "gender", "gender_source", "accent", "accent_source", "refs", "split",
                "ref_files"]
REF_COLS = ["speaker_id", "k", "file", "sr", "duration_s", "snr_db", "text", "asr_text", "match", "cut", "source_utt"]


def _private_dir(p):
    p = Path(p)
    p.mkdir(parents=True, exist_ok=True)
    os.chmod(p, 0o700)
    return p


# ---------------------------------------------------------------- ranged HTTP reads

class HTTPRangeFile(io.RawIOBase):
    """Seekable read-only file over HTTP range requests, with a read-ahead block (for zipfile)."""

    def __init__(self, url, block=1 << 18):
        self.url, self.block, self.pos = url, block, 0
        req = urllib.request.Request(url, method="HEAD")
        with urllib.request.urlopen(req, timeout=60) as r:
            self.size = int(r.headers["Content-Length"])
        self.buf_start, self.buf = 0, b""
        self.fetched = 0

    def seekable(self):
        return True

    def readable(self):
        return True

    def tell(self):
        return self.pos

    def seek(self, off, whence=0):
        self.pos = {0: off, 1: self.pos + off, 2: self.size + off}[whence]
        return self.pos

    def _get(self, a, b):
        req = urllib.request.Request(self.url, headers={"Range": f"bytes={a}-{b - 1}"})
        with urllib.request.urlopen(req, timeout=120) as r:
            data = r.read()
        self.fetched += len(data)
        return data

    def read(self, n=-1):
        if n is None or n < 0:
            n = self.size - self.pos
        n = min(n, self.size - self.pos)
        if n <= 0:
            return b""
        end = self.pos + n
        if not (self.buf_start <= self.pos and end <= self.buf_start + len(self.buf)):
            want = max(n, self.block)
            self.buf_start, self.buf = self.pos, self._get(self.pos, min(self.size, self.pos + want))
        out = self.buf[self.pos - self.buf_start:end - self.buf_start]
        self.pos = end
        return out

    def readinto(self, b):
        d = self.read(len(b))
        b[:len(d)] = d
        return len(d)


# ---------------------------------------------------------------- candidate choice (pure)

def pick_openslr(rows, per_spk, min_chars=30, max_chars=160):
    """rows: (utt, text). Per speaker (first two '_' fields of the utt id) the longest prompts within the bounds."""
    by = collections.defaultdict(list)
    for utt, text in rows:
        spk = "_".join(utt.split("_")[:2])
        if min_chars <= len(text) <= max_chars:
            by[spk].append((utt, text))
    out = {}
    for spk, its in by.items():
        its.sort(key=lambda t: (-len(t[1]), t[0]))
        out[spk] = its[:per_spk]
    return out


def greedy_rowgroups(counts, cap=3, max_rg=None, min_gain=2):
    """counts: {rg: {speaker: eligible rows}}. Greedily pick row groups maximising the gain in sum over speakers of
    min(cap, rows so far). Stops when the best gain is below min_gain or max_rg groups are chosen."""
    have = collections.Counter()
    chosen = []
    left = set(counts)
    while left and (max_rg is None or len(chosen) < max_rg):
        def gain(k):
            return sum(min(cap, have[s] + c) - min(cap, have[s]) for s, c in counts[k].items())
        best = max(sorted(left), key=gain)
        g = gain(best)
        if g < min_gain:
            break
        chosen.append(best)
        left.discard(best)
        for s, c in counts[best].items():
            have[s] += c
    return chosen, have


# ---------------------------------------------------------------- fetch-openslr

def cmd_fetch_openslr(a):
    import zipfile
    out = _private_dir(a.out)
    idx_dir = _private_dir(out / "index")
    cands = []
    for n, (cc, accent, genders) in OPENSLR.items():
        for g in genders:
            tsv = idx_dir / f"{n}_{g}.tsv"
            if not tsv.exists():
                urllib.request.urlretrieve(OPENSLR_URL.format(n=n, name=f"line_index_{g}.tsv"), tsv)
            rows = [ln.rstrip("\n").split("\t", 1) for ln in open(tsv, encoding="utf-8") if "\t" in ln]
            picks = pick_openslr([(u.strip(), t.strip()) for u, t in rows], a.per_spk)
            zf = HTTPRangeFile(OPENSLR_URL.format(n=n, name=f"es_{cc}_{g}.zip"))
            z = zipfile.ZipFile(zf)
            members = {Path(m).stem: m for m in z.namelist() if m.endswith(".wav")}
            wdir = _private_dir(out / "wav" / f"slr{n}")
            got = 0
            for spk, its in sorted(picks.items()):
                for utt, text in its:
                    dst = wdir / f"{utt}.wav"
                    if not dst.exists():
                        if utt not in members:
                            continue
                        dst.write_bytes(z.read(members[utt]))
                        got += 1
                    cands.append({"corpus": f"slr{n}", "speaker": f"slr{n}_{spk}", "utt": utt, "gender": g,
                                  "accent": accent, "text": text, "path": str(dst.relative_to(out))})
            print(f"slr{n} {g}: {len(picks)} speakers, {got} new files, {zf.fetched / 1e6:.0f} MB read", flush=True)
    _write_csv(out / "candidates.csv", CAND_COLS, cands)
    print(f"openslr: {len({c['speaker'] for c in cands})} speakers, {len(cands)} candidates")


# ---------------------------------------------------------------- fetch-parquet (VoxPopuli es, MLS es)

PARQUET = {
    "voxpopuli": {"glob": ["datasets/facebook/voxpopuli@~parquet/es/{s}/*.parquet"], "splits": ["train", "validation", "test"],
                  "cols": ["audio_id", "raw_text", "normalized_text", "gender", "speaker_id"], "id": "audio_id"},
    "mls": {"glob": ["datasets/facebook/multilingual_librispeech/spanish/{s}-*.parquet"], "splits": ["train", "dev", "test"],
            "cols": ["id", "transcript", "audio_duration", "speaker_id"], "id": "id"},
}


def _scan_meta(fs, corpus, local_dir):
    import pyarrow.parquet as pq
    spec = PARQUET[corpus]
    rows = []
    for s in spec["splits"]:
        for p in sorted(fs.glob(spec["glob"][0].format(s=s))):
            f = pq.ParquetFile(_open(fs, p, local_dir))
            for rg in range(f.metadata.num_row_groups):
                for i, r in enumerate(f.read_row_group(rg, columns=spec["cols"]).to_pylist()):
                    r.update(file=p, rg=rg, i=i, split=s)
                    rows.append(r)
            print(f"meta {p}: {len(rows)} rows so far", flush=True)
    return rows


def _open(fs, path, local_dir):
    """Local copy of an MLS shard if one exists (train-00000 -> train-00000.parquet), else the remote file."""
    if local_dir:
        m = re.search(r"(train|dev|test)-(\d{5})-of", path)
        if m:
            loc = Path(local_dir) / f"{m.group(1)}-{m.group(2)}.parquet"
            if loc.exists():
                return open(loc, "rb")
    return fs.open(path, "rb", block_size=8 << 20)


def eligible(corpus, r):
    if corpus == "voxpopuli":
        return 50 <= len(r["normalized_text"] or "") <= 140
    return 4.0 <= float(r["audio_duration"]) <= 16.0


def plan_parquet(corpus, meta, per_spk, max_rg):
    """-> {(file, rg): [row, ...]} of the rows to fetch."""
    counts = collections.defaultdict(collections.Counter)
    by_rg = collections.defaultdict(list)
    for r in meta:
        if eligible(corpus, r):
            counts[(r["file"], r["rg"])][r["speaker_id"]] += 1
            by_rg[(r["file"], r["rg"])].append(r)
    if corpus == "voxpopuli":
        chosen, _ = greedy_rowgroups(counts, cap=per_spk, max_rg=max_rg)
    else:  # MLS: small row groups; each speaker's best one (shortest clips first)
        best = {}
        for k, c in counts.items():
            for s, n in c.items():
                if s not in best or n > counts[best[s]][s]:
                    best[s] = k
        chosen = sorted(set(best.values()))
    plan, taken = {}, collections.Counter()
    for k in chosen:
        rs = by_rg[k]
        if corpus == "mls":
            rs = sorted(rs, key=lambda r: float(r["audio_duration"]))
        for r in rs:
            if taken[r["speaker_id"]] < per_spk:
                plan.setdefault(k, []).append(r)
                taken[r["speaker_id"]] += 1
    return plan


def cmd_fetch_parquet(a):
    import pyarrow.parquet as pq
    import soundfile as sf
    from huggingface_hub import HfFileSystem
    fs = HfFileSystem()
    out = _private_dir(a.out)
    spec = PARQUET[a.corpus]
    mpath = out / "meta.json"
    if a.meta and not mpath.exists():
        mpath.write_text(Path(a.meta).read_text(encoding="utf-8"), encoding="utf-8")
    if mpath.exists():
        meta = json.load(open(mpath, encoding="utf-8"))
    else:
        meta = _scan_meta(fs, a.corpus, a.local_dir)
        json.dump(meta, open(mpath, "w", encoding="utf-8"), ensure_ascii=False)
    os.chmod(mpath, 0o600)
    gender = {}
    for r in meta:
        if r.get("gender"):
            gender[r["speaker_id"]] = r["gender"]
    plan = plan_parquet(a.corpus, meta, a.per_spk, a.max_rg)
    print(f"{a.corpus}: {len({r['speaker_id'] for r in meta})} speakers in meta, plan {len(plan)} row groups, "
          f"{len({r['speaker_id'] for rs in plan.values() for r in rs})} speakers", flush=True)
    wdir = _private_dir(out / "wav")
    cands = []
    for n, ((path, rg), rows) in enumerate(sorted(plan.items())):
        todo = [r for r in rows if not (wdir / f"{r[spec['id']]}.wav").exists()]
        if todo:
            f = pq.ParquetFile(_open(fs, path, a.local_dir))
            t = f.read_row_group(rg, columns=[spec["id"], "audio"]).to_pylist()
            for r in todo:
                rec = t[r["i"]]
                assert rec[spec["id"]] == r[spec["id"]]
                x, sr = sf.read(io.BytesIO(rec["audio"]["bytes"]), dtype="float32")
                if x.ndim > 1:
                    x = x.mean(axis=1)
                sf.write(wdir / f"{r[spec['id']]}.wav", x, sr, subtype="PCM_16")
        for r in rows:
            text = (r.get("raw_text") or r.get("normalized_text") or r.get("transcript") or "").strip()
            cands.append({"corpus": a.corpus, "speaker": f"{'vox' if a.corpus == 'voxpopuli' else 'mls'}_{r['speaker_id']}",
                          "utt": r[spec["id"]], "gender": gender.get(r["speaker_id"], ""),
                          "accent": CORPUS_ACCENT.get(a.corpus, ("", ""))[0],
                          "accent_source": CORPUS_ACCENT.get(a.corpus, ("", "unknown"))[1],
                          "text": text, "path": f"wav/{r[spec['id']]}.wav"})
        print(f"{a.corpus}: row group {n + 1}/{len(plan)} done ({len(todo)} new clips)", flush=True)
    _write_csv(out / "candidates.csv", CAND_COLS, cands)
    print(f"{a.corpus}: {len({c['speaker'] for c in cands})} speakers, {len(cands)} candidates")


# ---------------------------------------------------------------- bank (pure helpers first)

def norm_text(s):
    """Lower case, no accents or punctuation, single spaces (for comparing ASR with corpus text)."""
    s = unicodedata.normalize("NFKD", s.lower())
    s = "".join(ch for ch in s if not unicodedata.combining(ch))
    s = re.sub(r"[^a-z0-9ñ ]+", " ", s.replace("ñ", "n"))
    return re.sub(r"\s+", " ", s).strip()


def text_match(a, b):
    import difflib
    a, b = norm_text(a), norm_text(b)
    if not a or not b:
        return 0.0
    return difflib.SequenceMatcher(None, a, b).ratio()


def frame_db(x, rate, win_s=0.02):
    w = int(win_s * rate)
    n = len(x) // w
    if n == 0:
        return np.zeros(0)
    e = np.sqrt(np.mean(x[:n * w].reshape(n, w).astype(np.float64) ** 2, axis=1))
    return 20 * np.log10(e + 1e-7)


def snr_db(x, rate):
    """Speech-to-floor estimate: 95th minus 10th percentile of 20 ms frame levels."""
    d = frame_db(x, rate)
    return float(np.percentile(d, 95) - np.percentile(d, 10)) if len(d) else 0.0


def speech_bounds(x, rate, rel_db=-35.0, margin_s=0.15):
    d = frame_db(x, rate)
    if not len(d):
        return 0, len(x)
    idx = np.nonzero(d > d.max() + rel_db)[0]
    w = int(0.02 * rate)
    a = max(0, idx[0] * w - int(margin_s * rate))
    b = min(len(x), (idx[-1] + 1) * w + int(margin_s * rate))
    return a, b


def choose_window(words, lo=4.0, hi=10.0):
    """words: [(start, end, text)] from ASR. The longest run of whole words, from the first word, ending at most `hi`
    seconds after its start (and at least `lo`). -> (i0, i1) inclusive-exclusive, or None."""
    if not words:
        return None
    best = None
    for i0 in range(len(words)):
        t0 = words[i0][0]
        i1 = i0
        while i1 < len(words) and words[i1][1] - t0 <= hi:
            i1 += 1
        if i1 > i0 and words[i1 - 1][1] - t0 >= lo:
            if best is None or (i1 - i0) > (best[1] - best[0]):
                best = (i0, i1)
        if best is not None and i0 >= 2:
            break  # prefer windows near the start (keeps the corpus-text check meaningful)
    return best


def split_of(speaker_id, seed):
    return int(hashlib.sha256(f"v7-split-{seed}-{speaker_id}".encode()).hexdigest()[:12], 16)


def assign_split(speakers, frac=0.10, seed=7):
    """speakers: [{'speaker_id', 'corpus', 'gender'}]. Within each (corpus, gender) stratum, the round(frac * n)
    speakers with the lowest seeded hash (at least one when n >= 5) are held out. -> {speaker_id: split}."""
    strata = collections.defaultdict(list)
    for s in speakers:
        strata[(s["corpus"], s["gender"])].append(s["speaker_id"])
    out = {}
    for key, ids in strata.items():
        ids = sorted(ids, key=lambda i: (split_of(i, seed), i))
        k = int(np.floor(frac * len(ids) + 0.5))
        if len(ids) >= 5:
            k = max(k, 1)
        for j, i in enumerate(ids):
            out[i] = "heldout" if j < k else "train"
    return out


def estimate_gender(x, rate):
    """Median F0 (pyin) below 165 Hz -> male, else female. Only for corpora without a gender field (MLS)."""
    import librosa
    y = librosa.resample(x.astype(np.float32), orig_sr=rate, target_sr=16000) if rate != 16000 else x
    f0, vf, _ = librosa.pyin(y[:16000 * 8], fmin=60, fmax=400, sr=16000, frame_length=1024)
    f0 = f0[vf] if vf is not None else f0
    f0 = f0[~np.isnan(f0)]
    if len(f0) < 20:
        return ""
    return "male" if float(np.median(f0)) < 165 else "female"


def cmd_bank(a):
    import soundfile as sf
    import torch  # noqa: F401  (CUDA libraries for ctranslate2)
    from faster_whisper import WhisperModel
    out = _private_dir(a.out)
    cands = []
    for c in sorted(Path(a.corpora).iterdir()):
        cf = c / "candidates.csv"
        if cf.exists():
            for r in csv.DictReader(open(cf, encoding="utf-8")):
                r["abs"] = str(c / r["path"])
                if a.require_accent and r.get("accent") != a.require_accent:
                    continue
                cands.append(r)
    by = collections.defaultdict(list)
    for r in cands:
        by[r["speaker"]].append(r)
    print(f"bank: {len(by)} speakers, {len(cands)} candidates", flush=True)
    model = WhisperModel(a.whisper, device="cuda", compute_type="float16")
    refs, speakers = [], []
    for n, (spk, rs) in enumerate(sorted(by.items())):
        good = []
        for r in rs:
            try:
                x, sr = sf.read(r["abs"], dtype="float32")
            except Exception:
                continue
            if x.ndim > 1:
                x = x.mean(axis=1)
            b0, b1 = speech_bounds(x, sr)
            x = x[b0:b1]
            dur = len(x) / sr
            if dur < a.min_s:
                continue
            import librosa
            x16 = librosa.resample(x, orig_sr=sr, target_sr=16000) if sr != 16000 else x
            segs, _ = model.transcribe(x16, language="es", beam_size=1, word_timestamps=True,
                                       condition_on_previous_text=False, vad_filter=False)
            words = [(w.start, w.end, w.word.strip()) for s in segs for w in (s.words or [])]
            asr = " ".join(w[2] for w in words)
            m = text_match(asr, r["text"])
            if m < a.min_match:
                continue
            cut, text = 0, r["text"]
            if dur > a.max_s:
                win = choose_window(words, a.min_s - 0.3, a.max_s - 0.3)
                if win is None:
                    continue
                i0, i1 = win
                t0 = max(0.0, words[i0][0] - 0.12)
                t1 = words[i1 - 1][1] + 0.12
                if i1 < len(words):
                    t1 = min(t1, (words[i1 - 1][1] + words[i1][0]) / 2)
                x = x[int(t0 * sr):int(t1 * sr)]
                text = " ".join(w[2] for w in words[i0:i1])
                asr = text
                cut = 1
                if len(x) / sr < a.min_s:
                    continue
            s = snr_db(x, sr)
            if s < a.min_snr:
                continue
            good.append((s, r, x, sr, text, asr, m, cut))
        good.sort(key=lambda t: -t[0])
        good = good[:a.max_refs]
        if len(good) < a.min_refs:
            continue
        sdir = _private_dir(out / spk)
        files = []
        for k, (s, r, x, sr, text, asr, m, cut) in enumerate(good):
            x = x / (float(np.max(np.abs(x))) or 1.0) * 10 ** (-1 / 20)
            f = sdir / f"{k}.wav"
            sf.write(f, x, sr, subtype="PCM_16")
            os.chmod(f, 0o600)
            files.append(f"{spk}/{k}.wav")
            refs.append({"speaker_id": spk, "k": k, "file": f"{spk}/{k}.wav", "sr": sr,
                         "duration_s": round(len(x) / sr, 2), "snr_db": round(s, 1), "text": text, "asr_text": asr,
                         "match": round(m, 3), "cut": cut, "source_utt": r["utt"]})
        g = rs[0]["gender"]
        gsrc = "corpus" if g else "f0"
        if not g:
            g = estimate_gender(good[0][2], good[0][3])
        speakers.append({"speaker_id": spk, "corpus": rs[0]["corpus"], "gender": g, "gender_source": gsrc,
                         "accent": rs[0]["accent"], "accent_source": rs[0].get("accent_source", ""),
                         "refs": len(files), "ref_files": ";".join(files)})
        if (n + 1) % 25 == 0:
            print(f"bank: {n + 1}/{len(by)} speakers, kept {len(speakers)}", flush=True)
    split = assign_split(speakers, a.heldout, a.seed)
    for s in speakers:
        s["split"] = split[s["speaker_id"]]
    _write_csv(out / "refs.csv", REF_COLS, refs)
    _write_csv(out / "speakers.csv", SPEAKER_COLS, speakers)
    tab = collections.Counter((s["corpus"], s["gender"], s["split"]) for s in speakers)
    for k in sorted(tab):
        print(" ".join(k), tab[k])
    print(f"bank: {len(speakers)} speakers kept of {len(by)}, {len(refs)} references")


def _write_csv(path, cols, rows):
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=cols, extrasaction="ignore")
        w.writeheader()
        w.writerows(rows)
    os.chmod(path, 0o600)


def main():
    ap = argparse.ArgumentParser()
    sp = ap.add_subparsers(dest="cmd", required=True)
    p = sp.add_parser("fetch-openslr")
    p.add_argument("--out", required=True)
    p.add_argument("--per-spk", type=int, default=6)
    p = sp.add_parser("fetch-parquet")
    p.add_argument("--corpus", required=True, choices=sorted(PARQUET))
    p.add_argument("--out", required=True)
    p.add_argument("--per-spk", type=int, default=5)
    p.add_argument("--max-rg", type=int, default=24, help="VoxPopuli: most row groups (about 0.7 GB each) to read")
    p.add_argument("--local-dir", help="local MLS shards (train-00000.parquet ...)")
    p.add_argument("--meta", help="an earlier metadata scan (JSON) to reuse")
    p = sp.add_parser("bank")
    p.add_argument("--corpora", required=True)
    p.add_argument("--out", required=True)
    p.add_argument("--whisper", default="mobiuslabsgmbh/faster-whisper-large-v3-turbo")
    p.add_argument("--min-s", type=float, default=4.0)
    p.add_argument("--max-s", type=float, default=10.0)
    p.add_argument("--min-match", type=float, default=0.85)
    p.add_argument("--min-snr", type=float, default=25.0)
    p.add_argument("--min-refs", type=int, default=2)
    p.add_argument("--max-refs", type=int, default=3)
    p.add_argument("--heldout", type=float, default=0.10)
    p.add_argument("--seed", type=int, default=7)
    p.add_argument("--require-accent", default="es-ES", help="keep only candidates with this accent ('' = all)")
    a = ap.parse_args()
    {"fetch-openslr": cmd_fetch_openslr, "fetch-parquet": cmd_fetch_parquet, "bank": cmd_bank}[a.cmd](a)


if __name__ == "__main__":
    sys.exit(main())
