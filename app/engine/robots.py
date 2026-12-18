"""robots.txt evaluation: the group for `agent` wins when present, otherwise the
`*` group; within a group the longest matching rule wins (Allow beats an equally
long Disallow). Groups may list several User-agent lines."""
import re

_LINE = re.compile(r"^([a-zA-Z-]+)\s*:\s*(.*)$")


def is_path_disallowed(robots_txt: str, path: str, agent: str = "*") -> bool:
    wanted = agent.lower()
    groups: list[dict] = []
    current = None
    last_was_agent = False
    for raw in re.split(r"\r?\n", robots_txt):
        line = re.sub(r"#.*$", "", raw).strip()
        m = _LINE.match(line)
        if not m:
            continue
        key, val = m.group(1).lower(), m.group(2).strip()
        if key == "user-agent":
            if not last_was_agent or current is None:
                current = {"agents": [], "disallows": [], "allows": []}
                groups.append(current)
            current["agents"].append(val.lower())
            last_was_agent = True
            continue
        last_was_agent = False
        if current is None:
            continue
        if key == "disallow" and val:
            current["disallows"].append(val)
        if key == "allow" and val:
            current["allows"].append(val)
    group = next((g for g in groups if wanted in g["agents"]), None) or next((g for g in groups if "*" in g["agents"]), None)
    if group is None:
        return False
    best_dis = max((r for r in group["disallows"] if path.startswith(r)), key=len, default=None)
    if best_dis is None:
        return False
    best_allow = max((r for r in group["allows"] if path.startswith(r)), key=len, default=None)
    return best_allow is None or len(best_dis) > len(best_allow)
