"""English teaching content for the two live TAPGuard Guided Demo tours.

This module contains narrative and navigation metadata, never recorded verdicts.
Every displayed result is supplied by the real analysis services.
"""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class DemoStep:
    id: str
    label: str
    title: str
    prompt: str


@dataclass(frozen=True)
class DemoTour:
    id: str
    label: str
    preset: str
    description: str
    questions: tuple[str, str, str]
    steps: tuple[DemoStep, ...]


TOURS: dict[str, DemoTour] = {
    "hermes": DemoTour(
        id="hermes",
        label="Hermes · shared approval route",
        preset="Hermes · shared route (unsafe)",
        description=("Follow two concurrent sessions through a shared routing model, "
                     "a counterexample, an adversarial game and a checked ordering repair."),
        questions=("Can an unsafe execution happen?", "Can an agent coalition force it?",
                   "Can ordering repair it without losing completion?"),
        steps=(
            DemoStep("workflow", "Workflow", "A shared route, two concurrent sessions",
                     "Inspect the actors, actions and prerequisites before running the checker."),
            DemoStep("verification", "Verification", "Can an unsafe execution happen?",
                     "Compare the listed order with all interleavings of the finite model."),
            DemoStep("counterexample", "Counterexample", "Find the value used by the critical action",
                     "Replay the engine's witness. Event order matters even when timestamps are equal."),
            DemoStep("coalition", "Coalition", "Can session-B force the violation?",
                     "Ask the original game solver about the selected coalition under the paper's idle semantics."),
            DemoStep("repair", "Ordering repair", "Add an ordering constraint",
                     "Search for one added prerequisite that preserves the original all-actions goal."),
            DemoStep("recheck", "Recheck & compare", "Recheck the repaired model independently",
                     "Keep the original result and check a separate model containing the selected prerequisite."),
            DemoStep("evidence", "Evidence", "Keep the evidence and its scope together",
                     "Export the actual models, settings and results from this live demo session."),
        ),
    ),
    "e7b": DemoTour(
        id="e7b",
        label="E7b · scheduling, monitoring and guided repair",
        preset="Guided repair · E7b workflow 7",
        description=("Compare a scheduling policy and a pre-effect monitor with a "
                     "counterexample-guided ordering repair of the time-dependent E7b model."),
        questions=("What changes under one scheduling policy?", "When must a monitor refuse work?",
                   "What does a checked ordering repair cost?"),
        steps=(
            DemoStep("workflow", "Workflow", "A time-dependent multi-agent workflow",
                     "Inspect the action dependencies and model delays of the curated E7b case."),
            DemoStep("verification", "Verification", "Check the full finite model",
                     "Use exhaustive verification as the reference for the scheduler and repair comparisons."),
            DemoStep("schedule", "Schedule & monitor", "Compare scheduling and pre-effect refusal",
                     "Calculate one super-step execution and the monitor's refusal probability under a uniform scheduler."),
            DemoStep("counterexample", "Counterexample", "Explain the unsafe execution",
                     "Read the original witness and inspect the exact state changes at its critical event."),
            DemoStep("repair", "Guided repair", "Search for a checked ordering repair",
                     "Run the E7b heuristic, inspect its added prerequisites, then independently recheck the selected model."),
            DemoStep("recheck", "Recheck & compare", "Compare safety, completion and model cost",
                     "Verify the repaired model and calculate how its schedule and monitor refusal change."),
            DemoStep("evidence", "Evidence", "Export a reproducible comparison",
                     "Save both models and all calculated results, including the repair's explicit scope."),
        ),
    ),
}

SESSION_VERSION = 3


def get_tour(tour_id: str) -> DemoTour:
    try:
        return TOURS[tour_id]
    except KeyError as exc:
        raise ValueError(f"Unknown Guided Demo tour: {tour_id!r}") from exc
