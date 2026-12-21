"""Fast pure tests of the v7 text planning and clip filters (no TTS, ASR or alignment models, no audio files).

Every module path global is patched to a temporary directory (K-414), so nothing touches the real $KIVI_HOME.
"""
import argparse
import csv
import json
import os
import math
import random
import sys

import numpy as np
import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import v7_gen as g  # noqa: E402
import v7_refs as r  # noqa: E402
import v7_p2 as p2  # noqa: E402
import v7_e1 as e1  # noqa: E402

CFG = g.load_text_config()  # reads the v4 / v6 yaml next to the module (read only)
COMMANDS = ["enciende la luz del salón", "apaga el ventilador", "pon el temporizador de cinco minutos",
            "baja la persiana del dormitorio"]


@pytest.fixture(autouse=True)
def paths(tmp_path, monkeypatch):
    kh = tmp_path / "kh"
    v7 = kh / "v7"
    for name, val in {"KH": kh, "V7": v7, "REFS": v7 / "refs", "TEXTS": v7 / "texts", "GEN": v7 / "gen",
                      "INTENTS": v7 / "texts/src", "COMMANDS": v7 / "texts/commands_es.txt",
                      "SCORE_MODEL": kh / "model.onnx", "STREAM_ONNX": (kh / "mel.onnx", kh / "emb.onnx")}.items():
        monkeypatch.setattr(g, name, val)
    for name in ("KH", "ROOM_INDEX", "ROOM_EXCLUDE", "POS_LIVE", "P3"):
        monkeypatch.setattr(e1, name, kh / "e1" / name.lower())
    monkeypatch.setattr(e1, "REF", ("v65", kh / "e1/ref.onnx", 0.9895))
    monkeypatch.setattr(e1, "HELDOUT", {"heldout_pos": kh / "e1/hp.npy", "heldout_near": kh / "e1/hn.npy"})
    monkeypatch.setattr(g, "ENGINES", {k: {**v, "python": kh / "py", "ckpt": kh / "ckpt", "code": kh / "code"}
                                       for k, v in g.ENGINES.items()})
    return kh


def speakers(n=6):
    return [{"speaker_id": f"vox_{i}", "corpus": "voxpopuli", "gender": "male" if i % 2 else "female",
             "refs": [(f"vox_{i}/0.wav", "texto de referencia"), (f"vox_{i}/1.wav", "otro texto")]}
            for i in range(n)]


def test_plan_deterministic_and_seeded():
    spk = speakers()
    a = g.plan_item(CFG, COMMANDS, spk, "bake", "pos", 3, 7)
    assert a == g.plan_item(CFG, COMMANDS, spk, "bake", "pos", 3, 7)
    assert a != g.plan_item(CFG, COMMANDS, spk, "bake", "pos", 3, 8)
    assert a["seed"] != g.plan_item(CFG, COMMANDS, spk, "bake", "pos", 4, 7)["seed"]


@pytest.mark.parametrize("kind", ["pos", "near", "ctx_pos", "ctx_neg"])
def test_target_is_inside_the_rendered_text(kind):
    spk = speakers()
    for i in range(300):
        it = g.plan_item(CFG, COMMANDS, spk, "s", kind, i, 7)
        words = g.norm(it["text"]).split()
        if it["target"]:
            assert g.target_word_range(words, g.norm(it["target"]).split()) is not None
        if it["command"]:
            assert words[-len(g.norm(it["command"]).split()):] == g.norm(it["command"]).split()
        for k in ("exaggeration", "cfg", "temperature"):
            lo, hi = g.STYLE["chatterbox"][k]
            assert lo <= it["style"]["chatterbox"][k] <= hi


def test_pos_texts_and_prefixes():
    spk = speakers()
    pos = [g.plan_item(CFG, COMMANDS, spk, "s", "pos", i, 7) for i in range(400)]
    assert {it["variant"] for it in pos} == set(g.POS_VARIANTS)
    for it in pos:  # the carrier tail never adds a second wake word or a kivi spelling
        w = g.norm(it["text"]).split()
        assert sum(x in g.KIVI_SPELLINGS for x in w) == 1
        assert sum(x in g.WAKE_WORDS for x in w) == 1
    ctx = [g.plan_item(CFG, COMMANDS, spk, "s", "ctx_pos", i, 7) for i in range(400)]
    share = np.mean([it["has_prefix"] for it in ctx])
    assert 0.4 < share < 0.6
    for it in ctx:
        assert not {"oye", "oiga", "kivi"} & set(g.norm(it["prefix"]).split())
        assert it["has_command"] == 1 and it["command"] in COMMANDS


def test_per_speaker_spread_in_plan(paths):
    refs = paths / "v7/refs"
    refs.mkdir(parents=True)
    with open(refs / "refs.csv", "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["speaker_id", "file", "text"])
        for i in range(10):
            w.writerow([f"vox_{i}", f"vox_{i}/0.wav", "hola"])
    with open(refs / "speakers.csv", "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["speaker_id", "corpus", "gender", "split"])
        for i in range(10):
            w.writerow([f"vox_{i}", "voxpopuli", "male" if i % 2 else "female", "heldout" if i == 0 else "train"])
    (paths / "v7/texts").mkdir(parents=True)
    (paths / "v7/texts/commands_es.txt").write_text("# c\n" + "\n".join(COMMANDS) + "\n")
    g.cmd_plan(argparse.Namespace(set="bake", speakers=4, split="train", per="pos:2,ctx_pos:2,near:2", seed=7))
    items = [json.loads(ln) for ln in open(paths / "v7/gen/bake.plan.jsonl")]
    assert len(items) == 4 * 6
    assert [it["idx"] for it in items] == list(range(24))
    by = {}
    for it in items:
        by.setdefault(it["speaker_id"], []).append(it["kind"])
    assert len(by) == 4 and "vox_0" not in by  # held-out speaker never planned for train
    assert all(sorted(v) == ["ctx_pos"] * 2 + ["near"] * 2 + ["pos"] * 2 for v in by.values())
    genders = {it["speaker_id"]: int(it["speaker_id"][-1]) % 2 for it in items}
    assert sorted(genders.values()) == [0, 0, 1, 1]


def test_asr_check_positives():
    ok = lambda t: g.asr_check("pos", "oye Kivi", t)  # noqa: E731
    assert ok("¡Oye, Kivi!") == (True, "")
    assert ok("oye quivi") == (True, "")
    assert ok("Oiga, Kiví.") == (False, "asr_no_oye")  # "oiga" is not the wake word (owner 2026-12-21)
    assert ok("Oye, kiwi.") == (False, "asr_kiwi")
    assert ok("Oye.") == (False, "asr_no_kivi")
    assert ok("Kivi") == (False, "asr_no_oye")
    assert g.asr_check("ctx_pos", "oye Kivi", "Vale, oye Kivi, enciende la luz.")[0]


def test_asr_check_near():
    assert g.asr_check("near", "oye kili", "Oye, Kili.") == (True, "")
    assert g.asr_check("near", "oye kili", "Oye, Kivi.") == (False, "asr_kivi")
    assert g.asr_check("near", "hoy vi", "Hoy vi.") == (True, "")
    assert g.asr_check("near", "oye Fifi", "Oye, Fifí.") == (True, "")
    assert g.asr_check("near", "oye pipi", "Buenas tardes.") == (False, "asr_no_confuser")
    # confusers that contain the word: wanted, but never right after oye / oiga
    assert g.asr_check("near", "y Kivi", "Y Kivi.") == (True, "")
    assert g.asr_check("near", "ve Kivi", "Oye, Kivi.") == (False, "asr_oye_kivi")
    assert g.asr_check("near", "Kivi", "Kiwi.") == (False, "asr_no_confuser")


def test_kiwi_and_norm():
    assert g.kiwi_misread("Oye, Kiwi")
    assert not g.kiwi_misread("Oye, Kivi")
    assert g.norm("¡Oye, Kiví! ¿Qué tal?") == "oye kivi que tal"
    assert g.norm("Año") == "ano"


def test_spain_only_filter():
    assert g.spain_ok("enciende la luz del salón")
    assert g.spain_ok("pon la calefacción a veintidós grados")
    assert g.spain_ok("qué tiempo hace hoy")
    for bad in ("prende la luz", "apagá la luz", "encendé el foco", "subí la persiana", "la luz de la recámara",
                "enciende la ampolleta", "si podés apagar"):
        assert not g.spain_ok(bad), bad


def test_numbers():
    assert g.num_es(0) == "cero"
    assert g.num_es(22) == "veintidós"
    assert g.num_es(45) == "cuarenta y cinco"
    assert g.num_es(100) == "cien"
    assert g.num_es(150) == "ciento cincuenta"
    assert g.num_es(2700) == "dos mil setecientos"


def test_template_expansion():
    rng = random.Random(1)
    ex = g.Expander({"enciende": "(enciende|activa)", "area": "[[en|de] [el|la]|del] {area}"},
                    {"color": {"values": ["rojo", {"in": "azul", "out": "blue"}]},
                     "nivel": {"range": {"from": 1, "to": 3}}}, rng)
    seen = set()
    for _ in range(200):
        s = g.clean_command(ex.sample(ex.tree("<enciende> la luz <area> en {color} al {nivel}")))
        seen.add(s)
        assert s.split()[0] in ("enciende", "activa")
        assert any(c in s for c in ("rojo", "azul"))
        assert s.split()[-1] in ("uno", "dos", "tres")
    assert len(seen) > 20
    # a bracket attached to a word is a required ending, not an optional group
    ex2 = g.Expander({}, {}, random.Random(2))
    outs = {ex2.sample(ex2.tree("apunt[a|e|ar]")) for _ in range(50)}
    assert outs == {"apunta", "apunte", "apuntar"}
    perm = {ex2.sample(ex2.tree("(uno; dos)")) for _ in range(50)}
    assert perm == {"uno dos", "dos uno"}


def test_command_ok_and_agreement():
    assert g.command_ok("enciende las luces del salón")
    assert g.command_ok("pon un temporizador de cinco minutos")
    assert not g.command_ok("mi el temporizador")
    assert not g.command_ok("qué de la cerraduras están abiertas")
    assert not g.command_ok("sigue el cuenta atrás quince minuto")
    assert not g.command_ok("añade una minutos")
    assert not g.command_ok("pon 50 % el brillo")
    assert not g.command_ok("luz")


def test_balance_commands():
    by = {"A": ["a1", "a2", "a3", "a1"], "B": ["b1"], "C": ["c1", "c2"]}
    out = g.balance_commands(by, 4)
    assert len(out) == 4 and len(set(out)) == 4
    assert {x[0] for x in out} == {"a", "b", "c"}
    assert g.balance_commands(by, 99) and len(g.balance_commands(by, 99)) == 6


def test_cut_point_and_ranges():
    assert g.cut_point(1.0, None) == pytest.approx(1.12)
    assert g.cut_point(1.0, 1.04) == pytest.approx(1.02)
    assert g.cut_point(1.0, 2.0) == pytest.approx(1.12)
    assert g.target_word_range("vale oye kivi enciende".split(), ["oye", "kivi"]) == (1, 3)
    assert g.target_word_range("oye kili".split(), ["oye", "kivi"]) is None


def test_duration_filter():
    rows = [{"kind": "pos", "target": "oye Kivi", "duration_s": 0.6 + 0.001 * i} for i in range(100)]
    rows[5]["duration_s"] = 3.0
    rows[7]["duration_s"] = 0.05
    rows += [{"kind": "near", "target": "hoy vi", "duration_s": 9.0}]  # too few clips of this text: kept
    bad = g.duration_filter(rows)
    assert 5 in bad and 7 in bad
    assert 100 not in bad
    assert len(bad) <= 4


def test_level_check():
    t = np.linspace(0, 1, 16000, dtype=np.float32)
    x = 0.5 * np.sin(2 * np.pi * 220 * t)
    assert g.level_check(x)[0]
    assert g.level_check(x * 0.01)[1] == "level_quiet"
    y = x.copy()
    y[:10] = 1.0
    assert g.level_check(y)[1] == "level_clipped"


def test_spread_speakers_strata():
    spk = [{"speaker_id": f"s{i}", "corpus": "voxpopuli", "gender": "male" if i < 30 else "female", "refs": []}
           for i in range(40)]
    out = g.spread_speakers(spk, 20)
    assert len(out) == 20 and len({s["speaker_id"] for s in out}) == 20
    assert sum(s["gender"] == "female" for s in out) == 10
    assert out == g.spread_speakers(spk, 20)


def test_refs_split_is_stratified_and_seeded():
    spk = [{"speaker_id": f"vox_{i}", "corpus": "voxpopuli", "gender": "male" if i < 110 else "female"}
           for i in range(170)]
    a = r.assign_split(spk, 0.10, 7)
    assert a == r.assign_split(list(reversed(spk)), 0.10, 7)
    held = [s for s in spk if a[s["speaker_id"]] == "heldout"]
    assert sum(s["gender"] == "male" for s in held) == 11
    assert sum(s["gender"] == "female" for s in held) == 6
    assert a != r.assign_split(spk, 0.10, 8)


def test_refs_window_and_match():
    words = [(i * 0.5, i * 0.5 + 0.4, f"w{i}") for i in range(40)]
    i0, i1 = r.choose_window(words, 4.0, 10.0)
    assert words[i1 - 1][1] - words[i0][0] <= 10.0 and words[i1 - 1][1] - words[i0][0] >= 4.0
    assert r.text_match("Señorías, buenos días.", "senorias buenos dias") > 0.95
    assert r.text_match("hola", "adiós a todos") < 0.5


def test_module_paths_are_patched(paths):
    assert str(g.GEN).startswith(str(paths)) and str(g.REFS).startswith(str(paths))
    assert all(str(e["python"]).startswith(str(paths)) for e in g.ENGINES.values())


def test_asr_reference_and_diagnostics():
    pos = {"kind": "pos", "target": "oye Kivi", "asr_text": "Oye, kibir.", "asr_full": "Oye, Kiwi, escucha.",
           "asr_ok": 0}
    assert g.asr_ref(pos) == pos["asr_full"]
    assert g.lenient_kiwi_ok(pos)
    ctx = {"kind": "ctx_pos", "target": "oye Kivi", "asr_text": "Oye Kivi, apaga la luz.", "asr_full": "", "asr_ok": 1}
    assert g.asr_ref(ctx) == ctx["asr_text"]
    assert g.text_similarity("Oye, Kivi, apaga la luz.", "oye Kivi, apaga la luz.") == 1.0
    assert g.text_similarity("He contribuido mucho, oye, vivi, escucha.", "oye Vivi, escucha.") < 0.7


# ---------------------------------------------------------------- P1b: invented and blended voices

def write_bank(paths, n_f=8, n_m=8, held=(0, 1, 8, 9, 10)):
    """A tiny refs dir: speakers.csv / refs.csv like v7_refs.py writes them (no audio)."""
    refs = paths / "v7/refs"
    refs.mkdir(parents=True, exist_ok=True)
    with open(refs / "speakers.csv", "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["speaker_id", "corpus", "gender", "gender_source", "accent", "accent_source", "refs", "split",
                    "ref_files"])
        for i in range(n_f + n_m):
            w.writerow([f"vox_{i}", "voxpopuli", "female" if i < n_f else "male", "corpus", "es-ES", "corpus", 2,
                        "heldout" if i in held else "train", ""])
    with open(refs / "refs.csv", "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["speaker_id", "file", "text"])
        for i in range(n_f + n_m):
            w.writerow([f"vox_{i}", f"vox_{i}/0.wav", "hola"])
    (paths / "v7/texts").mkdir(parents=True, exist_ok=True)
    (paths / "v7/texts/commands_es.txt").write_text("# c\n" + "\n".join(COMMANDS) + "\n")
    return refs


def test_invented_descriptions_balanced_and_seeded():
    vs = [g.invent_voice(i, 7) for i in range(400)]
    assert vs[3] == g.invent_voice(3, 7) and vs[3] != g.invent_voice(3, 8)
    assert sum(v["gender"] == "female" for v in vs) == 200
    held = sum(v["split"] == "heldout" for v in vs)
    assert 20 <= held <= 60  # about 10 % by seeded hash
    assert {v["region"] for v in vs} == set(g.REGIONS) and {v["timbre"] for v in vs} == set(g.TIMBRES)
    assert {v["age_band"] for v in vs} == set(g.AGE_BANDS)
    assert {v["pace"] for v in vs} == set(g.PACES) and {v["energy"] for v in vs} == set(g.ENERGIES)
    for v in vs:
        lo, hi = g.AGE_BANDS[v["age_band"]]
        assert lo <= v["age"] <= hi
        assert "Spain" in v["description"] and g.REGIONS[v["region"]] in v["description"]
        assert ("woman" in v["description"]) == (v["gender"] == "female")
    assert len({v["voice_id"] for v in vs}) == 400


def test_design_sentences_have_no_wake_word_or_confuser():
    near = {g.norm(k) for k in CFG["near"]} | {g.norm(k) for k in CFG["confusers"]}
    for s in g.DESIGN_SENTENCES:
        w = g.norm(s).split()
        assert not set(w) & {"oye", "oiga", "kivi", "kiwi"}, s
        assert 14 <= len(w) <= 26, s
        assert not any(f" {c} " in f" {' '.join(w)} " for c in near if len(c.split()) > 1), s


def test_slerp():
    a, b = np.array([3.0, 0, 0]), np.array([0, 1.0, 0])
    assert np.allclose(g.slerp(a, b, 0.0), a) and np.allclose(g.slerp(a, b, 1.0), b)
    m = g.slerp(a, b, 0.5)
    assert np.isclose(np.linalg.norm(m), 2.0)  # norm interpolated linearly
    u = m / np.linalg.norm(m)
    assert np.isclose(u[0], u[1])  # equal angle to both directions
    assert np.allclose(g.slerp(a, 2 * a, 0.5), 1.5 * a)  # parallel vectors


def test_blends_same_gender_split_and_unique(paths):
    refs = write_bank(paths)
    spk = list(csv.DictReader(open(refs / "speakers.csv")))
    gender = {s["speaker_id"]: s["gender"] for s in spk}
    split = {s["speaker_id"]: s["split"] for s in spk}
    tr = g.draw_blends(spk, 20, "train", 7)
    assert len(tr) == 20 and tr == g.draw_blends(spk, 20, "train", 7)
    assert sum(b["gender"] == "female" for b in tr) == 10
    ho = g.draw_blends(spk, 8, "heldout", 7, start=20)
    # held-out: 2 female (1 pair) and 3 male (3 pairs) speakers -> 4 pairs in all, the female shortfall moves over
    assert len(ho) == 4 and sum(b["gender"] == "female" for b in ho) == 1
    seen = set()
    for b in tr + ho:
        assert gender[b["speaker_a"]] == gender[b["speaker_b"]] == b["gender"]
        assert split[b["speaker_a"]] == split[b["speaker_b"]] == b["split"]
        assert b["speaker_a"] != b["speaker_b"] and 0.3 <= b["w"] <= 0.7
        key = frozenset((b["speaker_a"], b["speaker_b"]))
        assert key not in seen
        seen.add(key)
    assert {b["id"] for b in ho} == {f"bld_{k:04d}" for k in range(20, 24)}


def test_voices_table_and_plan_over_kinds(paths):
    import hashlib
    refs = write_bank(paths)
    before = hashlib.sha256((refs / "speakers.csv").read_bytes()).hexdigest()
    g.cmd_voices(argparse.Namespace(invented=40, blended_train=12, blended_heldout=4, seed=7))
    assert hashlib.sha256((refs / "speakers.csv").read_bytes()).hexdigest() == before  # never written
    rows = list(csv.DictReader(open(refs / "voices.csv")))
    assert {r["kind"] for r in rows} == {"corpus", "invented", "blended"}
    assert sum(r["kind"] == "corpus" for r in rows) == 16
    bl = list(csv.DictReader(open(refs / "blends.csv")))
    assert set(bl[0]) == set(g.BLEND_COLS)  # the recipe only: no vector column
    assert all(r["recipe"].startswith("slerp(") for r in rows if r["kind"] == "blended")
    # designed references exist for some invented voices only
    inv = [r for r in rows if r["kind"] == "invented" and r["split"] == "train"]
    with open(refs / "voice_refs.csv", "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=g.VOICE_REF_COLS)
        w.writeheader()
        for r in inv[:10]:
            w.writerow({"voice_id": r["voice_id"], "file": f"invented/{r['voice_id']}/0.wav", "text": "hola"})
    assert len(g.load_voices("train", ("invented",))) == 10
    assert all(v["refs"] == [] and v["blend"] for v in g.load_voices("train", ("blended",)))
    g.cmd_plan(argparse.Namespace(set="bake", speakers=0, split="train", per="pos:2,ctx_pos:2,near:2", seed=7,
                                  shares="", texts_from=""))
    g.cmd_plan(argparse.Namespace(set="mix", speakers=10, split="train", per="pos:2,ctx_pos:2,near:2", seed=7,
                                  shares="corpus:0.5,invented:0.3,blended:0.2", texts_from="bake"))
    items = [json.loads(ln) for ln in open(paths / "v7/gen/mix.plan.jsonl")]
    src = {it["idx"]: it for it in (json.loads(ln) for ln in open(paths / "v7/gen/bake.plan.jsonl"))}
    voices = {}
    for it in items:
        voices[it["speaker_id"]] = it["voice_kind"]
        s = src[it["text_src_idx"]]
        assert s["kind"] == it["kind"] and s["text"] == it["text"] and s["style"] == it["style"]
        if it["voice_kind"] == "blended":
            assert it["ref_file"] == "" and it["blend"]["a"] != it["blend"]["b"]
            assert g.voice_recipe(it).startswith("slerp(")
        elif it["voice_kind"] == "invented":
            assert it["ref_file"].startswith("invented/") and "Spain" in it["description"]
        else:
            assert it["ref_file"].startswith("vox_")
    assert collections_count(voices.values()) == {"corpus": 5, "invented": 3, "blended": 2}
    # held-out voices are never drawn for a train plan
    held = {r["voice_id"] for r in rows if r["split"] == "heldout"}
    assert not held & set(voices)
    with pytest.raises(ValueError):
        g.select_voices({"invented": 1.0}, 11)  # only 10 with a designed reference


def collections_count(xs):
    import collections
    return dict(collections.Counter(xs))


def test_shares():
    assert g.parse_shares("corpus:2,blended:2") == {"corpus": 0.5, "blended": 0.5}
    with pytest.raises(ValueError):
        g.parse_shares("piper:1")
    c = g.share_counts({"corpus": 0.5, "invented": 0.3, "blended": 0.2}, 7)
    assert sum(c.values()) == 7 and c["corpus"] >= 3


def test_diversity_measures():
    e = np.eye(3)
    assert g.mean_pairwise_cos_dist(e) == pytest.approx(1.0)
    assert g.mean_pairwise_cos_dist(np.ones((4, 3))) == pytest.approx(0.0, abs=1e-9)
    c = g.centroids(np.array([[1, 0.0], [1, 0.1], [0, 1.0]]), ["a", "a", "b"])
    assert set(c) == {"a", "b"} and np.isclose(np.linalg.norm(c["a"]), 1.0)
    assert g.nearest(np.array([1, 0.05]), c) == ("a", pytest.approx(g.cos_dist([1, 0.05], c["a"])))
    assert g.nearest(np.array([1, 0.05]), c, exclude=("a",))[0] == "b"
    loo = g.loo_same_speaker({"s": [[1, 0.0], [1, 0.0]], "t": [[0, 1.0]]})
    assert loo == [pytest.approx(0.0), pytest.approx(0.0)]


# ---------------------------------------------------------------- P2 runner bookkeeping (v7_p2)

POOLS = {("corpus", "train"): 150, ("invented", "train"): 363, ("blended", "train"): 360,
         ("corpus", "heldout"): 17, ("invented", "heldout"): 37, ("blended", "heldout"): 40}


def test_p2_cells_targets_and_mix():
    cs = p2.cells()
    assert len({c["name"] for c in cs}) == len(cs) == 24
    for split, tg in p2.TARGETS.items():
        for kind, total in tg.items():
            mine = [c for c in cs if c["split"] == split and c["kind"] == kind]
            assert abs(sum(c["target"] for c in mine) - total) <= 2
    pos = {(c["voice_kind"], c["engine"]): c["target"] for c in cs if c["kind"] == "pos" and c["split"] == "train"}
    assert pos == {("corpus", "cb-eses"): 4000, ("corpus", "qwen3"): 4000, ("blended", "qwen3"): 8000,
                   ("invented", "qwen3"): 4000}
    assert all(c["prior"] is None for c in cs if c["kind"] == "ctx_neg")
    assert all(c["prior"] for c in cs if c["kind"] != "ctx_neg")
    assert not any(c["engine"] == "cb-eses" and c["voice_kind"] != "corpus" for c in cs)


def test_p2_voices_and_per():
    assert p2.voices_and_per(2000, 150) == (150, 14)
    assert p2.voices_and_per(100, 360) == (100, 1)
    assert p2.voices_and_per(425, 17) == (17, 25)


def test_p2_shard_size_and_stops():
    c = {"name": "x", "target": 1000, "prior": 0.5}
    prog = p2.cell_progress(c, [])
    assert prog["estimate"] == 2000 and p2.shard_size(c, prog) == 2000
    shards = [{"cell": "x", "renders": 2000, "kept": 900, "n": 0}]
    prog = p2.cell_progress(c, shards)
    assert p2.shard_size(c, prog) == 245                    # need 100 / 0.45 x 1.1 (measured yield, cap room 1200)
    shards = [{"cell": "x", "renders": 1000, "kept": 450, "n": 0}]
    prog = p2.cell_progress(c, shards)
    assert p2.shard_size(c, prog) == math.ceil(550 / 0.45 * p2.SLACK)
    # cap: 1.6 x estimate renders
    shards = [{"cell": "x", "renders": 3200, "kept": 400, "n": 0}]
    prog = p2.cell_progress(c, shards)
    assert p2.stop_reason(c, prog) == "cap" and p2.shard_size(c, prog) == 0
    # shard never passes the cap room
    shards = [{"cell": "x", "renders": 3000, "kept": 400, "n": 0}]
    assert p2.shard_size(c, p2.cell_progress(c, shards)) == 200
    shards = [{"cell": "x", "renders": 3150, "kept": 400, "n": 0}]
    assert p2.shard_size(c, p2.cell_progress(c, shards)) == p2.MIN_SHARD
    shards = [{"cell": "x", "renders": 2500, "kept": 300, "n": 0}]
    assert p2.shard_size(c, p2.cell_progress(c, shards)) == 700
    # target reached
    prog = p2.cell_progress(c, [{"cell": "x", "renders": 1500, "kept": 1000, "n": 0}])
    assert p2.stop_reason(c, prog) == "target" and p2.shard_size(c, prog) == 0
    # no prior: a full first shard, then the estimate is frozen at the first shard's yield
    c = {"name": "y", "target": 1000, "prior": None}
    assert p2.shard_size(c, p2.cell_progress(c, [])) == 2000
    prog = p2.cell_progress(c, [{"cell": "y", "renders": 2000, "kept": 500, "n": 0},
                                {"cell": "y", "renders": 2000, "kept": 100, "n": 1}])
    assert prog["estimate"] == 4000 and prog["yield_now"] == 0.15
    prog = p2.cell_progress(c, [{"cell": "y", "renders": 2000, "kept": 0, "n": 0}])
    assert p2.stop_reason(c, prog) == "zero_yield"
    # before its first shard a no-prior cell is active (no cap yet), never skipped as "cap"
    prog = p2.cell_progress(c, [])
    assert prog["estimate"] is None and p2.stop_reason(c, prog) == ""


def _fake_shard(spec, renders, kept, extra_kind=0):
    raw = g.GEN / spec["engine"] / f"{spec['set']}.raw"
    raw.mkdir(parents=True, exist_ok=True)
    with open(raw / "render.jsonl", "w") as f:
        for i in list(range(renders)) + [0]:            # a resumed render may log an idx twice
            f.write(json.dumps({"idx": i, "ok": True}) + "\n")
    with open(g.GEN / spec["engine"] / f"{spec['set']}.manifest.csv", "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=["file", "kind", "voice"])
        w.writeheader()
        for i in range(kept):
            w.writerow({"file": f"c_{i}.wav", "kind": spec["kind"], "voice": "v"})
        for i in range(extra_kind):
            w.writerow({"file": f"o_{i}.wav", "kind": "other", "voice": "v"})


def test_p2_next_record_resume_and_manifests(paths, tmp_path):
    st = tmp_path / "state"
    a = p2.next_shard(st, POOLS)
    assert a["cell"] == "pos_corpus_cb-eses" and a["set"] == "p2_pos_corpus_cbeses_s00" and a["items"] == 2100
    assert p2.next_shard(st, POOLS) == a                       # pending until recorded (crash resume)
    _fake_shard(a, 1500, 700, extra_kind=3)
    d = p2.record(st, a["set"])
    assert (d["renders"], d["kept"]) == (1500, 700)
    b = p2.next_shard(st, POOLS)
    assert b["cell"] != a["cell"] and b["seed"] != a["seed"] and b["set"] != a["set"]
    _fake_shard(b, 10, 1)
    p2.record(st, b["set"])
    sets, seeds = {a["set"], b["set"]}, {a["seed"], b["seed"]}
    for _ in range(30):
        s = p2.next_shard(st, POOLS)
        assert s["set"] not in sets and s["seed"] not in seeds
        assert s["speakers"] <= POOLS[(s["voice_kind"], s["split"])]
        sets.add(s["set"])
        seeds.add(s["seed"])
        _fake_shard(s, 10, 1)
        p2.record(st, s["set"])
    txt = p2.status_text(st, "10_p2gen")
    assert "pos_corpus_cb-eses" in txt and " 700 " in txt and ".wav" not in txt
    empty = p2.status_text(tmp_path / "nostate", "10_p2gen")
    assert all(l.split()[6] == "tbd" and len(l.split()) == 7 for l in empty.splitlines() if l.startswith("ctx_neg_"))
    counts = p2.write_manifests(st, tmp_path / "p3")
    assert counts["pos"] == 701 and "pos_heldout" not in counts or counts["pos_heldout"] >= 1
    rows = list(csv.DictReader(open(tmp_path / "p3" / "pos.manifest.csv")))
    assert rows[0]["file"] == "cb-eses/p2_pos_corpus_cbeses_s00/c_0.wav"
    assert all(r["kind"] == "pos" for r in rows)


def test_p2_paths_follow_patched_gen(paths, tmp_path):
    assert str(p2.g.GEN).startswith(str(paths))
    assert p2.count_shard("qwen3", "none", "pos") == (0, 0)


# ---------------------------------------------------------------- E1 metric (v7_e1), pure parts only

def test_e1_paths_are_patched(paths):
    assert all(str(getattr(e1, n)).startswith(str(paths)) for n in ("KH", "ROOM_INDEX", "ROOM_EXCLUDE", "POS_LIVE", "P3"))
    assert str(e1.REF[1]).startswith(str(paths)) and all(str(v).startswith(str(paths)) for v in e1.HELDOUT.values())


def test_e1_events_refractory():
    t = np.arange(10) * 0.5                       # 0, 0.5, ... 4.5 s
    p = np.array([0.1, 0.95, 0.96, 0.2, 0.97, 0.99, 0.1, 0.1, 0.1, 0.98])
    assert e1.events(t, p, 0.9) == [0.5, 2.5, 4.5]
    assert e1.events(t, p, 0.975) == [2.5, 4.5]
    assert e1.events(t, p, 0.999) == []


def test_e1_exclusions_merge():
    m = e1.merge_intervals({"a": [(10, 20), (15, 30), (40, 41)], "b": []})
    assert list(m["a"][0]) == [10, 40] and list(m["a"][1]) == [30, 41]
    assert list(e1.excluded([5, 10, 25, 35, 40.5], "a", m)) == [False, True, True, False, True]
    assert not e1.excluded([10], "b", m).any() and not e1.excluded([10], "zz", m).any()


def test_e1_fires_curve_and_match():
    t = np.arange(100) * 1.0
    p = np.zeros(100)
    p[[5, 30, 60]] = [0.95, 0.99, 0.999]
    pieces = [("a", 1000.0, t, p)]
    m = e1.merge_intervals({"a": [(1029, 1031)]})   # the 0.99 fire falls in an exclusion
    grid = np.array([0.5, 0.9, 0.97, 0.995, 0.9999])
    f = e1.fires_curve(pieces, grid, m)
    assert list(f) == [2, 2, 1, 1, 0]
    assert e1.match_threshold(grid, f, 2.0, 0.0) == 0.9999
    assert e1.match_threshold(grid, f, 2.0, 0.5) == 0.97
    assert e1.match_threshold(grid, f, 2.0, 5.0) == 0.5
    capped = e1.fires_curve(pieces, grid, m, cap=0)
    assert capped[-1] == 0 and capped[-2] == 1 and all(capped[:-2] == 1)   # scan stops past the cap
    assert e1.match_threshold(grid, capped, 2.0, 0.0) == 0.9999


def test_e1_live_recall():
    p = np.concatenate([np.full(4, 0.99), np.zeros(6), np.r_[np.zeros(2), 0.99], np.zeros(3)])
    r, caught, n = e1.live_recall(p, 0.5, v6p3_rows=10, per_call=3)
    assert caught == 1 and n == 2 and r == pytest.approx(100 * 5 / 16)


def test_e1_verdict_rule():
    old = {2: 30.0, 3: 31.0, 4: 29.0}
    core, med, d, _ = e1.verdict({"OLD": old, "NEW": {2: 35.0, 3: 36.0, 4: 30.0}, "MIX": {2: 33, 3: 34, 4: 35}})
    assert core == "NEW" and d["NEW"] == 5.0 and d["MIX"] == 4.0
    core, *_ = e1.verdict({"OLD": old, "NEW": {2: 34.9, 3: 34.9, 4: 34.9}, "MIX": {2: 36, 3: 37, 4: 38}})
    assert core == "MIX"
    core, *_ = e1.verdict({"OLD": old, "NEW": {2: 36.0, 3: 36, 4: 36}, "MIX": {2: 36, 3: 36, 4: 36}})
    assert core == "NEW"                                   # a tie goes to NEW
    core, _, _, why = e1.verdict({"OLD": old, "NEW": {2: 34.0, 3: 34, 4: 34}, "MIX": {2: 20, 3: 20, 4: 20}})
    assert core == "OLD" and "does not change" in why


def test_no_oiga_positive():
    import v7_gen as g
    assert "oiga Kivi" not in g.POS_VARIANTS
    assert g.asr_check("pos", "oye Kivi", "Oiga, Kivi, una cosa.") == (False, "asr_no_oye")
    assert g.asr_check("pos", "oye Kivi", "Oye, Kivi, una cosa.") == (True, "")
