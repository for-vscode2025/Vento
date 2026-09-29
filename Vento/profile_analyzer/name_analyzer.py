import logging
import re
import json
from pathlib import Path
from typing import Optional, Set
from .models import AnalyzerResult
from .config import ProfileAnalyzerConfig

logger = logging.getLogger(__name__)

try:
    import gender_guesser.detector as gender
    _gender_detector = gender.Detector(case_sensitive=False)
    _GENDER_GUESSER_AVAILABLE = True
except ImportError:
    _GENDER_GUESSER_AVAILABLE = False
    logger.warning("gender-guesser library not available, name analyzer will use fallback")


class NameAnalyzer:
    
    def __init__(self, config: ProfileAnalyzerConfig):
        self.config = config
        self.detector = _gender_detector if _GENDER_GUESSER_AVAILABLE else None
        
        self.positive_labels = config.name_positive_labels or [
            "female",
            "mostly_female"
        ]
        
        self.female_names: Set[str] = set()
        self.female_suffixes: Set[str] = set()
        self.male_suffixes: Set[str] = set()
        self.transliteration_map: dict = {}
        
        self._load_name_database()
        
        if not self.female_suffixes:
            self.female_suffixes = {"xon", "bonu", "niso", "bibi", "begim", "oy"}
        
        if not self.male_suffixes:
            self.male_suffixes = {"bek", "jon", "boy", "mirzo", "ali", "xoja", "ovich", "evich"}

        self._ml_model = None
        self._ml_tried = False
    
    def _load_name_database(self):
        try:
            data_dir = Path(__file__).parent / "data"
            data_file = data_dir / "uzbek_names.json"
            
            if data_file.exists():
                with open(data_file, 'r', encoding='utf-8') as f:
                    data = json.load(f)
                
                self.female_names = set(name.lower() for name in data.get("female_names", []))
                
                self.female_suffixes = set(suffix.lower() for suffix in data.get("female_suffixes", []))
                self.male_suffixes = set(suffix.lower() for suffix in data.get("male_suffixes", []))
                
                self.transliteration_map = data.get("transliteration_map", {})
                
                logger.info(f"Loaded {len(self.female_names)} female names from database")
            else:
                logger.warning(f"Name database file not found: {data_file}")
        except Exception as e:
            logger.warning(f"Failed to load name database: {e}")
    
    def _rule_match(self, first_word: str) -> tuple:
        if first_word in self.female_names:
            return (True, "name_database", f"db:{first_word}")
        if self.detector:
            try:
                g = self.detector.get_gender(first_word)
                if g in self.positive_labels:
                    return (True, "gender_guesser", g)
                if g in ("male", "mostly_male"):
                    return (False, "gender_guesser", g)
            except Exception as e:
                logger.warning(f"Gender-guesser error for name '{first_word}': {e}")
        for suffix in self.female_suffixes:
            if first_word.endswith(suffix):
                return (True, "suffix_patterns", f"female:{suffix}")
        for suffix in self.male_suffixes:
            if first_word.endswith(suffix):
                return (False, "male_patterns", f"male:{suffix}")
        return (None, "no_match", "unknown")

    def _get_ml_model(self):
        if self._ml_model is None and not self._ml_tried:
            self._ml_tried = True
            try:
                import os
                from .ml import TextGenderModel

                threshold = float(os.getenv("PROFILE_NAME_ML_THRESHOLD", "0.60"))
                self._ml_model = TextGenderModel("name", threshold=threshold)
            except Exception as e:
                logger.debug("ML name model yaratilmadi: %s", e)
        return self._ml_model

    def normalize_name(self, name: Optional[str]) -> Optional[str]:
        if not name:
            return None
        
        if not self.config.name_case_sensitive:
            name = name.lower()
        
        name = name.strip()
        
        name = re.sub(r"[^\w\s\-]", '', name)
        
        name = re.sub(r'[\s\-]+', ' ', name)
        
        for old, new in self.transliteration_map.items():
            name = name.replace(old, new)
        
        name = re.sub(r'\s+', ' ', name)
        
        name = name.strip()
        
        if not name:
            return None
        
        return name
    
    def analyze(self, first_name: Optional[str]) -> AnalyzerResult:
        normalized_name = self.normalize_name(first_name)
        
        if not normalized_name:
            return AnalyzerResult(
                signal=0,
                analyzer_name="name",
                details={"reason": "empty_or_invalid_name"}
            )

        try:
            ml_model = self._get_ml_model()
            if ml_model is not None:
                first_w = normalized_name.split()[0]
                rule_hit, rule_method, rule_info = self._rule_match(first_w)
                if rule_hit is not False and not re.search(r'\d', first_w):
                    ml_prob = ml_model.predict_female_prob(first_w)
                    if ml_prob >= float(getattr(ml_model, "threshold", 0.60)) and rule_hit is not None:
                        return AnalyzerResult(
                            signal=1,
                            analyzer_name="name",
                            details={
                                "name": first_w,
                                "method": "ml_classifier",
                                "ml_female_prob": round(ml_prob, 3),
                                "rule_match": rule_hit,
                                "rule_method": rule_method,
                                "rule_info": rule_info,
                            }
                        )
        except Exception as e:
            logger.debug("ML name inferens xatosi: %s", e)

        
        first_word = normalized_name.split()[0]
        
        if first_word in self.female_names:
            return AnalyzerResult(
                signal=1,
                analyzer_name="name",
                details={
                    "matched_pattern": "database_name",
                    "method": "name_database",
                    "name": first_word
                }
            )
        
        if self.detector:
            try:
                detected_gender = self.detector.get_gender(first_word)
                
                if detected_gender in self.positive_labels:
                    return AnalyzerResult(
                        signal=1,
                        analyzer_name="name",
                        details={
                            "detected_gender": detected_gender,
                            "method": "gender_guesser",
                            "name": first_word
                        }
                    )
                elif detected_gender in ("male", "mostly_male"):
                    return AnalyzerResult(
                        signal=0,
                        analyzer_name="name",
                        details={
                            "detected_gender": detected_gender,
                            "method": "gender_guesser",
                            "name": first_word
                        }
                    )
            except Exception as e:
                logger.warning(f"Gender-guesser error for name '{first_word}': {e}")
        
        for suffix in self.female_suffixes:
            if first_word.endswith(suffix):
                return AnalyzerResult(
                    signal=1,
                    analyzer_name="name",
                    details={
                        "matched_pattern": "female_suffix",
                        "suffix": suffix,
                        "method": "suffix_patterns",
                        "name": first_word
                    }
                )
        
        for suffix in self.male_suffixes:
            if first_word.endswith(suffix):
                return AnalyzerResult(
                    signal=0,
                    analyzer_name="name",
                    details={
                        "matched_pattern": "male_suffix",
                        "suffix": suffix,
                        "method": "male_patterns",
                        "name": first_word
                    }
                )
        
        return AnalyzerResult(
            signal=0,
            analyzer_name="name",
            details={
                "reason": "unknown_name",
                "name": first_word,
                "method": "no_match"
            }
        )
