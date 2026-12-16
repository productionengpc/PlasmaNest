"""Abstract postprocessor interface only.

UI MUST NOT expose NC code output until a concrete PostProcessor subclass exists
and validates against a MachineProfile.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import List

from core.models import Job, MachineProfile, Sheet


class PostProcessor(ABC):
    """Abstract base interface for future NC postprocessors."""

    @property
    @abstractmethod
    def name(self) -> str: ...

    @abstractmethod
    def validate_profile(self, profile: MachineProfile) -> List[str]:
        """Return a list of validation errors; empty list means profile is valid for this post."""
        ...

    @abstractmethod
    def generate(self, job: Job, sheet: Sheet) -> str:
        """Generate machine-specific NC text from a validated sheet CutOp list."""
        ...

