"""Iterative Tarjan SCC cycle detector and length-normalized BIO-constrained beam decoder."""

from __future__ import annotations

import math
from typing import Sequence

from ceramic_tile_query.tile_alias_lattice.contracts import (
    AliasCycleError,
    AliasRule,
    CycleReport,
    RewriteHypothesis,
)

SLOT_ORDER: tuple[str, ...] = ("BODY", "FINISH", "ABSORPTION", "SLIP", "ZONE")
ALLOWED_SLOTS = set(SLOT_ORDER)


def detect_alias_cycles(rules: Sequence[AliasRule]) -> CycleReport:
    """Run iterative Tarjan SCC on directed alias graph to catch self-loops and cycles."""
    adj: dict[str, list[str]] = {}
    nodes: set[str] = set()
    self_loops: list[str] = []

    for rule in rules:
        nodes.add(rule.src)
        nodes.add(rule.dst)
        adj.setdefault(rule.src, []).append(rule.dst)
        adj.setdefault(rule.dst, [])
        if rule.src == rule.dst and rule.src not in self_loops:
            self_loops.append(rule.src)

    index_counter = 0
    indices: dict[str, int] = {}
    lowlink: dict[str, int] = {}
    on_stack: set[str] = set()
    tarjan_stack: list[str] = []
    sccs: list[list[str]] = []

    for start in sorted(nodes):
        if start in indices:
            continue
        call_stack: list[tuple[str, int]] = [(start, 0)]
        indices[start] = index_counter
        lowlink[start] = index_counter
        index_counter += 1
        tarjan_stack.append(start)
        on_stack.add(start)

        while call_stack:
            v, edge_idx = call_stack[-1]
            neighbors = adj.get(v, [])
            if edge_idx < len(neighbors):
                call_stack[-1] = (v, edge_idx + 1)
                w = neighbors[edge_idx]
                if w not in indices:
                    indices[w] = index_counter
                    lowlink[w] = index_counter
                    index_counter += 1
                    tarjan_stack.append(w)
                    on_stack.add(w)
                    call_stack.append((w, 0))
                elif w in on_stack:
                    lowlink[v] = min(lowlink[v], indices[w])
            else:
                call_stack.pop()
                if call_stack:
                    parent = call_stack[-1][0]
                    lowlink[parent] = min(lowlink[parent], lowlink[v])
                if lowlink[v] == indices[v]:
                    comp: list[str] = []
                    while True:
                        w = tarjan_stack.pop()
                        on_stack.remove(w)
                        comp.append(w)
                        if w == v:
                            break
                    sccs.append(comp)

    cycles: list[tuple[str, ...]] = []
    for comp in sccs:
        if len(comp) > 1:
            ordered = _extract_cycle_path(comp, adj)
            cycles.append(tuple(ordered))
    for loop_node in sorted(self_loops):
        cycles.append((loop_node, loop_node))

    return CycleReport(
        has_cycle=bool(cycles),
        scc_count=len(sccs),
        cycles=tuple(cycles),
        self_loops=tuple(sorted(self_loops)),
    )


def _extract_cycle_path(component: list[str], adj: dict[str, list[str]]) -> list[str]:
    """Trace an explicit closed cycle path within an SCC."""
    comp_set = set(component)
    start = sorted(component)[0]
    visited: set[str] = set()
    parent: dict[str, str] = {}
    stack = [start]
    while stack:
        cur = stack.pop()
        if cur in visited:
            continue
        visited.add(cur)
        for nxt in adj.get(cur, []):
            if nxt not in comp_set:
                continue
            if nxt == start:
                path = [start, cur]
                trace = cur
                while trace in parent and parent[trace] != start:
                    trace = parent[trace]
                    path.append(trace)
                path.append(start)
                path.reverse()
                return path
            if nxt not in visited:
                parent[nxt] = cur
                stack.append(nxt)
    return sorted(component) + [sorted(component)[0]]


def is_valid_bio_sequence(tags: Sequence[str]) -> bool:
    """Enforce legal BIO transition constraints (forbid O -> I-X or B-X -> I-Y when X != Y)."""
    prev = "O"
    for tag in tags:
        if tag == "O":
            prev = tag
            continue
        if "-" not in tag:
            return False
        prefix, slot = tag.split("-", 1)
        if slot not in ALLOWED_SLOTS:
            return False
        if prefix == "B":
            prev = tag
            continue
        if prefix == "I":
            if prev == "O":
                return False
            _, prev_slot = prev.split("-", 1)
            if prev_slot != slot:
                return False
            prev = tag
            continue
        return False
    return True


def compile_acyclic_lattice(rules: Sequence[AliasRule]) -> dict[str, list[AliasRule]]:
    """Verify acyclicity via Tarjan SCC and group outgoing rewrite edges by source term."""
    report = detect_alias_cycles(rules)
    if report.has_cycle:
        raise AliasCycleError(report.cycles)
    grouped: dict[str, list[AliasRule]] = {}
    for rule in rules:
        grouped.setdefault(rule.src, []).append(rule)
    for src in grouped:
        grouped[src].sort(key=lambda r: (-r.weight, r.dst))
    return grouped


def wu_length_penalty(length: int, alpha: float = 0.65) -> float:
    """Wu et al. length normalization factor ((5 + L) / 6)^alpha."""
    return ((5.0 + max(1, length)) / 6.0) ** alpha


def decode_rewrite_beam(
    query_terms: Sequence[tuple[str, str, str]],
    compiled_lattice: dict[str, list[AliasRule]],
    beam_width: int = 5,
    length_alpha: float = 0.65,
    max_ngram_repeat: int = 1,
) -> list[RewriteHypothesis]:
    """Decode standard ceramic equivalence hypotheses with bounded beam search.

    Args:
        query_terms: sequence of (surface_text, inferred_slot, fallback_canonical).
        compiled_lattice: acyclic alias rewrite map src -> sorted[AliasRule].
    """
    if not query_terms:
        empty_hyp = RewriteHypothesis(
            canonical_tokens=(),
            bio_tags=(),
            slot_assignments={},
            raw_log_score=-10.0,
            length_normalized_score=-10.0,
            equivalence_expression="UNSPECIFIED",
            valid_transitions=True,
        )
        return [empty_hyp]

    # State: (tokens, tags, slots_dict, raw_log_score, token_counts)
    beam: list[tuple[tuple[str, ...], tuple[str, ...], dict[str, str], float, dict[str, int]]] = [
        ((), (), {}, 0.0, {})
    ]

    for surface, fallback_slot, fallback_canonical in query_terms:
        candidates_for_step: list[tuple[str, str, float]] = []
        rules = compiled_lattice.get(surface, [])
        if rules:
            for r in rules[:3]:
                log_w = math.log(max(1e-6, min(0.9999, r.weight)))
                candidates_for_step.append((r.dst, r.slot, log_w))
        # Always keep direct canonical fallback with mild backoff penalty
        fallback_log = math.log(0.78 if not rules else 0.55)
        slot_norm = fallback_slot if fallback_slot in ALLOWED_SLOTS else "FINISH"
        if not any(c[0] == fallback_canonical and c[1] == slot_norm for c in candidates_for_step):
            candidates_for_step.append((fallback_canonical, slot_norm, fallback_log))

        next_beam: list[tuple[tuple[str, ...], tuple[str, ...], dict[str, str], float, dict[str, int]]] = []
        for tokens, tags, slots, score, counts in beam:
            for cand_tok, cand_slot, step_log in candidates_for_step:
                # Enforce n-gram repeat blocking
                prev_count = counts.get(cand_tok, 0)
                if prev_count >= max_ngram_repeat:
                    continue
                # Transition mask: avoid overwriting distinct conflicting slot values unless same canonical
                existing_slot_val = slots.get(cand_slot)
                if existing_slot_val is not None and existing_slot_val != cand_tok:
                    continue
                tag = f"I-{cand_slot}" if (tags and tags[-1].endswith(f"-{cand_slot}")) else f"B-{cand_slot}"
                new_tags = tags + (tag,)
                if not is_valid_bio_sequence(new_tags):
                    continue
                new_tokens = tokens + (cand_tok,)
                new_slots = dict(slots)
                new_slots[cand_slot] = cand_tok
                new_counts = dict(counts)
                new_counts[cand_tok] = prev_count + 1
                # Reward multi-slot coverage mildly so beam does not truncate informative constraints
                coverage_bonus = 0.25 if existing_slot_val is None else 0.0
                next_beam.append((new_tokens, new_tags, new_slots, score + step_log + coverage_bonus, new_counts))

        if not next_beam:
            # Keep previous beam states with O-skip if all transitions blocked
            next_beam = beam
        next_beam.sort(
            key=lambda st: st[3] / wu_length_penalty(len(st[0]), length_alpha),
            reverse=True,
        )
        beam = next_beam[: max(1, beam_width)]

    hypotheses: list[RewriteHypothesis] = []
    seen_exprs: set[str] = set()
    for tokens, tags, slots, raw_score, _ in beam:
        norm_score = raw_score / wu_length_penalty(len(tokens), length_alpha)
        ordered_parts = [f"{s}={slots[s]}" for s in SLOT_ORDER if s in slots]
        equiv_expr = " & ".join(ordered_parts) if ordered_parts else "UNSPECIFIED"
        if equiv_expr in seen_exprs:
            continue
        seen_exprs.add(equiv_expr)
        hypotheses.append(
            RewriteHypothesis(
                canonical_tokens=tokens,
                bio_tags=tags,
                slot_assignments=slots,
                raw_log_score=raw_score,
                length_normalized_score=norm_score,
                equivalence_expression=equiv_expr,
                valid_transitions=is_valid_bio_sequence(tags),
            )
        )

    hypotheses.sort(key=lambda h: h.length_normalized_score, reverse=True)
    return hypotheses
