"""Learned workflow: combine the pitch transitions of several tables files.

    python scripts/combine_tables.py config/learned/<name>.json

Each output is a copy of a "base" tables file (its onsets, lengths, position table
and velocities, i.e. its rhythm) whose `transitions` are replaced by a weighted sum
of the transitions of the `transition_sources`. See docs/learned_workflow.md,
section 6g. Config keys:

    transition_sources  [{"tables": path, "weight": w}, ...]   (two or more)
    rescale             "equal_totals": each source is first scaled so that its
                        k = 1 total (its note count) equals the mean of the sources'
                        totals, so a weight of 1 each gives every piece the same say
                        however long it is; the result is the weighted mean.
                        "none": the raw counts are multiplied by the weights and summed
                        (a longer piece counts for more).
    outputs             [{"base": path, "output_path": path}, ...]
    description         free text, copied into each output's header

The sources and every base must share root, scale_semitones and base_pitch, since
transitions are written in scale steps from base_pitch.
"""

import argparse
import datetime
import json
import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

import learner
import learned_generator as lg

RESCALE = ("equal_totals", "none")
SHARED = ("root", "scale_semitones", "base_pitch")
REPORT_THRESHOLD = 3


def load_config(path):
    cfg = json.loads(Path(path).read_text())
    for key in ("transition_sources", "rescale", "outputs"):
        if key not in cfg:
            raise ValueError(f"{path}: missing key {key!r}")
    if cfg["rescale"] not in RESCALE:
        raise ValueError(f"{path}: rescale must be one of {RESCALE} (got {cfg['rescale']!r})")
    if len(cfg["transition_sources"]) < 2:
        raise ValueError(f"{path}: transition_sources needs at least two entries")
    for i, src in enumerate(cfg["transition_sources"]):
        w = src.get("weight")
        if "tables" not in src or not isinstance(w, (int, float)) or isinstance(w, bool) or w <= 0:
            raise ValueError(f"{path}: transition_sources[{i}] needs 'tables' and a positive 'weight'")
    if not cfg["outputs"]:
        raise ValueError(f"{path}: outputs is empty")
    for i, out in enumerate(cfg["outputs"]):
        if "base" not in out or "output_path" not in out:
            raise ValueError(f"{path}: outputs[{i}] needs 'base' and 'output_path'")
    return cfg


def read_doc(path):
    doc = json.loads(Path(path).read_text())
    if doc.get("format") != learner.TABLES_FORMAT:
        raise ValueError(f"{path}: format must be {learner.TABLES_FORMAT!r} (got {doc.get('format')!r})")
    return doc


def check_shared(ref_path, ref, path, doc):
    for key in SHARED:
        if doc[key] != ref[key]:
            raise ValueError(f"{path}: {key} is {doc[key]!r} but {ref_path} has {ref[key]!r}; "
                             f"transitions cannot be combined across keys")


def internal(doc):
    """The JSON tables as format_tables expects them: integer positions, tuple contexts,
    integer pitch / length / velocity keys."""
    out = dict(doc)
    for name in ("lengths", "position_pitch", "velocity"):
        out[name] = {int(s): {int(p): w for p, w in row.items()} for s, row in doc[name].items()}
    out["velocity_by_length"] = {tuple(int(x) for x in key.split()): {int(v): w for v, w in row.items()}
                                 for key, row in doc["velocity_by_length"].items()}
    out["transitions"] = {int(k): {tuple(int(x) for x in ctx.split()): {int(p): w for p, w in row.items()}
                                   for ctx, row in table.items()}
                          for k, table in doc["transitions"].items()}
    return out


def k1_total(doc):
    return sum(sum(row.values()) for row in doc["transitions"]["1"].values())


def degree_shares(transitions, d):
    c = Counter()
    for row in transitions[1].values():
        for p, w in row.items():
            c[p % d] += w
    tot = sum(c.values())
    return {deg: c[deg] / tot for deg in range(d)}


def main():
    parser = argparse.ArgumentParser(description="Combine the pitch transitions of several tables files.")
    parser.add_argument("config_path")
    args = parser.parse_args()
    cfg = load_config(args.config_path)

    sources = [(s["tables"], read_doc(s["tables"]), s["weight"]) for s in cfg["transition_sources"]]
    ref_path, ref, _ = sources[0]
    for path, doc, _ in sources[1:]:
        check_shared(ref_path, ref, path, doc)
    ks = sorted(ref["transitions"], key=int)
    for path, doc, _ in sources[1:]:
        if sorted(doc["transitions"], key=int) != ks:
            raise ValueError(f"{path}: transition orders {sorted(doc['transitions'], key=int)} "
                             f"differ from {ref_path}'s {ks}")

    totals = [k1_total(doc) for _, doc, _ in sources]
    wsum = sum(w for _, _, w in sources)
    if cfg["rescale"] == "equal_totals":
        mean_total = sum(totals) / len(totals)
        factors = [w / wsum * mean_total / t for (_, _, w), t in zip(sources, totals)]
    else:
        factors = [w for _, _, w in sources]

    combined = {}
    for k in ks:
        table = {}
        for (_, doc, _), f in zip(sources, factors):
            for ctx, row in doc["transitions"][k].items():
                key = tuple(int(x) for x in ctx.split())
                dest = table.setdefault(key, {})
                for p, w in row.items():
                    dest[int(p)] = dest.get(int(p), 0.0) + f * w
        combined[int(k)] = {ctx: {p: round(w, 2) for p, w in row.items() if w > 0}
                            for ctx, row in table.items()}

    d = len(ref["scale_semitones"])
    print(f"Rescale {cfg['rescale']}")
    for (path, doc, w), t, f in zip(sources, totals, factors):
        print(f"Source  {path}: {t} notes, weight {w}, counts x {f:.4f} -> {t * f:.1f}")
    shares = [degree_shares(internal(doc)["transitions"], d) for _, doc, _ in sources]
    shares.append(degree_shares(combined, d))
    labels = [Path(p).stem for p, _, _ in sources] + ["combined"]
    print("Degree shares (k = 1 counts; 0 = A, 2 = C, 4 = E, 6 = G):")
    for lab, sh in zip(labels, shares):
        print(f"  {lab:28s} " + "  ".join(f"{deg}:{sh[deg]:.0%}" for deg in range(d)))
    steps = sorted({p for row in combined[1].values() for p in row})
    print(f"Steps   {steps[0]}..{steps[-1]}")
    for k, table in sorted(combined.items()):
        tots = [sum(r.values()) for r in table.values()]
        ok = [t for t in tots if t >= REPORT_THRESHOLD]
        own = [len(doc["transitions"][str(k)]) for _, doc, _ in sources]
        print(f"k={k}     {len(tots)} contexts (sources {', '.join(map(str, own))}), "
              f"{len(ok)} with >= {REPORT_THRESHOLD} (covering {sum(ok) / sum(tots):.0%})")

    today = datetime.date.today().isoformat()
    for out in cfg["outputs"]:
        base = read_doc(out["base"])
        check_shared(ref_path, ref, out["base"], base)
        if int(base["max_context"]) != max(combined):
            raise ValueError(f"{out['base']}: max_context {base['max_context']} differs from the "
                             f"sources' {max(combined)}")
        doc = internal(base)
        header = {"format": doc.pop("format"), "description": cfg.get("description", ""),
                  "created": today, "combined_by": args.config_path,
                  "rhythm_from": out["base"],
                  "transitions_from": [p for p, _, _ in sources],
                  "transitions_factors": [round(f, 6) for f in factors],
                  "transitions_rescale": cfg["rescale"]}
        doc.pop("created", None)
        doc = {**header, **doc}
        doc["transitions"] = combined
        path = Path(out["output_path"])
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(learner.format_tables(doc))
        lg.load_tables(path)                       # validate what was written
        print(f"Wrote   {path}  (rhythm from {out['base']})")


if __name__ == "__main__":
    main()
