import logging
import re
from typing import Optional, List
from .models import AnalyzerResult
from .config import ProfileAnalyzerConfig

logger = logging.getLogger(__name__)


class UsernameAnalyzer:
    
    def __init__(self, config: ProfileAnalyzerConfig):
        self.config = config
        
        self.default_keywords = [
            "madina", "sevinch", "malika", "nilufar", "gulnora", "dilnoza",
            "nargiza", "zilola", "kamola", "mohira", "nodira", "sabina",
            "jamila", "aziza", "anora", "barno", "dildora", "elnora",
            "feruza", "gulbahor", "hilola", "jasmin", "komila", "lola",
            "munira", "nasiba", "parvin", "rohila", "shahnoza", "sitora",
            "surayyo", "xurshida", "yulduz", "zalola", "madina", "sevara",
            "shahlo", "shaxlo", "xayriniso", "yorqinoy", "zarina", "zuhra"
        ]
        
        self.keywords = config.username_keywords or self.default_keywords
        
        self.patterns = config.username_patterns or [
            r".*_?girl\d*",
            r".*_?lady\d*",
            r".*_?queen\d*",
            r".*_?princess\d*",
            r".*women\d*",
            r"[a-z]+_?200[0-9]",
            r"[a-z]+_?200[0-9]{2}"
        ]
    
    def normalize_username(self, username: Optional[str]) -> Optional[str]:
        if not username:
            return None
        
        username = username.lstrip('@')
        
        username = username.lower()
        
        username = username.strip()
        
        username = re.sub(r'[_\.\-]+', '_', username)
        
        username = username.strip('_')
        
        username = re.sub(r'_?\d{4}$', '', username)
        
        username = re.sub(r'_?\d$', '', username)
        
        if not username:
            return None
        
        return username
    
    def analyze(self, username: Optional[str]) -> AnalyzerResult:
        normalized_username = self.normalize_username(username)
        
        if not normalized_username:
            return AnalyzerResult(
                signal=0,
                analyzer_name="username",
                details={"reason": "empty_or_invalid_username"}
            )
        
        for keyword in self.keywords:
            if keyword.lower() in normalized_username:
                return AnalyzerResult(
                    signal=1,
                    analyzer_name="username",
                    details={
                        "matched_keyword": keyword,
                        "method": "keyword_match",
                        "username": normalized_username
                    }
                )
        
        for pattern in self.patterns:
            if re.search(pattern, normalized_username, re.IGNORECASE):
                return AnalyzerResult(
                    signal=1,
                    analyzer_name="username",
                    details={
                        "matched_pattern": pattern,
                        "method": "pattern_match",
                        "username": normalized_username
                    }
                )
        
        return AnalyzerResult(
            signal=0,
            analyzer_name="username",
            details={
                "reason": "no_match",
                "username": normalized_username,
                "method": "no_match"
            }
        )
