"""Learned workflow, stage 2: generate melodies from a tables file.

    python scripts/generate_learned.py config/learned/<name>.json [--seed N]

Reads the tables file named in the config (never the MIDI), generates
num_tracks tracks of num_cycles cycles each (docs/learned_workflow.md,
sections 4-7) and writes a .dawproject (plus a .mid if write_mid is true)
into output_dir, named <config stem>_s<seed>_<timestamp>.
"""

import argparse
from collections import Counter
import json
import sys
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

import dawproject_writer
import learned_elaborator as le
import learned_generator as lg
import midi_writer

PC = "C C# D D# E F F# G G# A A# B".split()


def bar_picture(bar, total, split):
    """A one-line drawing of the rhythm: 'x' = note start, '-' = held, '.' = rest,
    with '|' every split steps."""
    cells = ["."] * total
    for s, L in bar:
        cells[s] = "x"
        for t in range(s + 1, s + L):
            cells[t] = "-"
    return " | ".join("".join(cells[i:i + split]) for i in range(0, total, split))


def main():
    parser = argparse.ArgumentParser(description="Generate melodies from learned tables.")
    parser.add_argument("config_path", help="generation config, e.g. config/learned/N59_generate_Aaeolian.json")
    parser.add_argument("--seed", type=int, default=None, help="overrides 'seed' in the config")
    args = parser.parse_args()

    if json.loads(Path(args.config_path).read_text()).get("method") == "elaborate":
        return main_elaborate(args)
    cfg = lg.load_generation_config(args.config_path)
    if args.seed is not None:
        cfg["seed"] = args.seed
    tables = lg.load_tables(cfg["tables"])
    tracks, cycle_steps, stats, moves = lg.generate(cfg, tables)

    dpb = tables["divisions_per_beat"]
    steps_per_bar = dpb * tables["beats_per_bar"]
    stem = Path(args.config_path).stem
    out_stem = f"{stem}_s{cfg['seed']}_{datetime.now().strftime('%Y%m%d_%H%M%S')}"
    out_dir = Path(cfg["output_dir"])
    names = [f"{cfg['track_name_prefix']} t{m + 1}" for m in range(len(tracks))]
    total_beats = cfg["num_cycles"] * cycle_steps / dpb

    daw_tracks = [(name, total_beats, [(s / dpb, L / dpb, p, v) for s, L, p, v in t["notes"]])
                  for name, t in zip(names, tracks)]
    daw_path = out_dir / f"{out_stem}.dawproject"
    key = f"{tables['root']} {tables['mode'] or tables['scale']}"
    dawproject_writer.write_dawproject(
        daw_path, daw_tracks, cfg["tempo"], tables["beats_per_bar"], 4,
        title=out_stem,
        comment=(f"Learned workflow: {cfg['num_tracks']} tracks x {cfg['num_cycles']} cycles, "
                 f"form {cfg['form']}, seed {cfg['seed']}, tables {cfg['tables']} ({key})"
                 + (f", chords {' '.join(cfg['chord_progression'])}" if cfg["chord_progression"] else "")))

    if cfg["write_mid"]:
        ticks = midi_writer.PPQN // dpb
        midi_tracks = [[midi_writer.NoteEvent(s * ticks, L * ticks, p, v) for s, L, p, v in t["notes"]]
                       for t in tracks]
        midi_writer.write_midi(midi_tracks, str(out_dir / f"{out_stem}.mid"), names)

    # Report
    print(f"Tables  {cfg['tables']}  ({key}, chord {tables['chord']}, base_pitch {tables['base_pitch']})")
    last_notes = {}   # (track, cycle) -> final MIDI pitch
    for m, t in enumerate(tracks):
        for s, _, p, _ in t["notes"]:
            last_notes[(m, s // cycle_steps)] = p
    ends = Counter(f"{PC[p % 12]}{p // 12 - 1}" for p in last_notes.values())
    ending = (f"ending on {', '.join(f'{k} x{v}' for k, v in ends.most_common())} (sampled)"
              if cfg["end_note"] == "sampled" else f"ending on {next(iter(ends))}")
    print(f"Form    {cfg['form']}  ({cycle_steps // steps_per_bar} bars), {cfg['num_cycles']} cycles, "
          f"{cfg['tempo']} bpm, seed {cfg['seed']}, {ending}")
    if cfg["final_note"]:
        fn = cfg["final_note"]
        print(f"Final   last note fixed at bar {fn['bar']}, grid step {fn['step']}, held {fn['length']} grid steps")
    walk = cfg["form_bars"] is None
    per_cycle = cfg["rhythm_seed_by"] != "track" or cfg["evolve"]
    print(f"Seeds   rhythm by {cfg['rhythm_seed_by'].replace('_', ' and ')}, "
          f"melody by {cfg['melody_seed_by'].replace('_', ' and ')}")
    print("Rhythms (x = note start, - = held, . = rest; " + ("bars" if walk else "A | B")
          + ("; first cycle only, it changes every cycle" if per_cycle else "") + "):")
    if cfg["evolve"]:
        print("        evolve: each cycle re-fills one random stretch of the previous one")
    for name, t in zip(names, tracks):
        pic = (bar_picture(t["bar"], cycle_steps, steps_per_bar) if walk
               else bar_picture(t["bar"], steps_per_bar, steps_per_bar // 2))
        lo, hi = t["slots_range"]
        count = f"{lo}-{hi}" if lo != hi else f"{lo}"
        print(f"  {name:{max(8, max(map(len, names)))}s} {pic}   {count} notes/cycle")
    dropped = stats.pop("dropped by drop_starts", 0)
    ev = {k: stats.pop(k) for k in [k for k in stats if k.startswith("evolve_")]}
    if ev:
        c = ev["evolve_cycles"]
        drift = []
        for t in tracks:
            by_cycle = {}
            for s, L, p, _ in t["notes"]:
                by_cycle.setdefault(s // cycle_steps, set()).add((s % cycle_steps, L, p))
            first, final = by_cycle.get(0, set()), by_cycle.get(cfg["num_cycles"] - 1, set())
            drift.append(len(final - first) / max(len(final), 1))
        print(f"Evolve  per cycle: k {ev['evolve_k_total'] / c:.2f} on average, "
              f"range {ev['evolve_range_steps'] / c:.1f} sixteenths after extending, "
              f"{ev['evolve_notes_removed'] / c:.1f} notes removed, {ev['evolve_notes_drawn'] / c:.1f} drawn; "
              f"last cycle vs first: {sum(drift) / len(drift):.0%} of notes differ (mean over tracks)")
    print("Choices " + ", ".join(f"{k} {v}" for k, v in sorted(stats.items())))
    if cfg["chord_progression"]:
        source = cfg["source_chord"] or tables["chord"]
        print(f"Chords  {' '.join(cfg['chord_progression'])} (one per bar; {source} tones moved, "
              f"passing tones kept)")
        for chord in dict.fromkeys(cfg["chord_progression"]):
            moved = [(f, t, n) for (c, f, t), n in moves.items() if c == chord]
            print(f"  {chord:6s} " + (", ".join(f"{PC[f]}->{PC[t]} {n}" for f, t, n in sorted(moved))
                                      or "no notes moved"))
    for w in cfg["drop_starts"]:
        print(f"Dropped notes starting on steps {w['from']}-{w['to']} of bar {w['bar']}", end="; ")
    if cfg["drop_starts"]:
        print(f"{dropped} notes removed")
    print(f"Wrote   {daw_path}" + (f"\n        {out_dir / out_stem}.mid" if cfg["write_mid"] else ""))


def main_elaborate(args):
    """Section 6f: the elaboration method, driven by the tables."""
    cfg = le.load_config(args.config_path)
    if args.seed is not None:
        cfg["seed"] = args.seed
    tables = lg.load_tables(cfg["tables"])
    le.resolve_num_cycles(cfg, tables, args.config_path)
    tracks, cycle_steps, stats = le.generate(cfg, tables)

    dpb = tables["divisions_per_beat"]
    steps_per_bar = dpb * tables["beats_per_bar"]
    stem = Path(args.config_path).stem
    out_stem = f"{stem}_s{cfg['seed']}_{datetime.now().strftime('%Y%m%d_%H%M%S')}"
    out_dir = Path(cfg["output_dir"])
    names = [f"{cfg['track_name_prefix']} t{t['name_suffix']}" for t in tracks]
    total_beats = cfg["num_cycles"] * cycle_steps / dpb
    daw_tracks = [(name, total_beats, [(s / dpb, L / dpb, p, v) for s, L, p, v in t["notes"]])
                  for name, t in zip(names, tracks)]
    daw_path = out_dir / f"{out_stem}.dawproject"
    key = f"{tables['root']} {tables['mode'] or tables['scale']}"
    dawproject_writer.write_dawproject(
        daw_path, daw_tracks, cfg["tempo"], tables["beats_per_bar"], 4, title=out_stem,
        comment=(f"Learned elaboration: {len(tracks)} tracks x {cfg['num_cycles']} cycles, "
                 f"{cfg['changes_per_cycle']} edit(s) per cycle, seed {cfg['seed']}, "
                 f"tables {cfg['tables']} ({key})"))
    if cfg["write_mid"]:
        ticks = midi_writer.PPQN // dpb
        midi_tracks = [[midi_writer.NoteEvent(s * ticks, L * ticks, p, v) for s, L, p, v in t["notes"]]
                       for t in tracks]
        midi_writer.write_midi(midi_tracks, str(out_dir / f"{out_stem}.mid"), names)

    # Report
    bars = cycle_steps // steps_per_bar
    order = {True: "busy -> one held note", False: "one held note -> busy",
             "both": "both orders (C = busy -> one held note)",
             "mirror": "mirrored: one held note -> busy -> one held note"}[cfg["reverse_cycle_order"]]
    print(f"Tables  {cfg['tables']}  ({key}, chord {tables['chord']}, base_pitch {tables['base_pitch']})")
    print(f"Method  elaborate: {bars}-bar cycles, {cfg['num_cycles']} cycles, "
          f"{cfg['changes_per_cycle']} edit(s) per cycle, {order}; {cfg['tempo']} bpm, seed {cfg['seed']}")
    if cfg["final_note"]:
        fn = cfg["final_note"]
        what = "frozen" if cfg["final_note_pitch"] == "fixed" else "rhythm-frozen (pitch evolves)"
        print(f"Final   {what} last note at bar {fn['bar']}, grid step {fn['step']}, held {fn['length']} grid steps")
    marks = [0, 0.25, 0.5, 0.75, 1]
    print("Notes per cycle along each track (at " + ", ".join(f"{m:.0%}" for m in marks)
          + " of the track), then the rhythm of its busiest cycle (x = start, - = held, . = rest):")
    width = max(8, max(map(len, names)))
    for name, t in zip(names, tracks):
        c = t["counts"]
        curve = " ".join(f"{c[round(m * (len(c) - 1))]:3d}" for m in marks)
        print(f"  {name:{width}s} {curve}   {bar_picture(t['busiest'], cycle_steps, steps_per_bar)}")
    inits = {int(k[14:]): stats.pop(k) for k in [k for k in stats if k.startswith("initial_pitch_")]}
    if inits:
        print(f"Start   cycle 0 pitch drawn ({cfg['initial_pitch']}), tracks per pitch: "
              + ", ".join(f"{m} {PC[m % 12]}{m // 12 - 2} {n}" for m, n in sorted(inits.items())))
    finals = {int(k[12:]): stats.pop(k) for k in [k for k in stats if k.startswith("final_pitch_")]}
    if finals:
        tot = sum(finals.values())
        print(f"Final   pitch of the final note over all cycles ({cfg['final_note_pitch']}): "
              + ", ".join(f"{m} {PC[m % 12]}{m // 12 - 2} {n / tot:.0%}"
                          for m, n in sorted(finals.items(), key=lambda x: -x[1])))
    edits = {k: stats.pop(k) for k in [k for k in stats if k.startswith("edit_")]}
    print("Edits   " + ", ".join(f"{k[5:]} {v}" for k, v in sorted(edits.items())))
    pitch = {k: stats.pop(k) for k in [k for k in stats if k.startswith("pitch_")]}
    print("Pitch   " + ", ".join(f"{k[6:]} {v}" for k, v in sorted(pitch.items())))
    pcs = Counter(PC[p % 12] for t in tracks[:cfg["num_tracks"]] for _, _, p, _ in t["notes"])
    print("Notes   by pitch class: " + ", ".join(f"{k} {v}" for k, v in pcs.most_common()))
    if stats:
        print("Other   " + ", ".join(f"{k} {v}" for k, v in sorted(stats.items())))
    print(f"Wrote   {daw_path}" + (f"\n        {out_dir / out_stem}.mid" if cfg["write_mid"] else ""))


if __name__ == "__main__":
    main()
