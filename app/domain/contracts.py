PROFILE = {"title": "砾岸刊务·研究期刊撤稿串联", "summary": "砾岸刊务 6 人编辑组把论文、勘误和撤稿分别登记在不同表。缩略 DOI 录入错误时会串到同主题论文，撤稿后旧勘误仍被重复引用，编辑需要确认版本链和现行出处。",
           "direction": "研究文献增量索引与勘误撤稿联动", "object": "研究期刊文章及其逐版本勘误与撤稿通知",
           "outcome": "带可引用编辑通知、受影响文章和当前采用状态的文献结果",
           "workflow": ["07:40 合并三种编辑单据与 DOI 对照。", "08:00 查找 river silicate 的在用内容。",
                        "08:20 与有勘误但未撤稿的另一篇报告比较。", "10:00 给 WT-500 新增调查撤稿通知。",
                        "10:10 旧勘误在普通检索中合并到撤稿入口。", "10:20 文摘组用现行通知更新刊期索引。"]}
BASE = {"kind": "article", "revision": 1, "state": "active", "year": 2025, "issue": "17.2", "notices": []}
RECORDS = [
    {**BASE, "id": "WT-500", "doi": "10.8811/gr.500", "title": "River silicate in urban headwaters",
     "keywords": ["river", "silicate", "headwaters"], "authors": ["Mori", "Fu"], "notices": ["NT-501"]},
    {**BASE, "id": "WT-510", "doi": "10.8811/gr.510", "title": "River transport records from winter outlets",
     "keywords": ["river", "transport", "winter"], "authors": ["Wen"]},
    {**BASE, "id": "WT-520", "doi": "10.8811/gr.520", "title": "Fluorescence in upland moss",
     "keywords": ["flora", "fluorescence"], "authors": ["Mori"]},
    {"id": "NT-501", "kind": "notice", "article": "WT-500", "article_revision": 1, "notice_type": "erratum",
     "location": "17.3:E5", "explanation": "Use upper channel label on Figure 2", "supersedes": None},
]
POLICY = {"max_results": 12, "minimum_hits": 1, "year_before": 2030}
OTHER_POLICY = {**POLICY, "minimum_hits": 2}
MAIN = {"text": "river silicate"}
DEMOS = [(MAIN, "WT-500"), ({"text": "https://doi.org/10.8811/gr.500"}, "WT-500"),
         ({"text": "NT-501"}, "NT-501"), ({"text": "river", "author": "Wen"}, "WT-510"),
         ({"text": "river silicate", "year": 2024}, None)]
COMMANDS = {"publish_editorial_notice": "原子追加勘误或撤稿公报，更新文章使用状态。",
            "replace_editorial_pointer": "为已刊通知更正引用页码，保留原页与原因。"}
PUBLISHER_COMMANDS = set(COMMANDS)
