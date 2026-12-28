"""Read-only, deterministic, synthetic retrieval benchmark (no DB or network)."""
import argparse
import json

from app.rag.hybrid import MODES, rank_chunks

# Independent labelled passages; similar terms intentionally appear across topics.
PASSAGES = (
    ("invoice-apply", "订单完成后在订单详情申请电子发票，填写个人或企业抬头。"),
    ("invoice-tax", "企业抬头的电子发票必须填写准确税号，公司名称需与登记一致。"),
    ("refund-unshipped", "已支付且未发货订单可申请全额退款，退款原路退回。"),
    ("refund-return", "签收后七天内且不影响二次销售，可申请退货退款。"),
    ("refund-review", "高金额或重复退款必须人工审核，审核未通过不执行退款。"),
    ("logistics-stale", "运输中物流连续24小时无更新视为物流异常，创建P2物流工单。"),
    ("complaint-vip", "VIP强投诉由投诉专席处理，可升级P1优先级。"),
    ("address", "未发货前可以修改收货地址，已经发货需联系承运商。"),
    ("payment", "支付失败请检查支付渠道，避免重复扣款；扣款异常转人工核实。"),
    ("english", "Invoice PDF download is available after the invoice is issued."),
)
# Gold labels are manually defined at the passage level before scoring.
CASES = (
    ("电子发票如何申请", ("invoice-apply",)),
    ("企业抬头需要填写税号吗", ("invoice-tax",)),
    ("未发货已支付能全额退款吗", ("refund-unshipped",)),
    ("签收后退货退款", ("refund-return",)),
    ("重复退款人工审核", ("refund-review",)),
    ("物流２４小时没更新", ("logistics-stale",)),
    ("VIP投诉升级", ("complaint-vip",)),
    ("修改收货地址", ("address",)),
    ("支付失败重复扣款", ("payment",)),
    ("INVOICE PDF DOWNLOAD", ("english",)),
    ("电子发票企业抬头", ("invoice-apply","invoice-tax")),
    # Hard paraphrases: deliberately not guaranteed to share literal terms.
    ("货还没寄出想退钱", ("refund-unshipped",)),
    ("包裹一直没有动态", ("logistics-stale",)),
    ("公司的纳税识别号码", ("invoice-tax",)),
    ("天文望远镜焦距", ()),
    ("zxqnonexistent", ()),
    ("？！", ()),
)


def summarize(results, k):
    """Average hit/recall/precision/MRR for answerable queries; no-hit separately."""
    if k <= 0:
        raise ValueError("top_k must be positive")
    positives = [r for r in results if r["expected"]]
    negatives = [r for r in results if not r["expected"]]
    hit, recall, precision, reciprocal = [], [], [], []
    for row in positives:
        gold = set(row["expected"])
        retrieved = row["retrieved"][:k]
        # Ranking returns unique IDs; count relevance only once.
        correct = len(gold & set(retrieved))
        first = next((i for i, item in enumerate(retrieved,1) if item in gold),None)
        hit.append(float(correct > 0))
        recall.append(correct / len(gold))
        precision.append(correct / k)
        reciprocal.append(1/first if first else 0.0)
    def mean(values):
        return sum(values)/len(values) if values else None
    return {
        "answerable_cases": len(positives),
        "unanswerable_cases": len(negatives),
        "hit_at_k": mean(hit),
        "recall_at_k": mean(recall),
        "precision_at_k": mean(precision),
        "mrr_at_k": mean(reciprocal),
        "no_hit_accuracy": mean([float(not row["retrieved"]) for row in negatives]),
    }


def evaluate(mode="hybrid", top_k=3):
    if not 1 <= top_k <= 20:
        raise ValueError("top_k must be between 1 and 20")
    rows = [{"chunk_id":key,"content":body} for key,body in PASSAGES]
    results = [
        {"query":query,"expected":list(expected),
         "retrieved":[r["chunk_id"] for r in rank_chunks(query,rows,top_k,mode=mode)]}
        for query,expected in CASES
    ]
    return {"mode":mode,"top_k":top_k,"metrics":summarize(results,top_k),"cases":results}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mode",choices=(*MODES,"all"),default="all")
    parser.add_argument("--top-k",type=int,choices=range(1,21),default=3,metavar="1-20")
    args = parser.parse_args()
    modes = MODES if args.mode == "all" else (args.mode,)
    print(json.dumps([evaluate(mode,args.top_k) for mode in modes],ensure_ascii=False,indent=2))


if __name__ == "__main__":
    main()
