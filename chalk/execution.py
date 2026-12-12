"""Record expected teaching actions separately from their actual scene outcomes."""

from dataclasses import dataclass


@dataclass(frozen=True)
class ExecutionOutcome:
    status: str
    reason: str = ""
    evidence: tuple | None = None


class VisualExecution:
    def __init__(self):
        self.expected = {}
        self.outcomes = {}
        self.plan_issues = 0

    @staticmethod
    def key(action):
        return action.surface, action.tool, action.args.get("id")

    def expect(self, segment):
        for action in segment.actions:
            if action.tool != "set_surface":
                self.expected[self.key(action)] = action

    def report(self, action, outcome):
        key = self.key(action)
        self.expected.setdefault(key, action)
        self.outcomes[key] = outcome
        if action.tool == "erase" and outcome.status == "committed" and outcome.evidence:
            canvas, erased = outcome.evidence
            for candidate, value in list(self.outcomes.items()):
                if candidate != key and value.evidence:
                    other_canvas, other = value.evidence
                    if canvas is other_canvas and (other.id == erased.id or erased.id in other.ends[::2]):
                        self.outcomes[candidate] = ExecutionOutcome("committed")

    def verify_scene(self):
        edits = {key: value.evidence for key, value in self.outcomes.items()
                 if key[1] == "transform" and value.status == "committed" and value.evidence}
        for key, outcome in list(self.outcomes.items()):
            if outcome.status != "committed" or not outcome.evidence or key[1] in ("erase", "animate"):
                continue
            canvas, expected = outcome.evidence
            if canvas.overlay or expected.focus:
                continue
            actual = canvas.scene.objects.get(expected.id)
            reference = next((obj for layer, obj in edits.values() if layer is canvas and obj.id == expected.id),
                             expected)
            if (actual is None or (actual.kind, actual.label, actual.ends) != (
                    reference.kind, reference.label, reference.ends)
                    or any(node not in canvas.scene.objects for node in reference.ends[::2])):
                self.outcomes[key] = ExecutionOutcome("failed", "scene_incomplete")

    def missing(self):
        return [(action, self.outcomes.get(key, ExecutionOutcome("failed", "never_committed")))
                for key, action in self.expected.items()
                if self.outcomes.get(key, ExecutionOutcome("failed")).status != "committed"]

    def notice(self):
        missed = len(self.missing())+self.plan_issues
        if not missed:
            return ""
        if any(value.status == "committed" for value in self.outcomes.values()):
            return f"Visual explanation is partial. {missed} planned action(s) could not be completed."
        return "Chalk couldn’t complete the requested visual explanation."

    def status(self):
        if self.missing() or self.plan_issues:
            return "partial" if any(outcome.status == "committed" for outcome in self.outcomes.values()) else "failed"
        return "complete" if self.expected else "no_visual"
