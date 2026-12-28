"""Dependency-free Chinese/English retrieval terms, not linguistic segmentation."""
import re
from unicodedata import normalize

# Unified ideographs (including extensions); punctuation separates spans.
_HAN = r"\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff\U00020000-\U0002fa1f\U00030000-\U000323af"
_SPANS = re.compile(rf"[{_HAN}]+|[a-z0-9_]+")
_ASCII = re.compile(r"[a-z0-9_]+\Z")
_STOP = frozenset({"怎么", "如何", "请问", "一下", "什么", "谢谢", "您好",
                   "the", "a", "an", "is", "of", "to", "please"})
# Keep useful longer domain expressions in addition to overlapping bigrams.
# A small fixed dictionary is transparent and reproducible across installations.
_DOMAIN = tuple(sorted({
    "电子发票", "企业抬头", "订单详情", "未发货", "已支付", "物流异常",
    "物流工单", "人工审核", "退款申请", "退货退款", "重复退款", "全额退款",
    "退款政策", "二次销售", "售后服务", "投诉专席", "高金额", "异常账户",
    "生效日期", "运单号", "发票类型", "收货地址", "支付失败", "退款进度",
}))


def tokenize(text: str) -> list[str]:
    """NFKC/casefold, whole ASCII alphanumerics, Han bigrams and domain phrases."""
    result = []
    for span in _SPANS.findall(normalize("NFKC", text or "").casefold()):
        if _ASCII.fullmatch(span):
            if span not in _STOP:
                result.append(span)
            continue
        if len(span) == 1:
            result.append(span)
            continue
        result.extend(term for i in range(len(span)-1)
                      if (term := span[i:i+2]) not in _STOP)
        for phrase in _DOMAIN:
            start = span.find(phrase)
            while start >= 0:
                result.append(phrase)
                start = span.find(phrase, start+1)
    return result
