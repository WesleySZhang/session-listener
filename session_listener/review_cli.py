"""Terminal version of the post-session review (the GUI does it in the Sessions page)."""
from __future__ import annotations

from pathlib import Path

from .review import (CORRECT, IGNORE, KEEP, SKIP, Decision, ReviewSession, complete_review,
                     export_dir_for, prepare_review)
from .session_store import pending_sessions

__all__ = ["latest_unreviewed", "export_dir_for", "run_review"]


def latest_unreviewed() -> Path | None:
    pending = pending_sessions()
    return pending[0] if pending else None


def _play(rs: ReviewSession, occ) -> None:
    clip = rs.audio(occ)
    if clip is None:
        print("    (no audio kept for this session)")
        return
    import sounddevice as sd
    data, sr = clip
    sd.play(data, sr)
    sd.wait()


def run_review(cfg: dict, session_dir: Path) -> None:
    rs = prepare_review(cfg, session_dir)
    cands = rs.candidates
    print(f"\nSession {Path(session_dir).name}: {len(rs.lines)} lines, {len(cands)} unknown words to review.")
    if cands and rs.campaign is None:
        print("(No group selected: decisions are saved to the common vocabulary.toml.)")

    decisions: list[Decision] = []
    help_text = ("  [Enter]/k = keep as spelled   c = correct spelling   i = ignore (normal word)\n"
                 "  s = skip (ask next time)      p = play audio         q = finish (rest asked next time)")
    if cands:
        print(help_text)
    low = ""
    for n, c in enumerate(cands, 1):
        print(f"\n[{n}/{len(cands)}] \"{c.display}\"  - {c.count}x, lowest confidence {c.min_prob:.2f}")
        for occ in c.occurrences[:3]:
            print(f"    {rs.store.wall(occ.start):%H:%M:%S}  {rs.context(occ, c.display)}")
        while True:
            ans = input("  > ").strip()
            low = ans.lower()
            if low in ("", "k"):
                decisions.append(Decision(c, KEEP))
                break
            if low == "i":
                decisions.append(Decision(c, IGNORE))
                break
            if low == "s":
                decisions.append(Decision(c, SKIP))
                break
            if low == "p":
                _play(rs, c.occurrences[0])
                continue
            if low == "q":
                break
            if low == "c" or low.startswith("c "):
                fix = ans[2:].strip() if low.startswith("c ") else input("    correct spelling: ").strip()
                if fix:
                    decisions.append(Decision(c, CORRECT, fix))
                    break
                continue
            print(help_text)
        if low == "q":
            break

    md, exported = complete_review(rs, decisions, cfg)
    kept = sum(d.action == KEEP for d in decisions)
    fixed = sum(d.action == CORRECT for d in decisions)
    ign = sum(d.action == IGNORE for d in decisions)
    print(f"\nVocabulary: +{kept} kept, +{fixed} corrections, +{ign} ignored  -> {rs.vocab_file.path}")
    print(f"Transcript: {md}")
    if exported:
        print(f"Exported to: {exported}")
    elif not export_dir_for(cfg, rs.campaign):
        print("Not exported (set [export] wiki_raw_dir in config.toml or wiki_raw_dir in the group's campaign.toml).")
