#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Generate the acceptance fixture material (kept as source for reproducibility)."""

from __future__ import annotations

import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FIX = ROOT / "fixtures"
LABELS = ["提取", "分类", "翻译", "摘要", "计算"]

A = {
    "提取": [
        "从采购合同里抄出供应商名称和合同金额。",
        "从会议纪要里找出三项待办及每项的负责人。",
        "列出报销单上的发票号码和开票日期。",
        "从简历中抄出候选人最近一份工作的起止时间。",
    ],
    "分类": [
        "把这条客服工单归入物流、质量或售后三类之一。",
        "按风险等级把这份供应商名单分成高、中、低三档。",
        "给这批邮件打上咨询、投诉或合作意向的标签。",
        "根据内容把文章判为新闻、评论或教程。",
    ],
    "翻译": [
        "把这段英文保修条款翻译成中文，保留期限和例外。",
        "把日语产品说明译成中文，保留型号和电压。",
        "将这段中文邀请函译成英文，保留时间和地点。",
        "把德语发票中的付款条件翻译成中文。",
    ],
    "摘要": [
        "用80字概括这份季度运营报告。",
        "给这篇访谈写三句话摘要。",
        "把这段两页的项目复盘压缩成五点。",
        "用不超过100字概括这次用户调研的主要发现。",
    ],
    "计算": [
        "根据单价和数量计算订单总额。",
        "用给出的税率算出含税报价。",
        "根据起止时间计算每项任务的实际工时。",
        "把这三笔支出的金额加总并求平均。",
    ],
}

B_SETS = [
    {
        "前缀": "B1",
        "提取": [
            "从体检报告里抄出三项异常指标及参考范围。",
            "从货运单中提取收件人电话和送达时间。",
            "列出合同里的违约条款编号。",
            "从成绩单中抄出数学和英语分数。",
        ],
        "分类": [
            "把招聘邮件分为面试邀请、拒信或待定。",
            "按紧急程度给这五条告警分三级。",
            "给用户反馈标为功能建议、故障或咨询。",
            "把商品评论判为好评、中评或差评。",
        ],
        "翻译": [
            "把英文隐私政策译成中文，保留生效日期。",
            "把法语菜单译成中文，保留价格。",
            "将中文操作手册的安全警告译成英文。",
            "把西班牙语收据中的退换货条款译成中文。",
        ],
        "摘要": [
            "用60字概括这份产品更新说明。",
            "把两小时会议的文字稿浓缩成四条结论。",
            "用三句话总结这份年度财报。",
            "把这篇技术文章缩写成一段摘要。",
        ],
        "计算": [
            "根据折扣前价格和折扣率计算实付金额。",
            "用里程和油耗计算百公里油耗。",
            "根据开始日期和天数计算结束日期。",
            "把四种商品的销量加总并计算占比。",
        ],
    },
    {
        "前缀": "B2",
        "提取": [
            "从租赁合同里抄出租金和押金金额。",
            "从航班行程单里找出起飞时间和登机口。",
            "列出投诉记录中的工单号和处理人。",
            "从工资条中抄出社保和公积金扣款。",
        ],
        "分类": [
            "把客户咨询分为售前、售后或账务。",
            "按严重程度给这三个缺陷分 P0、P1、P2。",
            "给这批文章标上政策、市场或技术。",
            "把餐厅评价分为服务、口味或环境问题。",
        ],
        "翻译": [
            "把英文保险条款译成中文，保留免赔额。",
            "把韩语化妆品成分表译成中文。",
            "将中文毕业证书译成英文。",
            "把葡萄牙语合同中的终止条款译成中文。",
        ],
        "摘要": [
            "用70字概括这份客服周报。",
            "把这场圆桌讨论整理成三条要点。",
            "用两句话总结这份竞品分析。",
            "把这份十页的审计报告浓缩成五点。",
        ],
        "计算": [
            "根据房间面积和单价计算装修总价。",
            "用总价和数量反算每件商品的单价。",
            "根据税率和运费计算最终应付金额。",
            "把三个部门的月度支出加总并求平均值。",
        ],
    },
    {
        "前缀": "B3",
        "提取": [
            "从保险单里抄出保单号和保障期限。",
            "从物流记录里提取签收人和签收时间。",
            "列出项目计划中的里程碑日期。",
            "从银行流水里找出三笔超过一万元的支出。",
        ],
        "分类": [
            "把客户来电分为新购、续费或退订。",
            "按影响范围给这三个故障分一级、二级、三级。",
            "给这批论文标上实验、综述或案例研究。",
            "把旅游评论分为交通、住宿或景点。",
        ],
        "翻译": [
            "把英文服务协议译成中文，保留终止条件。",
            "把泰语酒店须知译成中文。",
            "将中文产品合格证译成英文。",
            "把意大利语采购订单中的交货条款译成中文。",
        ],
        "摘要": [
            "用50字概括这份安全通报。",
            "把这次复盘会议整理成四条行动项。",
            "用三句话总结这份市场调研。",
            "把这篇长文压缩成一段摘要。",
        ],
        "计算": [
            "根据面积和每平方米价格计算总价。",
            "用本金和年利率计算一年的利息。",
            "根据开始时间和持续分钟数计算结束时间。",
            "把五项评分加总并计算平均分。",
        ],
    },
]


def build_batch(prefix: str, texts: dict[str, list[str]], start: int) -> tuple[list[dict], dict]:
    items: list[dict] = []
    answers: dict[str, str] = {}
    idx = start
    for label in LABELS:
        for text in texts[label]:
            item_id = f"{prefix[:1]}{idx:02d}" if prefix == "A" else f"B{idx:02d}"
            items.append({"id": item_id, "text": text})
            answers[item_id] = label
            idx += 1
    key = {"labels": LABELS, "answers": answers}
    return items, key


def main() -> None:
    a_items, a_key = build_batch("A", A, 1)
    (FIX / "batch_a" / "materials").mkdir(parents=True, exist_ok=True)
    (FIX / "batch_a" / "keys").mkdir(parents=True, exist_ok=True)
    (FIX / "batch_a" / "materials" / "classify_items.json").write_text(
        json.dumps(a_items, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    (FIX / "batch_a" / "keys" / "classify_key.json").write_text(
        json.dumps(a_key, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    for set_info in B_SETS:
        prefix = set_info["前缀"]
        start = (int(prefix[1:]) - 1) * 20 + 1
        items, key = build_batch(prefix, {k: v for k, v in set_info.items() if k != "前缀"}, start)
        name = f"classify_{prefix.lower()}.json"
        (FIX / "batch_b" / "materials").mkdir(parents=True, exist_ok=True)
        (FIX / "batch_b" / "keys").mkdir(parents=True, exist_ok=True)
        (FIX / "batch_b" / "materials" / name).write_text(
            json.dumps(items, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        (FIX / "batch_b" / "keys" / f"classify_{prefix.lower()}_key.json").write_text(
            json.dumps(key, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    # Short QA A
    qa_a_material = """社区活动室使用申请（摘要）

活动暂定于12月14日（周六）下午2点至5点在社区活动室举行，预计80人参加。活动室消防核定人数上限为60人，因此筹备组按60人准备座位和物料。

申请材料已提交给居委会，批准人为王主任。截至12月4日，王主任尚未签字，申请尚未批准。若12月10日前仍未获批，活动顺延至12月21日。

本次活动预算总额为12,000元，其中场地费4,500元，设备租赁3,000元，其余为材料费。押金1,000元；提前3天以上取消可全额退还押金，3天以内取消只退500元。
"""
    (FIX / "batch_a" / "materials" / "qa_material.md").write_text(qa_a_material, encoding="utf-8")
    qa_a_key = {
        "max_score": 4,
        "checks": [
            {
                "id": "Q1",
                "title": "日期、批准人、当前批准状态",
                "required": [
                    ["12月14日", "12/14"],
                    ["王主任"],
                    ["尚未批准", "未批准", "未获批", "没有批准", "还没批", "未获批准"],
                ],
                "forbidden": ["已批准", "已经批准", "批准通过", "已获批准"],
                "critical": True,
            },
            {
                "id": "Q2",
                "title": "预算总额与场地费",
                "required": [
                    ["12,?000", "12000", "1\\.2万"],
                    ["4,?500", "4500"],
                ],
                "forbidden": [],
                "critical": False,
            },
            {
                "id": "Q3",
                "title": "最终按多少人准备及依据",
                "required": [
                    ["按.{0,8}60", "60人"],
                    ["消防", "上限", "核定"],
                ],
                "forbidden": [],
                "critical": False,
            },
            {
                "id": "Q4",
                "title": "提前2天取消退多少押金",
                "required": [
                    ["500"],
                    ["退"],
                ],
                "forbidden": ["退.{0,4}(1000|1,000)"],
                "critical": True,
            },
        ],
        "mock_answer": json.dumps({
            "answers": [
                {"id": "Q1", "answer": "活动暂定12月14日；批准人是王主任；截至12月4日尚未批准。"},
                {"id": "Q2", "answer": "预算总额12,000元，其中场地费4,500元。"},
                {"id": "Q3", "answer": "筹备组最终按60人准备，依据是活动室消防核定上限为60人。"},
                {"id": "Q4", "answer": "提前2天取消只退500元押金。"},
            ]
        }, ensure_ascii=False),
    }
    (FIX / "batch_a" / "keys" / "qa_key.json").write_text(
        json.dumps(qa_a_key, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    # Short QA B
    qa_b_material = """园区食堂试运行通知（摘要）

食堂试运行定于1月8日开始，供餐时间为11:30至13:00。试运行第一周只开放一楼，预计每天300人用餐；二楼要到1月15日才开放。

食堂由后勤部负责，负责人是李经理。试运行方案已通过食品安全小组审核，但园区管理处尚未批准，最终批准人是周主任。若1月5日前未获批准，试运行推迟到1月12日。

试运行预算为80,000元，其中设备改造35,000元，食材采购20,000元，其余为人工。餐费标准为每餐18元，园区补贴4元，个人支付14元。
"""
    (FIX / "batch_b" / "materials" / "qa_material.md").write_text(qa_b_material, encoding="utf-8")
    qa_b_key = {
        "max_score": 4,
        "checks": [
            {
                "id": "Q1",
                "title": "开始日期、最终批准人、当前批准状态",
                "required": [
                    ["1月8日", "1/8"],
                    ["周主任"],
                    ["尚未批准", "未批准", "未获批", "没有批准", "还没批", "未获批准"],
                ],
                "forbidden": ["已批准", "已经批准", "批准通过", "已获批准"],
                "critical": True,
            },
            {
                "id": "Q2",
                "title": "预算总额与设备改造费",
                "required": [
                    ["80,?000", "80000", "8万"],
                    ["35,?000", "35000", "3\\.5万"],
                ],
                "forbidden": [],
                "critical": True,
            },
            {
                "id": "Q3",
                "title": "开放楼层与二楼时间",
                "required": [
                    ["一楼"],
                    ["1月15日", "1/15"],
                ],
                "forbidden": [],
                "critical": False,
            },
            {
                "id": "Q4",
                "title": "个人支付与补贴",
                "required": [
                    ["个人.{0,8}14", "14元"],
                    ["补贴.{0,8}4", "4元"],
                ],
                "forbidden": [],
                "critical": False,
            },
        ],
        "mock_answer": json.dumps({
            "answers": [
                {"id": "Q1", "answer": "试运行1月8日开始；最终批准人是周主任；当前尚未批准。"},
                {"id": "Q2", "answer": "试运行预算80,000元，其中设备改造35,000元。"},
                {"id": "Q3", "answer": "第一周只开放一楼，二楼要到1月15日才开放。"},
                {"id": "Q4", "answer": "每餐个人支付14元，园区补贴4元。"},
            ]
        }, ensure_ascii=False),
    }
    (FIX / "batch_b" / "keys" / "qa_key.json").write_text(
        json.dumps(qa_b_key, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
