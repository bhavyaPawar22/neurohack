"""
NEUROHACK — Write Path (Section 1.1.2 of Framework)

Asynchronous memory extraction pipeline. Does NOT block response delivery.

Step A: Rule Gate (deterministic, no LLM)
Step B: LLM Structuring (only if gate fired)
Step C: Temporal Resolution
Step D: Conflict Check
Step E: Database Write + Buffer
Step F: Vector Index Update (post-commit)
"""

from typing import Optional
from dataclasses import dataclass

from sqlalchemy.orm import Session

from core.rule_gate import evaluate_gate, GateResult
from core.structurer import MemoryStructurer, StructuredMemory
from core.temporal import TemporalResolver
from core.conflict import ConflictHandler, ConflictResolution
from core.buffer import WriteAheadBuffer
from core.dead_letter import DeadLetterQueue
from core.models import Memory, FailureStage


@dataclass
class WriteResult:
    """Output of the write path."""
    gate_fired: bool
    matched_rules: list
    resolution: Optional[ConflictResolution] = None
    memory: Optional[Memory] = None
    dead_lettered: bool = False
    error: Optional[str] = None


class WritePath:
    """
    Orchestrates asynchronous memory extraction.
    
    Each step is independent and failure at any step routes
    to the dead-letter queue instead of silent loss.
    """

    def __init__(
        self,
        structurer: MemoryStructurer,
        temporal_resolver: TemporalResolver,
        conflict_handler: ConflictHandler,
        buffer: WriteAheadBuffer,
        dead_letter: DeadLetterQueue,
    ):
        self.structurer = structurer
        self.resolver = temporal_resolver
        self.conflict = conflict_handler
        self.buffer = buffer
        self.dead_letter = dead_letter

    def process(
        self,
        session: Session,
        user_id: str,
        message: str,
        turn_number: int,
    ) -> WriteResult:
        """
        Process a user message through the memory write pipeline.
        """
        # ── Step A: Deterministic Rule Gate ───────────────────────
        gate_result = evaluate_gate(message)

        if not gate_result.fired:
            return WriteResult(gate_fired=False, matched_rules=[])

        # ── Step B: LLM Structuring ──────────────────────────────
        structured = self.structurer.structure(message, gate_result.matched_rules)

        if structured is None:
            # Malformed LLM output → dead-letter
            self.dead_letter.log_failure(
                session, user_id, turn_number, message,
                FailureStage.STRUCTURING, "LLM returned malformed output"
            )
            return WriteResult(
                gate_fired=True,
                matched_rules=gate_result.matched_rules,
                dead_lettered=True,
                error="Structuring failed"
            )

        # ── Step C: Temporal Resolution ──────────────────────────
        if structured.temporal_expression:
            resolved_time, expires_at, needs_clarification = self.resolver.resolve(
                structured.temporal_expression
            )

            if resolved_time is None and not needs_clarification:
                self.dead_letter.log_failure(
                    session, user_id, turn_number, message,
                    FailureStage.TEMPORAL, f"Cannot resolve: {structured.temporal_expression}"
                )
                return WriteResult(
                    gate_fired=True,
                    matched_rules=gate_result.matched_rules,
                    dead_lettered=True,
                    error="Temporal resolution failed"
                )
        else:
            resolved_time = None
            expires_at = None

        # ── Step D: Conflict Check + Step E: DB Write ────────────
        try:
            resolution, memory = self.conflict.check_and_resolve(
                session, user_id, structured, turn_number,
                extraction_rule=gate_result.matched_rules[0]
            )

            # Set temporal fields if episodic
            if memory and expires_at:
                memory.expires_at = expires_at
                if self.resolver.timezone_known:
                    memory.timezone_context = str(self.resolver.tz)
                session.commit()

            # ── Add to write-ahead buffer ────────────────────────
            if memory and resolution != ConflictResolution.DUPLICATE:
                self.buffer.add(memory, turn_number)

            # ── Step F: Vector index (TODO) ──────────────────────
            # Compute embedding and insert AFTER DB commit succeeds

            return WriteResult(
                gate_fired=True,
                matched_rules=gate_result.matched_rules,
                resolution=resolution,
                memory=memory,
            )

        except Exception as e:
            session.rollback()
            self.dead_letter.log_failure(
                session, user_id, turn_number, message,
                FailureStage.DB_WRITE, str(e),
                partial_record={
                    "type": structured.type,
                    "key": structured.key,
                    "value": structured.value,
                }
            )
            return WriteResult(
                gate_fired=True,
                matched_rules=gate_result.matched_rules,
                dead_lettered=True,
                error=str(e)
            )
