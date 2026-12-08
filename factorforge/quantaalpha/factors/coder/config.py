from typing import Optional

from quantaalpha.coder.costeer.config import CoSTEERSettings
from quantaalpha.core.conf import ExtendedSettingsConfigDict


class FactorCoSTEERSettings(CoSTEERSettings):
    model_config = ExtendedSettingsConfigDict(env_prefix="FACTOR_CoSTEER_")

    data_folder: str = "git_ignore_folder/factor_implementation_source_data"
    """Path to the folder containing financial data (default is fundamental data in Qlib)"""

    data_folder_debug: str = "git_ignore_folder/factor_implementation_source_data_debug"
    """Path to the folder containing partial financial data (for debugging)"""

    simple_background: bool = True
    """Whether to use simple background information for code feedback"""

    file_based_execution_timeout: int = 1200
    """Timeout in seconds for each factor implementation execution"""

    select_method: str = "random"
    """Method for the selection of factors implementation"""

    python_bin: str = "python"
    """Path to the Python binary"""
    
    factor_zoo_path: Optional[str] = None
    """Path to a CSV (factor_name, factor_expression) of known factors for the novelty check.
    When None, a mining run builds one from the market's factor libraries and points this
    setting at it (quantaalpha.factors.regulator.zoo)."""
    
    duplication_threshold: int = 8
    """Smallest shared subtree (in AST nodes) that can make a candidate a duplicate."""

    duplication_share_threshold: float = 0.9
    """A candidate is a duplicate when a subtree larger than duplication_threshold that
    covers at least this share of its own nodes appears in a zoo factor, or when it
    differs from a zoo factor only in numbers or an outer RANK/ZSCORE. Mining runs fill
    the zoo from the market's factor libraries when factor_zoo_path is None."""

    symbol_length_threshold: int = 300
    """Maximum allowed symbol length (SL) for factor expressions. 
    Expressions longer than this threshold will be rejected to prevent overfitting."""
    
    base_features_threshold: int = 6
    """Maximum allowed number of unique base features (ER) in factor expressions.
    Base features are raw variables like $close, $open, $high, $low, $volume.
    Expressions using more than this number of distinct base features will be rejected."""


FACTOR_COSTEER_SETTINGS = FactorCoSTEERSettings()
