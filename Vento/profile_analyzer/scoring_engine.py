from typing import Dict, Any
import logging

logger = logging.getLogger(__name__)


class ScoringEngine:
    
    def __init__(self):
        self.weighted_mode = False
        self.weights = {
            "name": 1,
            "username": 1,
            "bio": 1,
            "photo": 1
        }
    
    def calculate(self, signals: Dict[str, int]) -> int:
        if self.weighted_mode:
            total = 0
            for analyzer_name, signal in signals.items():
                weight = self.weights.get(analyzer_name, 1)
                total += signal * weight
            return total
        else:
            return sum(signals.values())
    
    def calculate_max_score(self, enabled_analyzers: Dict[str, bool]) -> int:
        if self.weighted_mode:
            total = 0
            for analyzer_name, enabled in enabled_analyzers.items():
                if enabled:
                    total += self.weights.get(analyzer_name, 1)
            return total
        else:
            return sum(1 for enabled in enabled_analyzers.values() if enabled)
    
    def set_weights(self, weights: Dict[str, int]):
        self.weights = weights.copy()
        logger.info(f"Scoring engine weights updated: {weights}")
    
    def enable_weighted_mode(self, enabled: bool = True):
        self.weighted_mode = enabled
        logger.info(f"Weighted mode {'enabled' if enabled else 'disabled'}")
