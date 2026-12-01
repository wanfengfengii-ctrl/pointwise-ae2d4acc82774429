"""Deterministic bipartite coloring for capture-window candidate constraints.

Every open capture order is an edge between its two same-screen dispatch
candidates; the two endpoints must carry opposite badge colors.  Some vertices
are already pinned by badges that were actually opened to still-unsettled
orders (or by the fixed policy, under which every displayed instance keeps its
color for its whole life).  The solver returns one canonical coloring so that
order acceptance and pulse badge emission never disagree.
"""

from collections import defaultdict, deque

BLACK = 0
WHITE = 1
BADGE_BY_COLOR = {BLACK: 'black', WHITE: 'white'}
COLOR_BY_BADGE = {'black': BLACK, 'white': WHITE}


def solve_bicoloring(edges, fixed):
    """Return ``{dispatch_id: 0|1}`` or ``None`` when no coloring exists.

    ``edges`` is an iterable of ``(dispatch_a, dispatch_b)`` pairs and
    ``fixed`` a mapping of already determined vertex colors.  Components
    without a pinned vertex are rooted at their smallest dispatch id with
    color ``BLACK``, making the result canonical across restarts.
    """
    adjacency = defaultdict(set)
    vertices = set(fixed)
    for left, right in edges:
        vertices.add(left)
        vertices.add(right)
        adjacency[left].add(right)
        adjacency[right].add(left)

    color = dict(fixed)

    def propagate(seeds):
        queue = deque(seeds)
        while queue:
            vertex = queue.popleft()
            wanted = 1 - color[vertex]
            for neighbor in adjacency[vertex]:
                if neighbor in color:
                    if color[neighbor] != wanted:
                        return False
                else:
                    color[neighbor] = wanted
                    queue.append(neighbor)
        return True

    if not propagate(color.keys()):
        return None

    for root in sorted(vertices):
        if root in color:
            continue
        color[root] = BLACK
        if not propagate((root,)):
            return None
    return color
