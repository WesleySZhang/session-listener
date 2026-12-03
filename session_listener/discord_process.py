"""Find the root Discord process (the one whose parent is not also Discord)."""
from __future__ import annotations

import psutil

DISCORD_EXE_NAMES = ("discord.exe", "discordptb.exe", "discordcanary.exe", "discorddevelopment.exe")


def find_discord_root_pid(names: tuple[str, ...] = DISCORD_EXE_NAMES) -> int | None:
    """Return the PID of the root Discord process, or None if Discord isn't running.

    Discord (Electron) runs ~6 processes. Voice playback happens in a child process,
    so we target the root with INCLUDE_TARGET_PROCESS_TREE to cover all of them.
    """
    wanted = {n.lower() for n in names}
    procs: dict[int, psutil.Process] = {}
    for p in psutil.process_iter(["pid", "name", "ppid", "create_time"]):
        name = (p.info.get("name") or "").lower()
        if name in wanted:
            procs[p.info["pid"]] = p

    roots = []
    for pid, p in procs.items():
        ppid = p.info.get("ppid")
        parent = procs.get(ppid)
        # Root = parent is not a Discord process of the same flavour.
        if parent is None or (parent.info["name"] or "").lower() != (p.info["name"] or "").lower():
            roots.append(p)

    if not roots:
        return None
    # Prefer the root with the most Discord children, then the oldest.
    def score(p: psutil.Process):
        children = sum(1 for c in procs.values() if c.info.get("ppid") == p.info["pid"])
        return (-children, p.info.get("create_time") or 0)

    roots.sort(key=score)
    return roots[0].info["pid"]


if __name__ == "__main__":
    pid = find_discord_root_pid()
    print(pid if pid else "Discord is not running")
