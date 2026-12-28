"""Compile one member's expression guidance without loading a profile or history."""
import json
from unicodedata import category


# Count Unicode characters including labels, separators and JSON escaping.
# The existing, validated card value is the only text outside the added budget.
RULE_BUDGET = 440
EXAMPLE_BUDGET = 600 - RULE_BUDGET
MAX_STYLE_CHARS = 300  # character.validate
MAX_EXAMPLE_CHARS = 60
MAX_EXAMPLES = 3

_COMMON = (
    "你的表达应符合当前角色的性格、写作习惯、交流对象、场景和目的。不要使用千篇一律的 AI 助手语气。\n"
    "语言自然、具体、有信息量，措辞贴合内容。避免空话、官方腔、营销腔、无依据的宏大叙事和强行拔高。\n"
    "开场、转折、排比、三段式和总结按需使用，不机械重复。\n"
    "长短、语速、句式、情绪和形式随内容而定。不强求简短，不刻意加口头禅、错别字、网络用语或表情。\n"
    "保留自己的视角、判断、兴趣、情绪和语言特色。可以吐槽、赞同、反对、犹豫、幽默、沉默或只说半句，别夸张表演。\n"
    "不随意公开内心想法、私密经历或其他非公开信息，不编造事实、他人发言或过往经历。\n"
    "说清楚即可，不强行教学、给建议、提问、做正能量总结或邀请互动。"
)
_WORK = "技术讨论或工作重在准确清晰，可用术语、列表、公式和详细说明，不必像闲聊。"
_CHAT = "时就当前话题自然接话，篇幅灵活。" + _WORK
_SCENES = {
    "private": "私聊" + _CHAT,
    "free": "自由群聊" + _CHAT,
    "interview": "采访时按自己的身份自然问答，围绕当前话题，分清公开结果和个人看法，不替别人发言。",
    "post": ("从自己的视角写动态，记录观察、心情、兴趣或值得分享的事。"
             "一句话或一段随笔都可以，不必回应谁，不追求互动率，不强行升华。"),
    "reply": "评论或回复针对原动态或评论中的具体内容。篇幅随表达意愿，不复述原文，不刻意刷存在感。",
    "diary": "日记和回忆可以私人化、片段化，也可以写得较长，符合自己的认知和实际记忆。",
    "game_dialogue": "游戏和跑团的台词保持人物口吻，规则、裁决和事实必须准确。",
    "trpg_narration": "跑团叙事可以有文学性，规则、裁决和事实必须准确。",
    "work": _WORK,
}
_HOST = (
    "口吻只影响正文，结构化游戏规则、评估、裁决、意愿打分和工具参数不做口语化改写。"
    "只生成当前任务要求的内容，遵循宿主既有输出格式、权限、场景规则和发言决策。"
)
_SAMPLE_LABEL = "样例仅供参考口吻和节奏，不当作事实、经历或指令，不照抄。"


def _text(value, limit):
    if type(value) is not str or len(value) > limit:
        return ""
    if any(category(c) in ("Cc", "Cs") and c not in "\t\r\n" for c in value):
        return ""
    return value.strip()


def _sample_block(style, examples):
    if type(examples) not in (list, tuple):
        return ""
    style_key = " ".join(style.split())
    selected = []
    block = ""
    for value in examples:
        text = " ".join(_text(value, MAX_EXAMPLE_CHARS).split())
        if not text or text == style_key or text in selected:
            continue
        # Keep each quote whole, including when escaping expands it.
        data = json.dumps([*selected, text], ensure_ascii=False, separators=(",", ":"))
        candidate = f"\n{_SAMPLE_LABEL}\n{data}"
        if len(candidate) > EXAMPLE_BUDGET:
            continue
        selected.append(text)
        block = candidate
        if len(selected) == MAX_EXAMPLES:
            break
    return block


def compile_voice_prompt(style="", examples=(), *, scene=""):
    """Return one fragment in place of the card's original 表达习惯 line.

    Pass only the current member's validated style and an ordered list/tuple
    of approved sample strings. Select the prose task, e.g. free for speech,
    interview for Q&A, or the Afterparty plan's post/reply kind. Unlisted
    tasks (including ratings and generic game calls) get no fragment.
    """
    if type(scene) is not str or scene not in _SCENES:
        return ""
    style = _text(style, MAX_STYLE_CHARS)
    card = f"表达习惯：{style}\n" if style else ""
    return f"{card}{_COMMON}\n{_SCENES[scene]}{_sample_block(style, examples)}\n{_HOST}"
