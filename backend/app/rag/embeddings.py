"""Explicitly configured embedding provider and validated normalized vectors."""
from dataclasses import dataclass, field
from hashlib import sha256
from math import hypot, isfinite
from urllib.parse import urlsplit
from unicodedata import normalize

import httpx

from app.core.config import settings
from app.db.database import dumps

BATCH_SIZE = 16
# Fixed, collision-free concept coordinates for a small *mock*, not trained ML.
_CONCEPTS = (
    ("未发货","没发货","还没寄出","未寄出","尚未发货"),
    ("退款","退钱","退回款项","返还款项"),
    ("退货","退回商品","寄回商品","退回货物"),
    ("物流","运输中","包裹","快递","配送"),
    ("无更新","没更新","没有动态","一直没动","停滞","不更新"),
    ("发票","开票","invoice","票据"),
    ("税号","纳税识别号码","纳税人识别号"),
    ("企业抬头","公司名称","单位抬头","公司抬头"),
    ("人工审核","人工核实","人工审批","审核"),
    ("重复退款","重复申请","重复退钱"),
    ("投诉","投诉专席","举报投诉"),
    ("收货地址","配送地址","送货地址"),
    ("支付失败","付款失败","扣款异常"),
    ("已支付","付过钱","已经付款"),
    ("高金额","高额","大额"),
    ("签收","收到货","已收货"),
    ("二次销售","未拆封","不影响销售"),
    ("vip","会员"),
    ("工单","处理单"),
    ("全额","全部退","全款"),
)


class EmbeddingError(Exception):
    """Safe public failure code; never contains upstream payload or credentials."""


@dataclass(frozen=True)
class Profile:
    provider: str
    model: str
    dimensions: int
    endpoint: str = ""
    api_key: str = field(default="", repr=False)
    timeout: int = 20
    threshold: float = 0.55

    @property
    def key(self):
        payload = [self.provider, self.model, self.dimensions, self.endpoint, "day14-v1"]
        return sha256(dumps(payload).encode("utf-8")).hexdigest()


def current_profile():
    provider = settings.embedding_provider
    model = settings.embedding_model.strip()
    dimensions = settings.embedding_dimensions
    if provider == "disabled":
        return Profile(provider, "", dimensions)
    if provider == "mock":
        if dimensions < len(_CONCEPTS) or model != "mock-concepts-v1":
            raise EmbeddingError("EMBEDDING_CONFIG_INVALID")
        return Profile(provider, model, dimensions, threshold=settings.embedding_min_similarity)
    try:
        url = urlsplit(settings.embedding_base_url.strip().rstrip("/"))
        # TLS for remote services; HTTP is permitted only for a local server.
        if (not url.hostname or url.username is not None or url.password is not None
                or url.query or url.fragment or not model or model=="mock-concepts-v1"
                or (url.scheme!="https" and not (url.scheme=="http" and
                     url.hostname in {"localhost","127.0.0.1","::1"}))):
            raise ValueError("invalid configuration")
        _ = url.port
        endpoint = url.geturl().rstrip("/")+"/embeddings"
        if not settings.embedding_api_key.strip() and url.hostname not in {"localhost","127.0.0.1","::1"}:
            raise ValueError("missing key")
    except (ValueError, TypeError):
        raise EmbeddingError("EMBEDDING_CONFIG_INVALID") from None
    return Profile(provider,model,dimensions,endpoint,settings.embedding_api_key.strip(),
                   settings.embedding_timeout_seconds,settings.embedding_min_similarity)


def normalized_vector(values, dimensions, *, allow_zero=False):
    if (not isinstance(values,(tuple,list)) or len(values)!=dimensions
            or any(isinstance(v,bool) or not isinstance(v,(float,int)) for v in values)):
        raise EmbeddingError("EMBEDDING_INVALID_RESPONSE")
    try:
        vector = [float(v) for v in values]
        if not all(isfinite(v) for v in vector):
            raise ValueError
        norm = hypot(*vector)
        if not isfinite(norm) or (norm==0 and not allow_zero):
            raise ValueError
        return [v/norm for v in vector] if norm else vector
    except (ValueError,OverflowError):
        raise EmbeddingError("EMBEDDING_INVALID_RESPONSE") from None


def _mock(text,dimensions):
    text = normalize("NFKC",text).casefold()
    values = [float(any(phrase in text for phrase in synonyms)) for synonyms in _CONCEPTS]
    return normalized_vector(values + [0.0]*(dimensions-len(values)),dimensions,allow_zero=True)


def embed_texts(profile,texts):
    """All-or-nothing in memory; caller persists only after complete validation."""
    if profile.provider=="disabled":
        raise EmbeddingError("EMBEDDING_DISABLED")
    if not texts:
        return []
    if profile.provider=="mock":
        return [_mock(text,profile.dimensions) for text in texts]

    vectors = []
    headers = {"Authorization":f"Bearer {profile.api_key}"} if profile.api_key else {}
    try:
        with httpx.Client(timeout=profile.timeout,follow_redirects=False,trust_env=False) as client:
            for i in range(0,len(texts),BATCH_SIZE):
                batch = texts[i:i+BATCH_SIZE]
                response = client.post(profile.endpoint,headers=headers,json={
                    "model":profile.model,"input":batch,
                })
                response.raise_for_status()
                data = response.json()["data"]
                if not isinstance(data,list) or len(data)!=len(batch):
                    raise EmbeddingError("EMBEDDING_INVALID_RESPONSE")
                indexed = {}
                for entry in data:
                    index = entry["index"]
                    if type(index) is not int or not 0<=index<len(batch) or index in indexed:
                        raise EmbeddingError("EMBEDDING_INVALID_RESPONSE")
                    indexed[index] = normalized_vector(entry["embedding"],profile.dimensions)
                vectors.extend(indexed[j] for j in range(len(batch)))
    except (httpx.HTTPError,httpx.InvalidURL):
        raise EmbeddingError("EMBEDDING_PROVIDER_UNAVAILABLE") from None
    except (KeyError,TypeError,ValueError,OverflowError):
        raise EmbeddingError("EMBEDDING_INVALID_RESPONSE") from None
    return vectors
