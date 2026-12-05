"""K-sample ensemble: parse each Jev response, aggregate, and measure disagreement (L4, 02 §5.5, §7.2)."""

from __future__ import annotations

import json
import math
import statistics
from collections import Counter
from dataclasses import asdict, dataclass
from itertools import combinations
from typing import Any, Mapping, Sequence

from specs.schemas import PROB_SUM_TOL, Direction, Regime, RiskState, direction_argmax, direction_confidence
from src.common.errors import MalformedReflexResponse

# Jev rounds probabilities to 2 dp, so a locally recomputed confidence can differ from the vendor's by up to
# ~0.0075. Spec 01's 1e-3 tolerance would reject honest responses; 0.02 still catches a mislabelled answer.
VENDOR_CONFIDENCE_TOL = 0.02


@dataclass(frozen=True)
class JevSample:
    regime: Mapping[Regime, float]
    direction: Mapping[Direction, float]
    direction_conf_vendor: float
    toxic_noul: float
    setup: tuple[float, float, float, float]
    risk: Mapping[RiskState, float]
    input_tokens: int
    latency_ms: int

    def to_json(self) -> str:
        d = asdict(self)
        for k in ("regime", "direction", "risk"):
            d[k] = {str(kk): v for kk, v in d[k].items()}
        return json.dumps(d, sort_keys=True)

    @classmethod
    def from_json(cls, s: str) -> "JevSample":
        d = json.loads(s)
        return cls(regime={Regime(k): v for k, v in d["regime"].items()},
                   direction={Direction(k): v for k, v in d["direction"].items()},
                   direction_conf_vendor=d["direction_conf_vendor"], toxic_noul=d["toxic_noul"],
                   setup=tuple(d["setup"]), risk={RiskState(k): v for k, v in d["risk"].items()},  # type: ignore[arg-type]
                   input_tokens=d["input_tokens"], latency_ms=d["latency_ms"])


@dataclass(frozen=True)
class EnsembleStats:
    regime: Mapping[Regime, float]
    direction: Mapping[Direction, float]
    direction_conf_vendor: float
    toxic_noul: float
    setup: tuple[float, float, float, float]
    risk: Mapping[RiskState, float]
    samples_requested: int
    samples_ok: int
    direction_disagreement: float
    direction_consensus: float
    regime_disagreement: float
    direction_pmax_std: float
    toxic_noul_std: float
    latency_ms: int
    input_tokens: int
    state_tokens_measured: int | None = None


# ----------------------------------------------------------------------------- parsing
def _prob(v: Any, what: str) -> float:
    if not isinstance(v, (int, float)) or isinstance(v, bool) or not math.isfinite(v) or not 0.0 <= v <= 1.0:
        raise MalformedReflexResponse(f"{what}: not a probability ({v!r})")
    return float(v)


def _choice(answers: Mapping[str, Any], key: str, enum: type) -> tuple[dict, float]:
    a = answers.get(key)
    if a is None or getattr(a, "type", None) != "choice":
        raise MalformedReflexResponse(f"{key}: missing or not a choice answer")
    probs = {}
    for k, v in a.probabilities.items():
        try:
            probs[enum(k)] = _prob(v, f"{key}[{k}]")
        except ValueError as exc:
            raise MalformedReflexResponse(f"{key}: unknown option {k!r}") from exc
    if set(probs) != set(enum) or abs(sum(probs.values()) - 1.0) > PROB_SUM_TOL:
        raise MalformedReflexResponse(f"{key}: probabilities must cover all options and sum to 1")
    return probs, _prob(a.confidence, f"{key}.confidence")


def parse_sample(resp: Any, latency_ms: int) -> JevSample:
    answers = getattr(resp, "answers", None)
    if not isinstance(answers, Mapping):
        raise MalformedReflexResponse("response has no answers")
    regime, _ = _choice(answers, "regime", Regime)
    direction, dconf = _choice(answers, "direction", Direction)
    if abs(direction_confidence(direction) - dconf) > VENDOR_CONFIDENCE_TOL:
        raise MalformedReflexResponse("direction confidence inconsistent with probabilities")
    risk, _ = _choice(answers, "risk_state", RiskState)
    tox = answers.get("toxic_flow")
    if tox is None or getattr(tox, "type", None) != "noul":
        raise MalformedReflexResponse("toxic_flow: missing or not a noul answer")
    toxic = _prob(tox.noul, "toxic_flow")
    sq = answers.get("setup_quality")
    if sq is None or getattr(sq, "type", None) != "score":
        raise MalformedReflexResponse("setup_quality: missing or not a score answer")
    sp = {int(k): _prob(v, f"setup[{k}]") for k, v in sq.probabilities.items()}
    if set(sp) != {0, 1, 2, 3} or abs(sum(sp.values()) - 1.0) > PROB_SUM_TOL:
        raise MalformedReflexResponse("setup_quality: needs levels 0..3 summing to 1")
    usage = getattr(resp, "usage", None)
    tokens = getattr(usage, "input_tokens", None) or 0
    return JevSample(regime=regime, direction=direction, direction_conf_vendor=dconf, toxic_noul=toxic,
                     setup=(sp[0], sp[1], sp[2], sp[3]), risk=risk, input_tokens=int(tokens),
                     latency_ms=int(latency_ms))


# ----------------------------------------------------------------------------- metrics
def pairwise_argmax_disagreement(argmaxes: Sequence[str]) -> float:
    k = len(argmaxes)
    if k < 2:
        return 0.0
    pairs = list(combinations(argmaxes, 2))
    return sum(1 for a, b in pairs if a != b) / len(pairs)


def modal_consensus(argmaxes: Sequence[str]) -> float:
    if not argmaxes:
        return 0.0
    return Counter(argmaxes).most_common(1)[0][1] / len(argmaxes)


def _mean_map(maps: Sequence[Mapping[Any, float]], keys: Sequence[Any]) -> dict[Any, float]:
    return {k: statistics.fmean(m[k] for m in maps) for k in keys}


def _regime_argmax(p: Mapping[Regime, float]) -> Regime:
    return max(Regime, key=lambda r: (p[r], -list(Regime).index(r)))


def aggregate(samples: Sequence[JevSample], *, requested: int) -> EnsembleStats:
    if len(samples) < 3:
        raise MalformedReflexResponse(f"only {len(samples)} usable samples (< 3)")
    regime = _mean_map([s.regime for s in samples], list(Regime))
    direction = _mean_map([s.direction for s in samples], list(Direction))
    risk = _mean_map([s.risk for s in samples], list(RiskState))
    setup = tuple(statistics.fmean(s.setup[i] for s in samples) for i in range(4))
    d_star = direction_argmax(direction)
    dir_args = [direction_argmax(dict(s.direction)).value for s in samples]
    reg_args = [_regime_argmax(s.regime).value for s in samples]
    return EnsembleStats(
        regime=regime, direction=direction,
        direction_conf_vendor=statistics.fmean(s.direction_conf_vendor for s in samples),
        toxic_noul=statistics.fmean(s.toxic_noul for s in samples),
        setup=setup,  # type: ignore[arg-type]
        risk=risk, samples_requested=requested, samples_ok=len(samples),
        direction_disagreement=pairwise_argmax_disagreement(dir_args),
        direction_consensus=modal_consensus(dir_args),
        regime_disagreement=pairwise_argmax_disagreement(reg_args),
        direction_pmax_std=statistics.pstdev(s.direction[d_star] for s in samples),
        toxic_noul_std=statistics.pstdev(s.toxic_noul for s in samples),
        latency_ms=max(s.latency_ms for s in samples),
        input_tokens=sum(s.input_tokens for s in samples),
    )
