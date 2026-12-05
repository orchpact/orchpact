"""Offline authoring fixture for the report assistant."""

from copy import deepcopy
import json
import re
import unicodedata

from orchpact.bindings import OfflineBinding


TEXT = r"(?:纯文本|文本|text|txt)"
WORD = r"(?:word(?:文档)?|docx)"
TITLE = r"(?:(?:word(?:文档)?|docx|文档)的?)?标题"
TOPIC = r"(?:用户(?:输入|填写)的?)?(?:报告)?主题"
DRAFT_TITLE = r"(?:草稿|原稿|初稿|稿件)(?:的)?标题"
USE = r"(?:使用|采用|选用|直接用|沿用|用|取自|来自|取|接到|接入|设为|为|等于)"
JOIN = r"(?:和|与|或|以及|、|/|或者)"
FORMATS = r"(?:(?:这|两种|双)?(?:交付|输出)?格式)?"
ONLY = r"(?:只|仅)(?:需要|要|能|支持|保留|生成|交付|输出|导出|使用|用|提供|做)?"
NO = r"(?:不要|不需要|无需|禁用|去掉|移除|不用|不支持|不导出|不使用)(?:再|输出|生成|导出|提供)?"

# This is a controlled, offline test double. Each phrase must be consumed; an
# unrecognised step cannot be silently discarded while publishing a plausible report.
_PHRASE_PATTERNS = [
    ("outline", r"(?:列出|列|拟定|拟|生成|撰写|写|整理)(?:一份|一个)?(?:报告)?(?:提纲|大纲)"),
    ("use_outline", r"(?:按(?:照)?|根据|依据|围绕)(?:这份|该|上一步的)?(?:提纲|大纲)"),
    ("topic_title", rf"(?:{TITLE}{USE}{TOPIC}|(?:以|用|使用){TOPIC}(?:作为|作|当作){TITLE})"),
    ("draft_title", rf"(?:{TITLE}{USE}{DRAFT_TITLE}|(?:以|用|使用){DRAFT_TITLE}(?:作为|作|当作){TITLE})"),
    ("both", rf"(?:{TEXT}{JOIN}{WORD}|{WORD}{JOIN}{TEXT}){FORMATS}"),
    ("text", rf"(?:{ONLY}{TEXT}|{NO}{WORD}){FORMATS}"),
    ("word", rf"(?:{ONLY}{WORD}|{NO}{TEXT}){FORMATS}"),
    ("report", r"(?:根据|依据|基于|按照|输入|填写|提供)(?:用户(?:填写|输入)的?)?(?:报告)?主题(?:和|与|、)(?:参考)?材料"),
    ("report", r"(?:生成|起草|撰写|编写|写|创建|制作)(?:一篇|一份|一个)?(?:报告(?:初稿|助手)?|初稿)"),
    ("report", r"(?:看稿|查看|阅读|审阅|预览)(?:报告|初稿|稿件|正文)?"),
    ("report", r"(?:提交|提出|提|要求|申请|按意见)?(?:修改|修订)(?:意见|初稿|稿件|报告)?"),
    ("report", r"确认(?:定稿|最终稿|本版|稿件|报告)?(?:后|再|后再)?(?:交付|导出)?"),
    ("text", rf"{TEXT}(?:报告)?(?:交付|输出|导出)?"),
    ("word", rf"{WORD}(?:报告)?(?:交付|输出|导出)?"),
    ("join", r"(?:最后|然后|再|先|也|后|并且|并|或|可以|可|允许|需要|希望|请|让|用户|作者|我|能|以|按|将|的|两种格式|两种"
             r"|报告助手|报告流程|报告|参考材料|交付格式|输出格式|生成|支持|输出|交付|导出|选择|恢复|提供|保持|保留|要|启用|增加|添加|切换为|、)"),
]
PHRASES = [(name, re.compile(expr)) for name, expr in _PHRASE_PATTERNS]
HELP = "离线解析支持先列提纲再撰写报告、文本或 Word 交付、预览修改与确认、Word 标题取主题或草稿标题。其他流程需要配置通用文本模型。"


def _intent(description):
    remaining = unicodedata.normalize("NFKC", description).casefold()
    remaining = re.sub(r"[\s,。.;；:：！？!?“”\"]+", "", remaining)
    if re.search(r"(?:交付|导出)(?:后再|后|再)(?:由|让)?(?:用户)?(?:确认|预览|修改)"
                 r"|确认(?:后再|后|完)(?:要求|可以)?(?:修订|修改|生成初稿)", remaining):
        raise ValueError("示例流程需要先审阅，再确认交付。其他步骤顺序请配置通用文本模型。")
    position = 0
    found = set()
    while position < len(remaining):
        for name, expression in PHRASES:
            match = expression.match(remaining, position)
            if match:
                found.add(name)
                position = match.end()
                break
        else:
            raise ValueError(HELP)
    modes = found & {"text", "word", "both"}
    titles = found & {"topic_title", "draft_title"}
    if len(modes) > 1 or len(titles) > 1 or ("text" in modes and titles):
        raise ValueError("交付格式或 Word 标题来源互相冲突，请指定一种方案。")
    if not found - {"join"}:
        raise ValueError(HELP)
    return next(iter(modes), None), next(iter(titles), None), bool(found & {"outline", "use_outline"})


def _set_formats(source, canonical, mode):
    """Change only the standard format branch; keep retained calls, edges and subflows intact."""
    ref = canonical["workflows"][canonical["application"]["entry"]]
    workflow = source["workflows"][source["application"]["entry"]]
    spec = workflow["inputs"]["format"]
    formats = {"both": ["text", "docx"], "text": ["text"], "word": ["docx"]}[mode]
    if set(spec["enum"]) == set(formats):
        return
    cases = workflow["nodes"]["choose"]["cases"]
    outputs = workflow["output"]["cases"]
    for fmt, branch_nodes in (("text", ("wait_text",)), ("docx", ("render", "wait_word"))):
        if fmt in formats and fmt not in cases:
            cases[fmt] = deepcopy(ref["nodes"]["choose"]["cases"][fmt])
            outputs[fmt] = ref["output"]["cases"][fmt]
            for node in branch_nodes:
                if node in workflow["nodes"]:
                    raise ValueError("恢复格式分支时存在同名节点，请在画布中接线，或配置通用文本模型。")
                workflow["nodes"][node] = deepcopy(ref["nodes"][node])
            if fmt == "docx":
                spec.setdefault("requires", {})["docx"] = "word"
                workflow["effects"].setdefault("when", {})["format=docx"] = ref["effects"]["when"]["format=docx"]
                source["resources"].setdefault("word", canonical["resources"]["word"])
        elif fmt not in formats:
            cases.pop(fmt, None)
            outputs.pop(fmt, None)
            for node in branch_nodes:
                workflow["nodes"].pop(node, None)
            spec.get("requires", {}).pop(fmt, None)
            workflow["effects"].get("when", {}).pop("format=" + fmt, None)
    spec["enum"] = formats
    if spec.get("default") not in formats:
        spec["default"] = formats[0]


def _add_outline(source):
    """Turn the sample writing subflow into two editable, typed model calls."""
    flow = source["workflows"]["write@2"]
    node = flow["nodes"]["compose"]
    if flow["entry"] == "outline" and flow["nodes"]["outline"].get("CALL", {}).get("prompt") == "outline":
        return
    if flow["entry"] != "compose" or "outline" in flow["nodes"] or node.get("params") or "outline" in node["CALL"]["args"]:
        raise ValueError("当前撰写子流程已有自定义入口或端口，请在画布中连接提纲步骤。")
    outline_type = {"record": {"points": "NonemptyText"}}
    if source["types"].get("Outline", outline_type) != outline_type:
        raise ValueError("当前图中的 Outline 类型已有其他定义。")
    source["types"]["Outline"] = outline_type
    source["prompts"].setdefault("outline", "列出报告提纲，根据主题和材料规划各段要点。")
    source["prompts"].setdefault("write_from_outline", source["prompts"][node["CALL"]["prompt"]]
                                 + " 严格按照 outline 给出的提纲组织报告，使用提供的材料支撑各段。")
    flow["nodes"]["outline"] = {
        "CALL": {"target": node["CALL"]["target"], "prompt": "outline",
                 "args": {"topic": "$in.topic", "material": "$in.material"},
                 "result": {"type": "Outline", "store": "revision"}},
        "next": {"to": "compose", "args": {"outline": "$out.points"}},
    }
    flow["entry"] = "outline"
    node["params"] = {"outline": "NonemptyText"}
    node["CALL"]["args"]["outline"] = "$outline"
    node["CALL"]["prompt"] = "write_from_outline"


def _offline_parse(*, prompt, args):
    mode, title, outline = _intent(args["description"])
    source = deepcopy(args["definition"])
    try:
        if outline:
            _add_outline(source)
        if mode:
            _set_formats(source, args["baseline"], mode)
        if title:
            flow = source["workflows"][source["application"]["entry"]]
            if "render" not in flow["nodes"]:
                raise ValueError("当前流程未包含 Word，请先指定需要 Word 格式。")
            flow["nodes"]["render"]["CALL"]["args"]["title"] = "$in.topic" if title == "topic_title" else "$draft.title"
    except (KeyError, TypeError) as error:
        raise ValueError("当前画布已经改变示例的格式分支结构，请直接接线，或配置通用文本模型。") from error
    return json.dumps(source, ensure_ascii=False, allow_nan=False)


def offline_author_model():
    return OfflineBinding("core.text", "report.offline-parser@1", _offline_parse)
