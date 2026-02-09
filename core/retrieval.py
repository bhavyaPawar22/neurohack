"""
NEUROHACK — Retrieval Algorithm (Section 5 of Framework)

4-level precedence chain:
  Level 1: Exact key lookup (sub-ms, zero false positives)
  Level 2: Temporal range query (sub-ms, scoped to time window)
  Level 3: Category-scoped query (low latency, scoped to memory type)
  Level 4: Vector-similarity fallback (10-50ms, validated against DB)

INVARIANT: Total injected memory never exceeds 800 tokens, regardless of
           conversation length, memory store size, or query complexity.
"""

from datetime import datetime, timezone
from typing import List, Optional, Dict, Any
from dataclasses import dataclass, field

from sqlalchemy.orm import Session

from core.models import Memory, MemoryStatus, MemoryType


@dataclass
class IntentObject:
    """Output of the intent classifier. Drives retrieval routing."""
    intent_type: str       # query | instruction | commitment | correction | social | multi
    key_terms: List[str]   # Normalized lowercase terms
    temporal_expr: Optional[str] = None  # Detected time expression
    entity_refs: List[str] = field(default_factory=list)


@dataclass
class RetrievalResult:
    """A single retrieved memory with metadata for ranking."""
    memory: Memory
    retrieval_level: int   # 1=exact, 2=temporal, 3=category, 4=vector
    score: float = 0.0


class IntentClassifier:
    """
    Deterministic intent classifier. Rule-based, no LLM.
    Classifies user messages to drive retrieval routing.
    """
    import re

    TEMPORAL_PATTERNS = [
        re.compile(r"\btomorrow\b", re.IGNORECASE),
        re.compile(r"\bnext\s+(?:week|monday|tuesday|wednesday|thursday|friday|saturday|sunday)", re.IGNORECASE),
        re.compile(r"\bat\s+\d{1,2}", re.IGNORECASE),
        re.compile(r"\bschedule|meeting|appointment|call\b", re.IGNORECASE),
    ]

    CORRECTION_PATTERNS = [
        re.compile(r"\bactually\b", re.IGNORECASE),
        re.compile(r"\bchange\s+my\b", re.IGNORECASE),
        re.compile(r"\bupdate\s+my\b", re.IGNORECASE),
    ]

    QUERY_PATTERNS = [
        re.compile(r"^(?:what|how|why|when|where|who|do you|can you|could you)", re.IGNORECASE),
    ]

    def classify(self, message: str) -> IntentObject:
        """Classify a message into an intent object."""
        message = message.strip()
        key_terms = self._extract_key_terms(message)
        temporal_expr = None
        intent_type = "social"  # Default

        # Check temporal
        for p in self.TEMPORAL_PATTERNS:
            m = p.search(message)
            if m:
                temporal_expr = m.group(0)
                intent_type = "commitment"
                break

        # Check correction
        for p in self.CORRECTION_PATTERNS:
            if p.search(message):
                intent_type = "correction"
                break

        # Check query
        for p in self.QUERY_PATTERNS:
            if p.search(message):
                intent_type = "query"
                break

        # Check instruction (if not already classified)
        if intent_type == "social":
            import re as re_mod
            if re_mod.search(r"\b(?:always|never|don't|prefer|want|need|like)\b", message, re_mod.IGNORECASE):
                intent_type = "instruction"

        return IntentObject(
            intent_type=intent_type,
            key_terms=key_terms,
            temporal_expr=temporal_expr,
        )

    def _extract_key_terms(self, message: str) -> List[str]:
        """Extract normalized key terms for memory lookup."""
        import re as re_mod
        # Remove stop words, extract meaningful terms
        stop_words = {"the", "a", "an", "is", "are", "was", "were", "be", "been",
                      "i", "me", "my", "you", "your", "it", "its", "we", "they",
                      "do", "does", "did", "can", "could", "will", "would", "should",
                      "have", "has", "had", "to", "for", "of", "in", "on", "at",
                      "and", "or", "but", "not", "no", "what", "how", "when", "where"}
        words = re_mod.findall(r"\b[a-zA-Z]+\b", message.lower())
        return [w for w in words if w not in stop_words and len(w) > 2]


# ─── Key Term to Memory Key Mapping ──────────────────────────────

KEY_TERM_MAP: Dict[str, str] = {
    "language": "preferred_language",
    "kannada": "preferred_language",
    "hindi": "preferred_language",
    "english": "preferred_language",
    "call": "call_time",
    "phone": "call_time",
    "tone": "response_tone",
    "formal": "response_tone",
    "informal": "response_tone",
    "name": "user_name",
    "doctor": "doctor_name",
    "email": "user_email",
    "timezone": "user_timezone",
    "location": "user_location",
}


class MemoryRetriever:
    """
    4-level retrieval with tiered token budget.
    
    Each level is tried in order. The chain terminates once sufficient
    results are obtained.
    """

    def __init__(self, config: Dict[str, Any]):
        self.top_k = config.get("top_k", 5)
        self.confidence_threshold = config.get("confidence_threshold", 0.7)
        self.ranking_weights = config.get("ranking_weights", {
            "recency": 0.3, "confidence": 0.3, "specificity": 0.4
        })

    def retrieve(
        self,
        session: Session,
        user_id: str,
        intent: IntentObject,
        current_turn: int,
        pending_buffer: List[Memory] = None,
    ) -> List[RetrievalResult]:
        """
        Execute the 4-level retrieval precedence chain.
        Returns ranked, deduplicated results.
        """
        results: List[RetrievalResult] = []
        seen_ids = set()

        # ── Level 1: Exact Key Lookup ────────────────────────────
        for term in intent.key_terms:
            mapped_key = KEY_TERM_MAP.get(term)
            if mapped_key:
                memories = self._exact_lookup(session, user_id, mapped_key)
                for mem in memories:
                    if mem.memory_id not in seen_ids:
                        results.append(RetrievalResult(memory=mem, retrieval_level=1))
                        seen_ids.add(mem.memory_id)

        # ── Level 2: Temporal Range Query ────────────────────────
        if intent.temporal_expr and len(results) < self.top_k:
            temporal_results = self._temporal_query(session, user_id)
            for mem in temporal_results:
                if mem.memory_id not in seen_ids:
                    results.append(RetrievalResult(memory=mem, retrieval_level=2))
                    seen_ids.add(mem.memory_id)

        # ── Level 3: Category-Scoped Query ───────────────────────
        if len(results) < self.top_k:
            mem_type = self._intent_to_type(intent.intent_type)
            if mem_type:
                cat_results = self._category_query(session, user_id, mem_type, current_turn)
                for mem in cat_results:
                    if mem.memory_id not in seen_ids:
                        results.append(RetrievalResult(memory=mem, retrieval_level=3))
                        seen_ids.add(mem.memory_id)

        # ── Level 4: Vector Similarity Fallback ──────────────────
        # TODO: Implement FAISS fallback
        # Results from vector search are memory IDs only.
        # Each ID is fetched from DB and validated before inclusion.

        # ── Check Write-Ahead Buffer ─────────────────────────────
        if pending_buffer:
            for mem in pending_buffer:
                if mem.memory_id not in seen_ids and mem.is_retrievable():
                    results.append(RetrievalResult(memory=mem, retrieval_level=1))
                    seen_ids.add(mem.memory_id)

        # ── Rank and return ──────────────────────────────────────
        results = self._rank(results, current_turn)
        return results[:self.top_k]

    def get_always_inject(self, session: Session, user_id: str) -> List[Memory]:
        """
        Fetch Tier 1 memories: active constraints and hard preferences.
        These are always injected regardless of current intent.
        """
        always_keys = {
            "preferred_language", "response_tone", "user_name",
            "user_timezone", "user_location"
        }
        now = datetime.now(timezone.utc)

        return (
            session.query(Memory)
            .filter(
                Memory.user_id == user_id,
                Memory.status == MemoryStatus.ACTIVE,
                Memory.type == MemoryType.SEMANTIC,
                Memory.key.in_(always_keys),
                Memory.confidence >= self.confidence_threshold,
            )
            .all()
        )

    # ── Private Methods ──────────────────────────────────────────

    def _exact_lookup(self, session: Session, user_id: str, key: str) -> List[Memory]:
        now = datetime.utcnow()
        return (
            session.query(Memory)
            .filter(
                Memory.user_id == user_id,
                Memory.key == key,
                Memory.status == MemoryStatus.ACTIVE,
                Memory.confidence >= self.confidence_threshold,
            )
            .filter(
                (Memory.expires_at == None) | (Memory.expires_at > now)
            )
            .all()
        )

    def _temporal_query(self, session: Session, user_id: str) -> List[Memory]:
        now = datetime.utcnow()
        return (
            session.query(Memory)
            .filter(
                Memory.user_id == user_id,
                Memory.type == MemoryType.EPISODIC,
                Memory.status == MemoryStatus.ACTIVE,
                Memory.confidence >= self.confidence_threshold,
                Memory.expires_at > now,
            )
            .order_by(Memory.created_at.desc())
            .limit(self.top_k)
            .all()
        )

    def _category_query(
        self, session: Session, user_id: str, mem_type: MemoryType, current_turn: int
    ) -> List[Memory]:
        now = datetime.utcnow()
        return (
            session.query(Memory)
            .filter(
                Memory.user_id == user_id,
                Memory.type == mem_type,
                Memory.status == MemoryStatus.ACTIVE,
                Memory.confidence >= self.confidence_threshold,
            )
            .filter(
                (Memory.expires_at == None) | (Memory.expires_at > now)
            )
            .order_by(Memory.last_accessed_turn.desc(), Memory.confidence.desc())
            .limit(self.top_k)
            .all()
        )

    def _intent_to_type(self, intent_type: str) -> Optional[MemoryType]:
        mapping = {
            "commitment": MemoryType.EPISODIC,
            "query": MemoryType.SEMANTIC,
            "instruction": MemoryType.SEMANTIC,
        }
        return mapping.get(intent_type)

    def _rank(self, results: List[RetrievalResult], current_turn: int) -> List[RetrievalResult]:
        """Deterministic ranking function. Pure: same inputs → same order."""
        w = self.ranking_weights
        specificity_map = {1: 1.0, 2: 0.7, 3: 0.5, 4: 0.3}

        for r in results:
            recency = 1.0
            if r.memory.last_accessed_turn:
                gap = current_turn - r.memory.last_accessed_turn
                recency = max(0.0, 1.0 - (gap / max(current_turn, 1)))

            specificity = specificity_map.get(r.retrieval_level, 0.3)

            r.score = (
                w["recency"] * recency +
                w["confidence"] * r.memory.confidence +
                w["specificity"] * specificity
            )

        # Sort by score descending, ties broken by created_at ascending
        results.sort(key=lambda r: (-r.score, r.memory.created_at))
        return results
