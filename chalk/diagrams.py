"""Compile bounded semantic data into editable Chalk vector actions."""

from collections import defaultdict
import math

from .model import Action, TERMINALS, bbox, identifier, number, screen_box, string, vector


def verify_topology(kind, args, nodes, edges):
    graph = defaultdict(set)
    reverse = defaultdict(set)
    transition = {}
    for edge in edges:
        source, dest = edge["from_id"], edge["to_id"]
        graph[source].add(dest)
        reverse[dest].add(source)
        label = edge.get("label", "").strip().casefold()
        if args.get("deterministic") and kind == "draw_state_machine" and label:
            if transition.setdefault((source, label), dest) != dest:
                raise ValueError("FSM has conflicting destinations for the same transition")

    def visit(start, directed):
        seen, queue = set(), [start]
        while queue:
            node = queue.pop()
            if node not in seen:
                seen.add(node)
                queue.extend(graph[node] if directed else graph[node] | reverse[node])
        return seen

    if kind == "draw_state_machine" and args.get("initial_state"):
        start = args["initial_state"]
        if start not in nodes or visit(start, True) != set(nodes):
            raise ValueError("FSM states must be reachable from the declared initial state")
    if kind == "draw_circuit" and args.get("topology") == "closed_loop":
        active = {node["id"] for node in args["nodes"] if node["kind"] != "ground"}
        # A two-terminal circuit can also have two different wires between the same pair.
        pins = defaultdict(set)
        for edge in edges:
            source, dest = edge["from_id"], edge["to_id"]
            if source in active and dest in active:
                pins[source].add(edge.get("from_pin"))
                pins[dest].add(edge.get("to_pin"))
        if (len(active) < 2 or any(len(pins[key]-{None}) < 2 for key in active)
                or not active <= visit(next(iter(active)), False)):
            raise ValueError("A closed circuit needs a connected return path through the component terminals")


def verify_division(signals, division):
    if not division:
        return
    named = {signal["label"]: signal["states"] for signal in signals}
    source, output = named[division["input"]], named[division["output"]]
    divisor = number(division["ratio"], 2, 32)
    if divisor != int(divisor):
        raise ValueError("Clock division ratio must be an integer")

    def rising(levels):
        return [i for i, (a, b) in enumerate(zip(levels, levels[1:]), 1) if a == 0 and b == 1]

    before, after = rising(source), rising(output)
    if any(edge not in before for edge in after):
        raise ValueError("Divided clock rising edges must align with input rising edges")
    if len(after) < 2 and len(before) >= 2*divisor:
        raise ValueError("Divided clock has too few rising edges for its declared ratio")
    if any(before.index(b)-before.index(a) != divisor for a, b in zip(after, after[1:])):
        raise ValueError("Waveforms do not show the declared clock division ratio")


def compile_diagram(action, frames):
    args = action.args
    base = identifier(args["id"])
    if action.surface == "overlay":
        frame = frames[args["capture_id"]]
        if "target" in args:
            a, b, c, d = frame.ground(args["target"])
            x, y, w, h = frame.region
            limits = bbox(tuple(min(1000, max(0, value)) for value in
                                ((a-x)*1000/w, (b-y)*1000/h, (c-x)*1000/w, (d-y)*1000/h)))
        else:
            limits = bbox(screen_box(args))
    else:
        limits = bbox(args["bbox"])
    left, top, right, bottom = limits
    actions = []

    def add(tool, name, box=None, **params):
        child_id = identifier(f"{base}-{name}")
        if box is not None:
            a, b, c, d = box
            params["bbox"] = [left+a*(right-left), top+b*(bottom-top),
                              left+c*(right-left), top+d*(bottom-top)]
        if action.surface == "overlay":
            params["capture_id"] = args["capture_id"]
        elif "page" in args:
            params["page"] = args["page"]
        actions.append(Action(tool, action.surface, {"id": child_id, **params}, action.duration,
                              action.anchor, min(1000, len(actions)*65)))
        return child_id

    if action.tool == "draw_timing_diagram":
        signals = args["signals"]
        if not isinstance(signals, list) or not 1 <= len(signals) <= 8:
            raise ValueError("Timing diagram needs one to eight signals")
        height = 1/len(signals)
        count = None
        for i, signal in enumerate(signals):
            levels = signal["states"]
            if not isinstance(levels, list) or not 2 <= len(levels) <= 80 or any(
                    type(level) not in (int, float) or level not in (0, 1) for level in levels):
                raise ValueError("Timing signal needs two to eighty samples")
            if count is None:
                count = len(levels)
            if count != len(levels):
                raise ValueError("Timing signals must use the same sample count")
            y = i*height
            add("write", f"label{i}", (.02, y+.10*height, .24, y+.90*height),
                text=string(signal["label"], 40))
            points = [[j*1000/count, (1-number(level, 0, 1))*1000] for j, level in enumerate(levels)]
            points.append([1000, points[-1][1]])
            add("draw_waveform", f"wave{i}", (.28, y+.23*height, .98, y+.77*height), points=points)
        verify_division(signals, args.get("division"))
    elif action.tool == "draw_function_graph":
        start, end = vector(args.get("domain", [-5, 5]), 2, -100, 100)
        if start >= end:
            raise ValueError("Graph domain must increase")
        function = args.get("function", "polynomial")
        if function == "polynomial":
            coefficients = args.get("coefficients", [0, 1])
            if not isinstance(coefficients, list) or not 1 <= len(coefficients) <= 6:
                raise ValueError("Polynomial needs one to six coefficients")
            coefficients = tuple(number(c, -100, 100) for c in coefficients)

            def evaluate(x):
                return sum(coefficient*x**i for i, coefficient in enumerate(coefficients))
        else:
            evaluate = {"sin": math.sin, "cos": math.cos, "abs": abs}.get(function)
            if evaluate is None:
                raise ValueError("Unsupported graph function")
        values = [evaluate(start+(end-start)*j/64) for j in range(65)]
        low, high = vector(args["range"], 2, -1e13, 1e13) if "range" in args else (min(values), max(values))
        if low > high:
            raise ValueError("Graph range must increase")
        span = high-low or 1
        points = [[j*1000/64, (high-y)*1000/span] for j, y in enumerate(values) if low <= y <= high]
        if len(points) < 2 or len(points) != len(values):
            raise ValueError("Graph range must contain the sampled function")
        # Axes at actual zero if it is in the range, at the edge otherwise.
        x0 = min(1, max(0, -start/(end-start)))
        y0 = min(1, max(0, high/span))
        px, py = .1+.82*x0, .08+.78*y0
        add("draw_shape", "x", (.1, py, .92, py), kind="arrow")
        add("draw_shape", "y", (px, .86, px, .08), kind="arrow")
        add("plot_graph", "curve", (.1, .08, .92, .86), points=points, color="blue")
        if args.get("label"):
            add("write", "label", (.1, .89, .92, .99), text=string(args["label"], 80))
    else:
        nodes, edges = args["nodes"], args["edges"]
        if not isinstance(nodes, list) or not 1 <= len(nodes) <= 20 or not isinstance(edges, list) or len(edges) > 36:
            raise ValueError("Diagram exceeds the node or connection limit")
        ids = [identifier(node["id"]) for node in nodes]
        if len(set(ids)) != len(ids):
            raise ValueError("Diagram has duplicate nodes")
        node_set = set(ids)
        ranks = dict.fromkeys(ids, 0)
        order = {key: i for i, key in enumerate(ids)}
        forward = defaultdict(list)
        for edge in edges:
            source, dest = identifier(edge["from_id"]), identifier(edge["to_id"])
            if source not in node_set or dest not in node_set:
                raise ValueError("Diagram connection references an unknown node")
            # Input order provides a stable cycle break for feedback paths.
            if order[source] < order[dest]:
                forward[source].append(dest)
        verify_topology(action.tool, args, ids, edges)
        for key in ids:
            for dest in forward[key]:
                ranks[dest] = min(4, max(ranks[dest], ranks[key]+1))
        columns = defaultdict(list)
        for node in nodes:
            columns[ranks[node["id"]]].append(node)
        vertical = args.get("layout", "vertical" if action.tool == "draw_flowchart" else "horizontal") == "vertical"
        aliases = {}
        default = {"draw_flowchart": "flow_node", "draw_state_machine": "fsm_state"}.get(action.tool)
        for column, group in sorted(columns.items()):
            stride = .96/(max(columns)+1)
            cell = .88/len(group)
            for j, node in enumerate(group):
                x, y = .02+column*stride, .06+j*cell
                box = (x+.10*stride, y+.17*cell, x+.78*stride, y+.72*cell)
                if vertical:
                    a, b, c, d = box
                    box = (b, a, d, c)
                kind = node.get("kind", default)
                if kind not in TERMINALS:
                    raise ValueError("Diagram contains an unknown component")
                aliases[node["id"]] = add("draw_component", node["id"], box,
                                           kind=kind, label=string(node.get("label", ""), 90))
        horizontal_flow = not vertical and action.tool == "draw_flowchart"
        for i, edge in enumerate(edges):
            add("connect", f"edge{i}", from_id=aliases[edge["from_id"]],
                to_id=aliases[edge["to_id"]], from_pin=edge.get("from_pin", "right" if horizontal_flow else "out"),
                to_pin=edge.get("to_pin", "left" if horizontal_flow else "in"),
                arrow=bool(default), label=string(edge.get("label", ""), 75))
    return tuple(actions)
