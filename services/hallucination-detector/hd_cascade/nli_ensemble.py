"""Stage 2: Two-pass NLI ensemble for hallucination detection.

Runs two NLI passes and takes the minimum contradiction score
(min-aggregation). Both passes default to the same DeBERTa model;
set NLI_MODEL_A and NLI_MODEL_B to distinct compatible models for a
true dual-model ensemble.

Min-aggregation requires both passes to agree for high confidence.
"""
import logging
from typing import Optional

logger = logging.getLogger(__name__)


class NLIEnsemble:
    """Two-pass NLI ensemble with min-aggregation.

    The two passes can be configured with ``model_a_name`` and
    ``model_b_name``; both default to the same DeBERTa model. Configure
    distinct compatible models for a true dual-model ensemble.

    Reference: HALT-RAG approach — min aggregation outperforms averaging
    for hallucination detection ensembles.
    """

    def __init__(
        self,
        model_a_name: str = "MoritzLaurer/DeBERTa-v3-base-mnli-fever-anli",
        model_b_name: str = "MoritzLaurer/DeBERTa-v3-base-mnli-fever-anli",
        high_confidence_threshold: float = 0.85,
        medium_confidence_threshold: float = 0.65,
    ):
        self.model_a_name = model_a_name
        self.model_b_name = model_b_name
        self.high_confidence_threshold = high_confidence_threshold
        self.medium_confidence_threshold = medium_confidence_threshold
        self._pipeline_a = None
        self._pipeline_b = None

    def load(self):
        """Load both NLI models (lazy loading on first use)."""
        if self._pipeline_a is None:
            logger.info(f"Loading NLI model A: {self.model_a_name}")
            from transformers import pipeline

            self._pipeline_a = pipeline(
                "text-classification",
                model=self.model_a_name,
                tokenizer=self.model_a_name,
                top_k=None,
            )
            logger.info(f"NLI model A loaded: {self.model_a_name}")

        if self._pipeline_b is None:
            logger.info(f"Loading NLI model B: {self.model_b_name}")
            from transformers import pipeline

            self._pipeline_b = pipeline(
                "text-classification",
                model=self.model_b_name,
                tokenizer=self.model_b_name,
                top_k=None,
            )
            logger.info(f"NLI model B loaded: {self.model_b_name}")

    def is_loaded(self) -> bool:
        """Check if both models are loaded."""
        return self._pipeline_a is not None and self._pipeline_b is not None

    def predict(self, claim: str, evidence: str) -> dict:
        """Run dual NLI ensemble prediction.

        Args:
            claim: The response/claim to verify (hypothesis)
            evidence: The context/evidence (premise)

        Returns:
            Dict with:
                - hallucination_score: float (0.0 to 1.0)
                - is_hallucination: bool
                - confidence: str ("high" | "medium" | "low")
                - model_a_score: float
                - model_b_score: float
                - min_score: float
                - reason: str
        """
        if not self.is_loaded():
            try:
                self.load()
            except ImportError as e:
                logger.warning(f"NLI Ensemble load failed (transformers not available): {e}")
                return {
                    "hallucination_score": 0.5,
                    "is_hallucination": False,
                    "confidence": "low",
                    "model_a_score": 0.0,
                    "model_b_score": 0.0,
                    "min_score": 0.0,
                    "reason": f"NLI models not available: {e}",
                }

        if not self._pipeline_a or not self._pipeline_b:
            return {
                "hallucination_score": 0.5,
                "is_hallucination": False,
                "confidence": "low",
                "model_a_score": 0.0,
                "model_b_score": 0.0,
                "min_score": 0.0,
                "reason": "NLI models not loaded",
            }

        try:
            # Model A
            result_a = self._pipeline_a(
                f"premise: {evidence} hypothesis: {claim}",
                truncation=True,
                max_length=512,
            )[0]

            # Model B
            result_b = self._pipeline_b(
                f"premise: {evidence} hypothesis: {claim}",
                truncation=True,
                max_length=512,
            )[0]

            # Parse scores — compatible NLI models output label + score
            # (e.g. CONTRADICTION/ENTAILMENT/NEUTRAL)
            score_a = self._extract_contradiction_score(result_a)
            score_b = self._extract_contradiction_score(result_b)

            # Min-aggregation: take the minimum contradiction score
            # Both must agree for high confidence
            min_score = min(score_a, score_b)

            # Determine confidence level
            if min_score >= self.high_confidence_threshold:
                confidence = "high"
                is_hallucination = True
            elif min_score >= self.medium_confidence_threshold:
                confidence = "medium"
                is_hallucination = True
            elif (1.0 - min_score) >= self.high_confidence_threshold:
                # Both agree it's factual (high entailment)
                confidence = "high"
                is_hallucination = False
            else:
                confidence = "low"
                is_hallucination = False

            logger.debug(
                f"NLI Ensemble: score_a={score_a:.3f}, score_b={score_b:.3f}, "
                f"min={min_score:.3f}, confidence={confidence}"
            )

            return {
                "hallucination_score": round(min_score, 4),
                "is_hallucination": is_hallucination,
                "confidence": confidence,
                "model_a_score": round(score_a, 4),
                "model_b_score": round(score_b, 4),
                "min_score": round(min_score, 4),
                "reason": (
                    f"NLI Ensemble (min-aggregation): "
                    f"Model A={score_a:.2f}, Model B={score_b:.2f}, "
                    f"min={min_score:.2f}, confidence={confidence}"
                ),
            }

        except Exception as e:
            logger.error(f"NLI Ensemble prediction error: {e}")
            return {
                "hallucination_score": 0.5,
                "is_hallucination": False,
                "confidence": "low",
                "model_a_score": 0.0,
                "model_b_score": 0.0,
                "min_score": 0.0,
                "reason": f"NLI Ensemble error: {e}",
            }

    def _extract_contradiction_score(self, results: list) -> float:
        """Extract the contradiction score from NLI model output.

        Args:
            results: List of dicts with 'label' and 'score' keys

        Returns:
            Contradiction score (0.0 to 1.0)
        """
        for r in results:
            label = r.get("label", "").upper()
            if "CONTRADICTION" in label:
                return r.get("score", 0.0)
        return 0.0
