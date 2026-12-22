"""Tracklet parent-child lineage graph (P061-T004).

Spec anchors: PROJECT_BOOK.md section 9.2 (one directed graph per sequence;
an edge ``parent -> child`` for every declared ``parent_track_id``) and
FR-04/FR-06 (lineage graph, parent references, cycles).

Contract for downstream tasks (T006 audit/report, T009 UI):

- ``build_graphs(normalized) -> tuple[LineageGraph, ...]``
  One graph per sequence present in the tracklets, sorted by sequence id.
- ``build_graph(sequence_id, tracklets) -> LineageGraph``
  Nodes are the given tracklets of that sequence; edges are *every*
  distinct declared parent of every child, sorted deterministically.
  Edges are never silently dropped: a child declaring two parents yields
  two edges (unsupported fusion is reported by the structural rules, not
  hidden here), and an edge whose parent is absent from the table is kept
  (its parent simply is not a node; ``STRUCT.PARENT_NOT_FOUND`` reports it).
- ``children_by_parent(graph)`` / ``parents_by_child(graph)``
  Adjacency maps over declared edges. ``children_by_parent`` keys include
  absent parents; ``parents_by_child`` has an entry for every node.
- ``strongly_connected_components(graph)`` / ``find_cycles(graph)``
  Deterministically ordered components; a cycle is an SCC with more than
  one node or a self-loop. Edges to absent parents cannot take part in a
  cycle and are ignored by these two functions.
- ``cycle_path(graph, component) -> tuple[str, ...]``
  One concrete directed cycle inside a cyclic component, as track ids with
  the first id repeated at the end, e.g. ``("1", "2", "1")``.
- ``topological_order(graph) -> tuple[str, ...] | None``
  Parent-before-child order of the nodes, or ``None`` when the node graph
  contains a directed cycle. Edges to absent parents do not constrain it.
- ``weakly_connected_components(graph)`` / ``lineage_component_count(graph)``
  Undirected components over the nodes (absent parents are not nodes, so a
  child of an external parent forms its own component unless linked
  otherwise).
- ``index_tracklets(normalized)`` maps ``(sequence_id, track_id)`` to the
  tracklet; ``track_sort_key`` is the shared deterministic id ordering
  (numeric ids numerically first, then other ids lexicographically).
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping

from celllineage.core.types import (
    LineageGraph,
    NormalizedSequenceSet,
    ParentChildEdge,
    Tracklet,
)

__all__ = [
    "build_graph",
    "build_graphs",
    "children_by_parent",
    "cycle_path",
    "find_cycles",
    "index_tracklets",
    "lineage_component_count",
    "parents_by_child",
    "strongly_connected_components",
    "topological_order",
    "track_sort_key",
    "weakly_connected_components",
]


def track_sort_key(track_id: str) -> tuple[int, str]:
    """Deterministic ordering: numeric ids by value, then the rest by text."""
    try:
        return (int(track_id), track_id)
    except ValueError:
        return (10**9, track_id)


def _sorted_ids(ids: Iterable[str]) -> tuple[str, ...]:
    return tuple(sorted(set(ids), key=track_sort_key))


def index_tracklets(
    normalized: NormalizedSequenceSet,
) -> dict[tuple[str, str], Tracklet]:
    """Map ``(sequence_id, track_id)`` to its tracklet."""
    return {(t.sequence_id, t.track_id): t for t in normalized.tracklets}


def build_graph(sequence_id: str, tracklets: Iterable[Tracklet]) -> LineageGraph:
    """Build the lineage graph of one sequence from its tracklets.

    Tracklets of other sequences are ignored. Every distinct declared
    parent becomes an edge, including multiple parents and absent parents
    (see module docstring); edges are de-duplicated and sorted by
    (parent, child) under :func:`track_sort_key`.
    """
    nodes = tuple(
        sorted(
            (t for t in tracklets if t.sequence_id == sequence_id),
            key=lambda t: track_sort_key(t.track_id),
        )
    )
    edges = {
        ParentChildEdge(
            sequence_id=sequence_id,
            parent_track_id=parent,
            child_track_id=node.track_id,
        )
        for node in nodes
        for parent in node.parent_track_ids
    }
    return LineageGraph(
        sequence_id=sequence_id,
        nodes=nodes,
        edges=tuple(
            sorted(
                edges,
                key=lambda e: (
                    track_sort_key(e.parent_track_id),
                    track_sort_key(e.child_track_id),
                ),
            )
        ),
    )


def build_graphs(normalized: NormalizedSequenceSet) -> tuple[LineageGraph, ...]:
    """One lineage graph per sequence, sorted by sequence id."""
    sequence_ids = sorted({t.sequence_id for t in normalized.tracklets})
    return tuple(build_graph(seq, normalized.tracklets) for seq in sequence_ids)


def children_by_parent(graph: LineageGraph) -> dict[str, tuple[str, ...]]:
    """Declared parent id -> sorted child ids (absent parents included)."""
    children: dict[str, set[str]] = {}
    for edge in graph.edges:
        children.setdefault(edge.parent_track_id, set()).add(edge.child_track_id)
    return {parent: _sorted_ids(ids) for parent, ids in sorted(children.items())}


def parents_by_child(graph: LineageGraph) -> dict[str, tuple[str, ...]]:
    """Child track id -> sorted declared parent ids, for every node."""
    parents: dict[str, set[str]] = {node.track_id: set() for node in graph.nodes}
    for edge in graph.edges:
        parents.setdefault(edge.child_track_id, set()).add(edge.parent_track_id)
    return {child: _sorted_ids(ids) for child, ids in parents.items()}


def _node_adjacency(graph: LineageGraph) -> dict[str, tuple[str, ...]]:
    """Child adjacency over existing nodes only (absent parents excluded)."""
    node_set = {node.track_id for node in graph.nodes}
    children: dict[str, set[str]] = {node.track_id: set() for node in graph.nodes}
    for edge in graph.edges:
        if edge.parent_track_id in node_set and edge.child_track_id in node_set:
            children[edge.parent_track_id].add(edge.child_track_id)
    return {node: _sorted_ids(ids) for node, ids in children.items()}


def strongly_connected_components(
    graph: LineageGraph,
) -> tuple[tuple[str, ...], ...]:
    """SCCs of the node graph, each sorted, components in sorted order.

    Iterative Tarjan, so deep lineages cannot exhaust the recursion limit.
    """
    adjacency = _node_adjacency(graph)
    index_of: dict[str, int] = {}
    lowlink: dict[str, int] = {}
    on_stack: set[str] = set()
    stack: list[str] = []
    components: list[tuple[str, ...]] = []
    counter = 0
    for root in sorted(adjacency, key=track_sort_key):
        if root in index_of:
            continue
        work: list[tuple[str, Iterable[str]]] = [(root, iter(adjacency[root]))]
        index_of[root] = lowlink[root] = counter
        counter += 1
        stack.append(root)
        on_stack.add(root)
        while work:
            node, neighbours = work[-1]
            descended = False
            for neighbour in neighbours:
                if neighbour not in index_of:
                    index_of[neighbour] = lowlink[neighbour] = counter
                    counter += 1
                    stack.append(neighbour)
                    on_stack.add(neighbour)
                    work.append((neighbour, iter(adjacency[neighbour])))
                    descended = True
                    break
                if neighbour in on_stack:
                    lowlink[node] = min(lowlink[node], index_of[neighbour])
            if descended:
                continue
            work.pop()
            if work:
                parent = work[-1][0]
                lowlink[parent] = min(lowlink[parent], lowlink[node])
            if lowlink[node] == index_of[node]:
                component: list[str] = []
                while True:
                    member = stack.pop()
                    on_stack.discard(member)
                    component.append(member)
                    if member == node:
                        break
                components.append(_sorted_ids(component))
    return tuple(sorted(components, key=lambda c: [track_sort_key(t) for t in c]))


def find_cycles(graph: LineageGraph) -> tuple[tuple[str, ...], ...]:
    """Cyclic SCCs: size > 1, or a single node with a self-loop edge."""
    self_loops = {
        edge.parent_track_id
        for edge in graph.edges
        if edge.parent_track_id == edge.child_track_id
    }
    return tuple(
        component
        for component in strongly_connected_components(graph)
        if len(component) > 1 or component[0] in self_loops
    )


def cycle_path(graph: LineageGraph, component: Iterable[str]) -> tuple[str, ...]:
    """One concrete directed cycle within ``component`` (first id repeated).

    Deterministic depth-first search from the smallest track id in the
    component. Raises ``ValueError`` if the component contains no cycle.
    """
    members = _sorted_ids(component)
    member_set = set(members)
    children = children_by_parent(graph)
    adjacency: Mapping[str, tuple[str, ...]] = {
        member: tuple(c for c in children.get(member, ()) if c in member_set)
        for member in members
    }
    # Iterative DFS keeping the current path; a neighbour already on the
    # path closes a cycle. Visited nodes are not re-entered from a later
    # start once fully explored without finding a cycle through them.
    explored: set[str] = set()
    for start in members:
        if start in explored:
            continue
        path: list[str] = [start]
        on_path = {start}
        iterators = [iter(adjacency[start])]
        while iterators:
            advanced = False
            for neighbour in iterators[-1]:
                if neighbour in on_path:
                    cycle_start = path.index(neighbour)
                    return (*path[cycle_start:], neighbour)
                if neighbour not in explored and neighbour not in on_path:
                    path.append(neighbour)
                    on_path.add(neighbour)
                    iterators.append(iter(adjacency[neighbour]))
                    advanced = True
                    break
            if not advanced:
                iterators.pop()
                finished = path.pop()
                on_path.discard(finished)
                explored.add(finished)
    raise ValueError(f"component {members!r} contains no directed cycle")


def topological_order(graph: LineageGraph) -> tuple[str, ...] | None:
    """Parent-before-child node order, or ``None`` if a cycle exists.

    Kahn's algorithm with deterministic tie-breaking by
    :func:`track_sort_key`, so equal inputs always yield the same order.
    """
    adjacency = _node_adjacency(graph)
    indegree = {node: 0 for node in adjacency}
    for children in adjacency.values():
        for child in children:
            indegree[child] += 1
    ready = sorted((n for n, d in indegree.items() if d == 0), key=track_sort_key)
    order: list[str] = []
    while ready:
        node = ready.pop(0)
        order.append(node)
        for child in adjacency[node]:
            indegree[child] -= 1
            if indegree[child] == 0:
                ready.append(child)
        ready.sort(key=track_sort_key)
    if len(order) != len(adjacency):
        return None
    return tuple(order)


def weakly_connected_components(
    graph: LineageGraph,
) -> tuple[tuple[str, ...], ...]:
    """Undirected components over the nodes, deterministically ordered."""
    adjacency = _node_adjacency(graph)
    undirected: dict[str, set[str]] = {node: set() for node in adjacency}
    for node, children in adjacency.items():
        for child in children:
            undirected[node].add(child)
            undirected[child].add(node)
    seen: set[str] = set()
    components: list[tuple[str, ...]] = []
    for root in sorted(undirected, key=track_sort_key):
        if root in seen:
            continue
        component: list[str] = []
        frontier = [root]
        seen.add(root)
        while frontier:
            node = frontier.pop()
            component.append(node)
            for neighbour in sorted(undirected[node], key=track_sort_key):
                if neighbour not in seen:
                    seen.add(neighbour)
                    frontier.append(neighbour)
        components.append(_sorted_ids(component))
    return tuple(sorted(components, key=lambda c: [track_sort_key(t) for t in c]))


def lineage_component_count(graph: LineageGraph) -> int:
    """Number of weakly connected lineage components among the nodes."""
    return len(weakly_connected_components(graph))
