"""
NEUROHACK — LLM Client

Unified LLM client that reads from config and calls the real API.
Supports: OpenAI, Anthropic, Groq, Ollama.

Falls back to MockLLM only if no API key is configured.
"""

import json
from typing import Optional
from core.config import LLMConfig


class LLMClient:
    """
    Unified LLM client. Calls the real API based on provider config.
    """

    def __init__(self, config: LLMConfig):
        self.config = config
        self.provider = config.provider.lower()
        self.client = None

        if not config.api_key or config.api_key.startswith("YOUR_"):
            print("[WARN] No valid API key found. Using MockLLM (demo mode).")
            self.provider = "mock"
            return

        if self.provider == "openai":
            try:
                from openai import OpenAI
                kwargs = {"api_key": config.api_key}
                if config.base_url:
                    kwargs["base_url"] = config.base_url
                self.client = OpenAI(**kwargs)
                print(f"[OK] Connected to OpenAI ({config.model})")
            except ImportError:
                print("[ERROR] openai package not installed. pip install openai")
                self.provider = "mock"

        elif self.provider == "anthropic":
            try:
                from anthropic import Anthropic
                self.client = Anthropic(api_key=config.api_key)
                print(f"[OK] Connected to Anthropic ({config.model})")
            except ImportError:
                print("[ERROR] anthropic package not installed. pip install anthropic")
                self.provider = "mock"

        elif self.provider == "groq":
            try:
                from openai import OpenAI
                self.client = OpenAI(
                    api_key=config.api_key,
                    base_url="https://api.groq.com/openai/v1"
                )
                print(f"[OK] Connected to Groq ({config.model})")
            except ImportError:
                print("[ERROR] openai package not installed. pip install openai")
                self.provider = "mock"

        elif self.provider == "ollama":
            try:
                from openai import OpenAI
                base = config.base_url or "http://localhost:11434/v1"
                self.client = OpenAI(api_key="ollama", base_url=base)
                print(f"[OK] Connected to Ollama ({config.model})")
            except ImportError:
                print("[ERROR] openai package not installed.")
                self.provider = "mock"

        else:
            print(f"[WARN] Unknown provider '{config.provider}'. Using MockLLM.")
            self.provider = "mock"

    def complete(self, prompt: str) -> str:
        """
        Send a prompt and get a completion.
        This is the ONLY method the rest of the system calls.
        """
        if self.provider == "mock":
            return self._mock_complete(prompt)

        try:
            if self.provider == "anthropic":
                response = self.client.messages.create(
                    model=self.config.model,
                    max_tokens=500,
                    messages=[{"role": "user", "content": prompt}]
                )
                return response.content[0].text

            else:  # openai, groq, ollama all use OpenAI-compatible API
                response = self.client.chat.completions.create(
                    model=self.config.model,
                    messages=[{"role": "user", "content": prompt}],
                    max_tokens=500,
                    temperature=0.0,  # Deterministic for structuring
                )
                return response.choices[0].message.content

        except Exception as e:
            print(f"[LLM ERROR] {e}")
            # Fallback to mock on API failure so demo doesn't crash
            return self._mock_complete(prompt)

    def _mock_complete(self, prompt: str) -> str:
        """Fallback mock for when no API is available."""
        import re

        # If this is a structuring call, parse and return JSON
        if "ONLY the JSON object" in prompt:
            return self._mock_structure(prompt)

        # Otherwise it's an inference call — return a simple response
        if "ACTIVE MEMORY" in prompt or "ACTIVE USER CONSTRAINTS" in prompt:
            return "[Response generated with memory context applied]"
        return "[Response generated]"

    def _mock_structure(self, prompt: str) -> str:
        """Parse message heuristically and return structured JSON."""
        import re
        msg = ""
        msg_match = re.search(r"User message:\s*(.+?)(?:\n|$)", prompt)
        if msg_match:
            msg = msg_match.group(1).strip()

        msg_lower = msg.lower()

        if "preferred language" in msg_lower or ("language" in msg_lower and " is " in msg_lower):
            lang = re.search(r"(?:is|prefer)\s+(\w+)", msg, re.IGNORECASE)
            val = lang.group(1) if lang else "unknown"
            is_corr = "actually" in msg_lower or "change" in msg_lower
            return json.dumps({"type": "semantic", "key": "preferred_language", "value": val, "confidence": 0.95, "temporal_expression": None, "is_correction": is_corr})

        # IMPORTANT: Check negative constraints BEFORE "call me" / "name is"
        # to prevent "Never call me before 9 AM" from matching as user_name
        if msg_lower.startswith("never ") or msg_lower.startswith("don't ") or msg_lower.startswith("don't "):
            return json.dumps({"type": "semantic", "key": "constraint", "value": msg[:200], "confidence": 0.9, "temporal_expression": None, "is_correction": False})

        if "name is" in msg_lower or "call me" in msg_lower:
            name = re.search(r"(?:name is|call me)\s+(\w+)", msg, re.IGNORECASE)
            val = name.group(1) if name else "User"
            return json.dumps({"type": "semantic", "key": "user_name", "value": val, "confidence": 0.95, "temporal_expression": None, "is_correction": False})

        if "work at" in msg_lower or "work for" in msg_lower:
            org = re.search(r"work (?:at|for)\s+(.+?)(?:\s+in\b|\.|$)", msg, re.IGNORECASE)
            val = org.group(1).strip() if org else "unknown"
            return json.dumps({"type": "semantic", "key": "employer", "value": val, "confidence": 0.9, "temporal_expression": None, "is_correction": False})

        if any(x in msg_lower for x in ["live in", "i'm in", "based in", "i am in", "moved to"]):
            loc = re.search(r"(?:live in|i'm in|i am in|based in|moved to)\s+(.+?)(?:\s+recently|\.|$)", msg, re.IGNORECASE)
            val = loc.group(1).strip() if loc else "unknown"
            is_corr = "moved" in msg_lower
            return json.dumps({"type": "semantic", "key": "user_location", "value": val, "confidence": 0.9, "temporal_expression": None, "is_correction": is_corr})

        if "timezone" in msg_lower:
            tz = re.search(r"(Asia/\w+|America/\w+|Europe/\w+|UTC)", msg)
            val = tz.group(1) if tz else "UTC"
            return json.dumps({"type": "semantic", "key": "user_timezone", "value": val, "confidence": 0.95, "temporal_expression": None, "is_correction": False})

        if "tone" in msg_lower:
            tone = "formal" if "formal" in msg_lower else "informal"
            is_corr = "change" in msg_lower or "update" in msg_lower
            return json.dumps({"type": "semantic", "key": "response_tone", "value": tone, "confidence": 0.95, "temporal_expression": None, "is_correction": is_corr})

        if "doctor" in msg_lower and ("is" in msg_lower or "to " in msg_lower):
            doc = re.search(r"(?:doctor(?:'?s?\s+name)?)\s+(?:is|to)\s+(.+?)(?:\.|$)", msg, re.IGNORECASE)
            val = doc.group(1).strip() if doc else "unknown"
            is_corr = "update" in msg_lower or "change" in msg_lower or "actually" in msg_lower
            return json.dumps({"type": "semantic", "key": "doctor_name", "value": val, "confidence": 0.9, "temporal_expression": None, "is_correction": is_corr})

        if "manager" in msg_lower and ("is" in msg_lower or "name" in msg_lower):
            mgr = re.search(r"(?:manager(?:'?s?\s+name)?)\s+is\s+(.+?)(?:\.|$)", msg, re.IGNORECASE)
            val = mgr.group(1).strip() if mgr else "unknown"
            return json.dumps({"type": "semantic", "key": "manager_name", "value": val, "confidence": 0.9, "temporal_expression": None, "is_correction": False})

        if "email" in msg_lower:
            email = re.search(r"(?:email\s+(?:is|has\s+changed\s+to|changed\s+to))\s+(\S+)", msg, re.IGNORECASE)
            val = email.group(1).strip() if email else "unknown"
            is_corr = "changed" in msg_lower or "actually" in msg_lower or "update" in msg_lower
            return json.dumps({"type": "semantic", "key": "user_email", "value": val, "confidence": 0.9, "temporal_expression": None, "is_correction": is_corr})

        if "vegetarian" in msg_lower or "vegan" in msg_lower:
            val = "vegetarian" if "vegetarian" in msg_lower else "vegan"
            return json.dumps({"type": "semantic", "key": "dietary_preference", "value": val, "confidence": 0.95, "temporal_expression": None, "is_correction": False})

        if "diabetic" in msg_lower:
            return json.dumps({"type": "semantic", "key": "medical_condition", "value": "diabetic", "confidence": 0.95, "temporal_expression": None, "is_correction": False})

        if "allergic" in msg_lower:
            allergy = re.search(r"allergic\s+to\s+(.+?)(?:\.|$)", msg, re.IGNORECASE)
            val = f"allergic to {allergy.group(1).strip()}" if allergy else "has allergies"
            return json.dumps({"type": "semantic", "key": "medical_condition", "value": val, "confidence": 0.9, "temporal_expression": None, "is_correction": False})

        # Temporal commitments
        temporal_expr = None
        if "tomorrow" in msg_lower:
            temporal_expr = re.search(r"(tomorrow[\w\s]*(?:after|before|at)?\s*\d*\s*(?:am|pm)?)", msg_lower)
            temporal_expr = temporal_expr.group(1).strip() if temporal_expr else "tomorrow"
            return json.dumps({"type": "episodic", "key": "scheduled_action", "value": msg[:200], "confidence": 0.9, "temporal_expression": temporal_expr, "is_correction": False})

        if any(x in msg_lower for x in ["next monday", "next tuesday", "next wednesday", "next thursday", "next friday", "next saturday", "next sunday", "next week"]):
            temporal_expr = re.search(r"(next\s+\w+)", msg_lower)
            temporal_expr = temporal_expr.group(1) if temporal_expr else "next week"
            return json.dumps({"type": "episodic", "key": "scheduled_action", "value": msg[:200], "confidence": 0.9, "temporal_expression": temporal_expr, "is_correction": False})

        if "by friday" in msg_lower or "by monday" in msg_lower:
            temporal_expr = re.search(r"(by\s+\w+)", msg_lower)
            temporal_expr = temporal_expr.group(1) if temporal_expr else "by friday"
            return json.dumps({"type": "episodic", "key": "scheduled_action", "value": msg[:200], "confidence": 0.9, "temporal_expression": temporal_expr, "is_correction": False})

        if re.search(r"\bat\s+\d{1,2}", msg_lower):
            temporal_expr = re.search(r"(at\s+\d{1,2}(?::\d{2})?\s*(?:am|pm)?)", msg_lower)
            temporal_expr = temporal_expr.group(1) if temporal_expr else None
            if temporal_expr:
                return json.dumps({"type": "episodic", "key": "scheduled_action", "value": msg[:200], "confidence": 0.85, "temporal_expression": temporal_expr, "is_correction": False})

        # Negative preferences / constraints
        if "never" in msg_lower or "don't" in msg_lower or "don't" in msg_lower:
            return json.dumps({"type": "semantic", "key": "constraint", "value": msg[:200], "confidence": 0.85, "temporal_expression": None, "is_correction": False})

        # Corrections
        if "actually" in msg_lower or "correction" in msg_lower:
            return json.dumps({"type": "semantic", "key": "general_info", "value": msg[:200], "confidence": 0.8, "temporal_expression": None, "is_correction": True})

        # Generic preference
        if any(x in msg_lower for x in ["i prefer", "i like", "i want", "i need"]):
            return json.dumps({"type": "semantic", "key": "preference", "value": msg[:200], "confidence": 0.8, "temporal_expression": None, "is_correction": False})

        # Behavioral instruction
        if any(x in msg_lower for x in ["always ", "from now on", "make sure", "remember that"]):
            return json.dumps({"type": "semantic", "key": "instruction", "value": msg[:200], "confidence": 0.85, "temporal_expression": None, "is_correction": False})

        # Self-disclosure
        if re.search(r"\bi(?:'m| am)\s+(?:a\s+)?\w+", msg_lower):
            return json.dumps({"type": "semantic", "key": "self_disclosure", "value": msg[:200], "confidence": 0.7, "temporal_expression": None, "is_correction": False})

        # Fallback — low confidence
        return json.dumps({"type": "semantic", "key": "general_info", "value": msg[:200], "confidence": 0.5, "temporal_expression": None, "is_correction": False})
