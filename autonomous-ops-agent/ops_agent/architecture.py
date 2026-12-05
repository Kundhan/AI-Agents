"""The team's architecture map: dependencies, business flows, owners, runbooks and escalation.

Teams describe their system in architecture.yaml (reviewed through pull requests like code).
architecture.local.yaml, if present, is used instead: git ignores it, so real contacts and
internal runbook links can stay out of a public repository. OPS_ARCHITECTURE overrides both.

    teams:
      orders-team:
        escalation:                      # contact in this order
          - {name: Orders on-call, contact: "pagerduty:orders-primary"}
    components:
      demo-api:
        owner: orders-team
        user_facing: true
        runbooks: [{title: ..., url: ...}]
        escalation: [...]                # optional; overrides the owner team's list
        depends_on: [orders-db]          # demo-api needs these: their failure affects it
      orders-push:
        delivers_to: demo-api            # same direction as depends_on
        feeds: [...]                     # sends work or data to these: its failure affects them
        dead_letter: orders-dead-letter  # same direction as feeds
    flows:
      - name: order intake
        path: [orders, orders-push, demo-api]
        impact: customers' orders are not recorded

Some links are also detected from the inventory (a subscription reads its topic, sends dead
letters to its dead-letter topic, and pushes to the Cloud Run service behind its endpoint).
Each link says whether it was declared by the team or detected.

Like health.py, this module only gathers facts. It never decides on its own that one problem
caused another: cascades() reports which unhealthy components sit downstream of which, and
the agent weighs that against the evidence.
"""

from __future__ import annotations

from collections import deque
from dataclasses import asdict, dataclass, field
from pathlib import Path

import yaml

from . import settings
from .sources import Resource, TelemetrySource

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_FILE = ROOT / "architecture.yaml"
LOCAL_FILE = ROOT / "architecture.local.yaml"

# Relations where the listed components are needed by this one (their failure affects it),
# and relations where this one sends to them (its failure affects them).
NEEDS = ("depends_on", "delivers_to")
SENDS = ("feeds", "dead_letter")


class ArchitectureError(ValueError):
    """The architecture file is missing or does not match the format above."""


@dataclass(frozen=True)
class Link:
    source: str  # when this component fails...
    target: str  # ...this one is affected
    relation: str
    origin: str  # declared (by the team) or detected (from the inventory)


@dataclass
class Component:
    name: str
    owner: str = ""
    user_facing: bool = False
    description: str = ""
    runbooks: list[dict] = field(default_factory=list)
    escalation: list[dict] = field(default_factory=list)


@dataclass
class Architecture:
    path: str
    teams: dict[str, list[dict]]  # team name -> escalation list
    components: dict[str, Component]
    flows: list[dict]
    links: list[Link]

    def escalation_for(self, name: str) -> tuple[list[dict], str]:
        """Who to contact about a component, and where that list came from."""
        c = self.components.get(name)
        if c is None:
            return [], "component not in the architecture file"
        if c.escalation:
            return c.escalation, "component"
        if c.owner and self.teams.get(c.owner):
            return self.teams[c.owner], f"team {c.owner}"
        return [], "no escalation contacts"

    def affects(self, name: str) -> list[Link]:
        return [link for link in self.links if link.source == name]

    def affected_by(self, name: str) -> list[Link]:
        return [link for link in self.links if link.target == name]

    def downstream(self, name: str) -> list[str]:
        """Every component a failure of `name` can reach, nearest first."""
        seen, order, queue = {name}, [], deque([name])
        while queue:
            for link in self.affects(queue.popleft()):
                if link.target not in seen:
                    seen.add(link.target)
                    order.append(link.target)
                    queue.append(link.target)
        return order

    def flows_through(self, names: set[str]) -> list[dict]:
        return [f for f in self.flows if names & set(f.get("path", []))]


def architecture_path() -> Path:
    override = settings.architecture_file()
    if override:
        return Path(override)
    return LOCAL_FILE if LOCAL_FILE.is_file() else DEFAULT_FILE


def _list_of_dicts(value, keys: tuple[str, ...], where: str) -> list[dict]:
    if value is None:
        return []
    if not isinstance(value, list):
        raise ArchitectureError(f"{where}: expected a list")
    out = []
    for item in value:
        if not isinstance(item, dict) or any(k not in item for k in keys):
            raise ArchitectureError(f"{where}: each entry needs {', '.join(keys)}")
        out.append({k: str(v) for k, v in item.items()})
    return out


def _names(value, where: str) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        return [value]
    if isinstance(value, list) and all(isinstance(v, str) for v in value):
        return list(value)
    raise ArchitectureError(f"{where}: expected a name or a list of names")


def detected_links(resources: list[Resource]) -> list[Link]:
    """Links that follow from the inventory, without the team declaring them."""
    services = sorted(
        (r.name for r in resources if r.type == "cloud_run_service"), key=len, reverse=True
    )
    links = []
    for r in resources:
        if r.type != "pubsub_subscription":
            continue
        if r.config.get("topic"):
            links.append(Link(r.config["topic"], r.name, "reads_topic", "detected"))
        if r.config.get("dead_letter_topic"):
            links.append(Link(r.name, r.config["dead_letter_topic"], "dead_letter", "detected"))
        host = str(r.config.get("push_endpoint_host", ""))
        if host.endswith(".run.app"):
            # Cloud Run URLs start with the service name; prefer the longest match.
            service = next((s for s in services if host.startswith(f"{s}-")), None)
            if service:
                links.append(Link(service, r.name, "delivers_to", "detected"))
    return links


def load(path: Path | None = None, resources: list[Resource] | None = None) -> Architecture:
    path = path or architecture_path()
    if not path.is_file():
        raise ArchitectureError(f"No architecture file at {path}")
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    if not isinstance(data, dict):
        raise ArchitectureError(f"{path.name}: expected a mapping at the top level")

    teams = {
        str(name): _list_of_dicts(
            (body or {}).get("escalation"), ("name", "contact"), f"teams.{name}"
        )
        for name, body in (data.get("teams") or {}).items()
    }
    components: dict[str, Component] = {}
    declared: list[Link] = []
    for name, body in (data.get("components") or {}).items():
        body = body or {}
        where = f"components.{name}"
        components[name] = Component(
            name=name,
            owner=str(body.get("owner", "")),
            user_facing=bool(body.get("user_facing", False)),
            description=str(body.get("description", "")),
            runbooks=_list_of_dicts(body.get("runbooks"), ("title", "url"), f"{where}.runbooks"),
            escalation=_list_of_dicts(
                body.get("escalation"), ("name", "contact"), f"{where}.escalation"
            ),
        )
        for relation in NEEDS:
            for other in _names(body.get(relation), f"{where}.{relation}"):
                declared.append(Link(other, name, relation, "declared"))
        for relation in SENDS:
            for other in _names(body.get(relation), f"{where}.{relation}"):
                declared.append(Link(name, other, relation, "declared"))

    flows = []
    for i, flow in enumerate(data.get("flows") or []):
        if not isinstance(flow, dict) or "name" not in flow or "path" not in flow:
            raise ArchitectureError(f"flows[{i}]: needs name and path")
        flows.append(
            {
                "name": str(flow["name"]),
                "path": _names(flow["path"], f"flows[{i}].path"),
                "impact": str(flow.get("impact", "")),
            }
        )

    links = list(dict.fromkeys(declared))  # declared first, so a declared link wins below
    known = {(link.source, link.target) for link in links}
    for link in detected_links(resources or []):
        if (link.source, link.target) not in known:
            links.append(link)
            known.add((link.source, link.target))
    return Architecture(str(path), teams, components, flows, links)


def problems(arch: Architecture, resources: list[Resource]) -> list[str]:
    """What is stale or incomplete in the file, compared with the real inventory."""
    real = {r.name for r in resources}
    named = set(arch.components) | {n for f in arch.flows for n in f["path"]}
    named |= {
        n for link in arch.links if link.origin == "declared" for n in (link.source, link.target)
    }
    out = [
        f"'{n}' is in the architecture file but not in the project" for n in sorted(named - real)
    ]
    checked = {r.name for r in resources if r.type != "pubsub_topic"}
    out += [
        f"'{n}' runs in the project but is not described in the architecture file"
        for n in sorted(checked - set(arch.components))
    ]
    for c in arch.components.values():
        if c.owner and c.owner not in arch.teams:
            out.append(f"'{c.name}' is owned by '{c.owner}', which has no entry under teams")
        if c.user_facing and not arch.escalation_for(c.name)[0]:
            out.append(f"'{c.name}' is user-facing but has no escalation contacts")
        if c.user_facing and not c.runbooks:
            out.append(f"'{c.name}' is user-facing but has no runbook")
    return out


def describe(arch: Architecture, name: str) -> dict:
    c = arch.components.get(name) or Component(name=name)
    escalation, from_where = arch.escalation_for(name)
    return {
        "name": name,
        "described": name in arch.components,
        "owner": c.owner,
        "user_facing": c.user_facing,
        "description": c.description,
        "runbooks": c.runbooks,
        "escalation": escalation,
        "escalation_from": from_where,
        "affects": [asdict(link) for link in arch.affects(name)],
        "affected_by": [asdict(link) for link in arch.affected_by(name)],
        "flows": arch.flows_through({name}),
    }


def blast_radius(arch: Architecture, name: str) -> dict:
    reached = arch.downstream(name)
    return {
        "component": name,
        "affected_components": [
            {
                "name": n,
                "owner": arch.components[n].owner if n in arch.components else "",
                "user_facing": arch.components[n].user_facing if n in arch.components else False,
            }
            for n in reached
        ],
        "affected_flows": arch.flows_through({name, *reached}),
        "teams_to_inform": sorted(
            {arch.components[n].owner for n in [name, *reached] if n in arch.components} - {""}
        ),
    }


def cascades(arch: Architecture, unhealthy: list[str]) -> list[dict]:
    """Groups unhealthy components: each group starts at a component with nothing unhealthy
    upstream of it and lists the unhealthy components a failure there can reach."""
    bad = list(dict.fromkeys(unhealthy))
    reach = {n: set(arch.downstream(n)) & set(bad) for n in bad}
    upstream = {n: {m for m in bad if n in reach[m]} for n in bad}
    # In a cycle every member is upstream of the others; keep the first one as the start.
    starts = [
        n
        for n in bad
        if not upstream[n] or all(n in reach[m] and m in reach[n] for m in upstream[n])
    ]
    groups, placed = [], set()
    for start in starts:
        if start in placed:
            continue
        members = [m for m in bad if m in reach[start] and m != start]
        placed |= {start, *members}
        groups.append(
            {
                "starts_at": start,
                "downstream_unhealthy": members,
                "paths": {m: _path(arch, start, m) for m in members},
            }
        )
    return groups


def _path(arch: Architecture, start: str, end: str) -> list[str]:
    previous, queue = {start: None}, deque([start])
    while queue:
        node = queue.popleft()
        if node == end:
            break
        for link in arch.affects(node):
            if link.target not in previous:
                previous[link.target] = node
                queue.append(link.target)
    path, node = [], end
    while node is not None:
        path.append(node)
        node = previous.get(node)
    return list(reversed(path))


def for_source(source: TelemetrySource) -> tuple[Architecture | None, list[str]]:
    """The architecture with links detected from this source's inventory, and its problems.
    A missing or invalid file is reported as a problem, not raised."""
    resources = source.list_resources()
    try:
        arch = load(resources=resources)
    except (ArchitectureError, yaml.YAMLError) as exc:
        return None, [str(exc)]
    return arch, problems(arch, resources)
