"""
NEUROHACK — LLM Structurer (Section 3.2 of Framework)

Called ONLY after the rule gate fires. The LLM's sole job is to extract
the already-identified information into the memory schema.

The LLM does NOT decide importance — that decision was made by the gate.
If the LLM returns malformed output, the attempt goes to the dead-letter queue.

INVARIANT: The LLM is invoked only after the gate fires, and only for
           structuring, never for classification.
"""

import json
from dataclasses import dataclass
from typing import Optional, List


@dataclass
class StructuredMemory:
    """Output of the LLM structuring step."""
    type: str              # "semantic" or "episodic"
    key: str               # Normalized key (lowercase, underscore-separated)
    value: str             # Concise factual content (max 500 chars)
    confidence: float      # 0.0 to 1.0
    temporal_expression: Optional[str] = None  # Raw time expr if any
    is_correction: bool = False  # Triggers supersession if True


STRUCTURING_PROMPT = """You are a memory extraction engine. Your ONLY job is to convert
a user message into a structured memory record.

The message has already been classified as memory-worthy. Do NOT judge importance.
Extract the information into this exact JSON format:

{{
    "type": "semantic" or "episodic",
    "key": "lowercase_underscore_key (e.g. preferred_language, call_time, doctor_name)",
    "value": "concise factual value (max 500 chars, no raw conversation text)",
    "confidence": 0.0 to 1.0,
    "temporal_expression": "raw time expression if any, else null",
    "is_correction": true/false (true if user is correcting prior info)
}}

Rules:
- key must be normalized: lowercase, underscores, no spaces
- value must be factual and concise, not a quote of the message
- confidence: 1.0 = explicit clear statement, 0.7-0.9 = clear but needs context, <0.7 = ambiguous
- temporal_expression: extract the raw time phrase ("tomorrow after 11 AM") for separate resolution
- is_correction: true ONLY if the user explicitly corrects prior info ("actually", "no it's", "change my")

Matched rules: {matched_rules}
User message: {message}

Respond with ONLY the JSON object. No explanation. No markdown."""


class MemoryStructurer:
    """
    Structures gate-approved messages into memory schema using an LLM.
    
    The LLM is a formatting tool here, not a decision-maker.
    """

    def __init__(self, llm_client):
        """
        Args:
            llm_client: Any LLM client with a .complete(prompt) -> str method.
        """
        self.llm = llm_client

    def structure(self, message: str, matched_rules: List[str]) -> Optional[StructuredMemory]:
        """
        Convert a gate-approved message into a StructuredMemory.
        
        Returns None if the LLM output is malformed (caller routes to dead-letter).
        """
        prompt = STRUCTURING_PROMPT.format(
            matched_rules=", ".join(matched_rules),
            message=message
        )

        try:
            raw_output = self.llm.complete(prompt)

            # Strip markdown fences if present
            cleaned = raw_output.strip()
            if cleaned.startswith("```"):
                cleaned = cleaned.split("\n", 1)[1]
                cleaned = cleaned.rsplit("```", 1)[0]
            cleaned = cleaned.strip()

            parsed = json.loads(cleaned)

            # Validate required fields
            required = ["type", "key", "value", "confidence"]
            for field in required:
                if field not in parsed:
                    return None

            # Validate ranges
            if parsed["type"] not in ("semantic", "episodic"):
                return None
            if not (0.0 <= parsed["confidence"] <= 1.0):
                return None
            if len(parsed["value"]) > 500:
                parsed["value"] = parsed["value"][:500]

            # Normalize key
            parsed["key"] = parsed["key"].lower().replace(" ", "_").strip("_")

            return StructuredMemory(
                type=parsed["type"],
                key=parsed["key"],
                value=parsed["value"],
                confidence=parsed["confidence"],
                temporal_expression=parsed.get("temporal_expression"),
                is_correction=parsed.get("is_correction", False)
            )

        except (json.JSONDecodeError, KeyError, TypeError, ValueError):
            return None  # Caller sends to dead-letter queue
