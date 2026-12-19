"""Picker IDs select the billing account. Never retry across accounts."""

DIRECT = "DEEPSEEK_API_KEY"
PLAN = "ALIBABA_TOKEN_PLAN_API_KEY"
KEYS = (DIRECT, PLAN)
DEEPSEEK = ("deepseek-flash", "deepseek-v4-pro")
TOKEN_MODELS = {
    **{
        "qwen-" + name: "qwen" + name
        for name in ("4-max", "3.8-max", "3.8-flash", "3.7-max", "3.7-plus", "3.6-flash")
    },
    "qwen-deepseek-flash": "deepseek-v4.1-flash-1214",
    "qwen-deepseek-v4-pro": "deepseek-v4-pro-0813",
}
MODELS = (*DEEPSEEK, *TOKEN_MODELS)


def available(values):
    return [m for m in MODELS if values.get(PLAN if m in TOKEN_MODELS else DIRECT)]


def endpoint(model, path):
    if model in TOKEN_MODELS:
        if path != "/responses":
            raise ValueError(
                "Token Plan supports /responses only. Choose direct DeepSeek for search."
            )
        return "token-plan.ap-southeast-1.maas.aliyuncs.com", "/compatible-mode/v1/responses"
    if model in DEEPSEEK and path in ("/responses", "/alpha/search"):
        return "api.deepseek.com", path
    raise ValueError("Unsupported Duo endpoint")


def credential(model, values):
    name = PLAN if model in TOKEN_MODELS else DIRECT
    key = values.get(name, "")
    if not key or not key.isascii() or not key.isprintable() or any(c.isspace() for c in key):
        raise ValueError(f"Missing or invalid {name} in Duo configuration")
    return key


def prepare(body):
    slug = body.get("model")
    if slug not in TOKEN_MODELS:
        return
    body["model"] = TOKEN_MODELS[slug]
    if body.get("tools"):
        body["tools"] = [t for t in body["tools"] if t["type"] in ("function", "custom")]
    if body.get("input") and isinstance(body["input"], list):
        body["input"] = [
            i
            for i in body["input"]
            if i.get("type") not in ("web_search_call", "tool_search_call", "tool_search_output")
        ]


def plan_entry(slug, template):
    entry = dict(
        template,
        slug=slug,
        display_name=slug,
        description="Alibaba Token Plan · " + TOKEN_MODELS[slug],
        input_modalities=["text"],
        supports_image_detail_original=False,
        supports_search_tool=False,
        context_window=1_000_000,
        max_context_window=1_000_000,
        effective_context_window_percent=90,
        supported_reasoning_levels=[
            r for r in template["supported_reasoning_levels"] if r["effort"] in ("low", "high")
        ],
    )
    if slug.removeprefix("qwen-") in DEEPSEEK:
        entry["auto_compact_token_limit"] = 700_000
    return entry
